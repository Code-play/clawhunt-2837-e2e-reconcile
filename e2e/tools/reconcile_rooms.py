#!/usr/bin/env python3
"""Read-only three-way reconciler for rooms, leases and the contract ledger.

Ticket: S4-E2E-045 (ClawHunt #2837).
Runtime: Python 3.11+, standard library only.

The script is meant to run from cron/systemd timers in a *test* or *staging*
environment.  It only performs HTTP GET requests against the member-space
platform and writes one local CSV artefact; it never mutates the source
systems.

Five checks (see ``e2e/README.md`` for the full contract):

1. A rented room must have an effective contract, and room / lease / contract
   must agree on tenant and expiry date.
2. A space referenced by an effective contract must be in the rented state.
3. A room whose contract has already expired must not still be rented.
4. For every rented open-workstation area, the rented workstation count must
   equal the sum of the effective contracts' workstation counts.
5. The occupancy rate recalculated from workstation counts must match the
   management-dashboard metric.

Exit codes:
    0  no difference, CSV contains the header row only
    1  differences found (one or more data rows in the CSV)
    2  configuration / transport / payload error, result is not trustworthy

The CSV column order is exactly: 类型, 房间, 合同, 期望值, 实际值.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_DIFF = 1
EXIT_ERROR = 2

CSV_HEADER: tuple[str, ...] = ("类型", "房间", "合同", "期望值", "实际值")

TYPE_RENTED_CONTRACT = "RENTED_ROOM_CONTRACT_INCONSISTENT"
TYPE_CONTRACT_NOT_RENTED = "EFFECTIVE_CONTRACT_ROOM_NOT_RENTED"
TYPE_EXPIRED_STILL_RENTED = "EXPIRED_CONTRACT_ROOM_STILL_RENTED"
TYPE_WORKSTATION = "WORKSTATION_COUNT_MISMATCH"
TYPE_OCCUPANCY = "OCCUPANCY_RATE_MISMATCH"

TYPE_ORDER = {
    TYPE_RENTED_CONTRACT: 0,
    TYPE_CONTRACT_NOT_RENTED: 1,
    TYPE_EXPIRED_STILL_RENTED: 2,
    TYPE_WORKSTATION: 3,
    TYPE_OCCUPANCY: 4,
}

ALLOWED_ENVIRONMENTS = ("test", "staging", "preprod")
DENIED_ENVIRONMENTS = ("prod", "production", "prd", "live")

DEFAULT_PATHS = {
    "rooms": "/api/v1/space/room-status",
    "leases": "/api/v1/space/leases",
    "contracts": "/api/v1/sales/contracts",
    "dashboard": "/api/v1/dashboard/occupancy",
}
DEFAULT_OUTPUT = "reports/reconcile_rooms_diff.csv"
DEFAULT_TIMEOUT = 10.0
USER_AGENT = "member-space-reconcile-rooms/1.0 (read-only)"

ROOM_STATUSES = ("rented", "vacant", "inactive")
SPACE_TYPES = ("room", "open_workstation")
CONTRACT_EFFECTIVE_STATUSES = ("signed", "effective", "active")
CONTRACT_EXPIRED_STATUSES = ("expired",)
LEASE_ACTIVE_STATUSES = ("active", "in_force", "signed")
RATE_QUANTUM = Decimal("0.0001")


class ReconcileError(RuntimeError):
    """Base class for expected failures (configuration, transport, payload)."""


class ConfigError(ReconcileError):
    pass


class RequestError(ReconcileError):
    pass


class PayloadError(ReconcileError):
    pass


# ---------------------------------------------------------------------------
# Payload model
# ---------------------------------------------------------------------------


def _required_text(raw: Mapping[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if value is None or str(value).strip() == "":
        raise PayloadError(f"{where}: missing required field {key!r}")
    return str(value).strip()


def _optional_text(raw: Mapping[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_date(value: Any, field_name: str, where: str) -> date | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        try:
            return datetime.fromisoformat(text).date()
        except ValueError as exc:  # pragma: no cover - defensive
            raise PayloadError(f"{where}: field {field_name!r} is not an ISO date: {text!r}") from exc


def _parse_int(value: Any, field_name: str, where: str, default: int | None = None) -> int | None:
    if value is None or str(value).strip() == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise PayloadError(f"{where}: field {field_name!r} is not an integer: {value!r}") from exc
    if number < 0:
        raise PayloadError(f"{where}: field {field_name!r} must be >= 0, got {number}")
    return number


@dataclass(frozen=True)
class Room:
    room_id: str
    space_type: str
    status: str
    tenant_id: str | None
    tenant_name: str | None
    lease_end: date | None
    workstation_capacity: int
    rented_workstations: int | None

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any], index: int) -> Room:
        where = f"room-status[{index}]"
        room_id = _required_text(raw, "room_id", where)
        space_type = _required_text(raw, "space_type", where).lower()
        if space_type not in SPACE_TYPES:
            raise PayloadError(f"{where}: unknown space_type {space_type!r}, expected {SPACE_TYPES}")
        status = _required_text(raw, "status", where).lower()
        if status not in ROOM_STATUSES:
            raise PayloadError(f"{where}: unknown status {status!r}, expected {ROOM_STATUSES}")
        capacity = _parse_int(raw.get("workstation_capacity"), "workstation_capacity", where, default=0) or 0
        if capacity <= 0:
            raise PayloadError(f"{where}: workstation_capacity must be > 0")
        rented = _parse_int(raw.get("rented_workstations"), "rented_workstations", where, default=None)
        if rented is not None and rented > capacity:
            raise PayloadError(f"{where}: rented_workstations {rented} exceeds capacity {capacity}")
        return cls(
            room_id=room_id,
            space_type=space_type,
            status=status,
            tenant_id=_optional_text(raw, "tenant_id"),
            tenant_name=_optional_text(raw, "tenant_name"),
            lease_end=_parse_date(raw.get("lease_end"), "lease_end", where),
            workstation_capacity=capacity,
            rented_workstations=rented,
        )


@dataclass(frozen=True)
class Lease:
    lease_id: str
    space_id: str
    tenant_id: str | None
    tenant_name: str | None
    start_date: date
    end_date: date
    status: str

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any], index: int) -> Lease:
        where = f"leases[{index}]"
        start = _parse_date(raw.get("start_date"), "start_date", where)
        end = _parse_date(raw.get("end_date"), "end_date", where)
        if start is None or end is None:
            raise PayloadError(f"{where}: start_date and end_date are required")
        if end < start:
            raise PayloadError(f"{where}: end_date {end} precedes start_date {start}")
        return cls(
            lease_id=_required_text(raw, "lease_id", where),
            space_id=_required_text(raw, "space_id", where),
            tenant_id=_optional_text(raw, "tenant_id"),
            tenant_name=_optional_text(raw, "tenant_name"),
            start_date=start,
            end_date=end,
            status=_required_text(raw, "status", where).lower(),
        )


@dataclass(frozen=True)
class Contract:
    contract_id: str
    space_id: str
    tenant_id: str | None
    tenant_name: str | None
    workstation_count: int
    start_date: date
    end_date: date
    status: str

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any], index: int) -> Contract:
        where = f"contracts[{index}]"
        start = _parse_date(raw.get("start_date"), "start_date", where)
        end = _parse_date(raw.get("end_date"), "end_date", where)
        if start is None or end is None:
            raise PayloadError(f"{where}: start_date and end_date are required")
        if end < start:
            raise PayloadError(f"{where}: end_date {end} precedes start_date {start}")
        count = _parse_int(raw.get("workstation_count"), "workstation_count", where, default=0) or 0
        if count <= 0:
            raise PayloadError(f"{where}: workstation_count must be > 0")
        return cls(
            contract_id=_required_text(raw, "contract_id", where),
            space_id=_required_text(raw, "space_id", where),
            tenant_id=_optional_text(raw, "tenant_id"),
            tenant_name=_optional_text(raw, "tenant_name"),
            workstation_count=count,
            start_date=start,
            end_date=end,
            status=_required_text(raw, "status", where).lower(),
        )


@dataclass(frozen=True)
class Dashboard:
    occupancy_rate: Decimal
    rented_workstations: int | None
    total_workstations: int | None

    @classmethod
    def from_payload(cls, raw: Mapping[str, Any]) -> Dashboard:
        if "occupancy_rate" not in raw:
            raise PayloadError("dashboard: missing required field 'occupancy_rate'")
        try:
            rate = Decimal(str(raw["occupancy_rate"]).strip())
        except (InvalidOperation, ValueError) as exc:
            raise PayloadError(f"dashboard: occupancy_rate is not numeric: {raw['occupancy_rate']!r}") from exc
        if rate < 0 or rate > 1:
            raise PayloadError(f"dashboard: occupancy_rate must be within [0, 1], got {rate}")
        return cls(
            occupancy_rate=rate.quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP),
            rented_workstations=_parse_int(
                raw.get("rented_workstations"), "rented_workstations", "dashboard", default=None
            ),
            total_workstations=_parse_int(
                raw.get("total_workstations"), "total_workstations", "dashboard", default=None
            ),
        )


@dataclass(frozen=True)
class Diff:
    kind: str
    room: str
    contract: str
    expected: str
    actual: str


# ---------------------------------------------------------------------------
# Read-only HTTP client
# ---------------------------------------------------------------------------


class ReadOnlyHttpGetClient:
    """HTTP client that can only issue GET requests.

    The class deliberately has no post/put/patch/delete method.  Proxies from
    the environment are bypassed because the member-space services are reached
    on the internal network; set ``RECONCILE_USE_ENV_PROXY=1`` to opt in.
    """

    def __init__(self, base_url: str, timeout: float = DEFAULT_TIMEOUT) -> None:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ConfigError(f"base URL must be an absolute http(s) URL, got {base_url!r}")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        handlers: list[urllib.request.BaseHandler] = []
        if os.environ.get("RECONCILE_USE_ENV_PROXY", "").strip().lower() not in ("1", "true", "yes"):
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def get_json(self, path: str) -> Any:
        if not path.startswith("/"):
            raise ConfigError(f"endpoint path must start with '/', got {path!r}")
        url = self.base_url + path
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        token = os.environ.get("RECONCILE_AUTH_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, method="GET", headers=headers)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                body = response.read()
                charset = response.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as exc:
            raise RequestError(f"GET {url} -> HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RequestError(f"GET {url} -> {exc.reason}") from exc
        except TimeoutError as exc:  # pragma: no cover - socket timeouts surface as URLError
            raise RequestError(f"GET {url} -> timeout after {self.timeout}s") from exc
        try:
            return json.loads(body.decode(charset))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PayloadError(f"GET {url} -> response is not valid JSON") from exc


def _items(payload: Any, source: str) -> list[Mapping[str, Any]]:
    if isinstance(payload, Mapping):
        payload = payload.get("items")
    if not isinstance(payload, list):
        raise PayloadError(f"{source}: expected a JSON list or {{'items': [...]}}")
    for index, item in enumerate(payload):
        if not isinstance(item, Mapping):
            raise PayloadError(f"{source}[{index}]: expected a JSON object")
    return payload


# ---------------------------------------------------------------------------
# Reconciliation rules
# ---------------------------------------------------------------------------


def _same_tenant(
    left_id: str | None,
    left_name: str | None,
    right_id: str | None,
    right_name: str | None,
) -> bool:
    if left_id and right_id:
        return left_id == right_id
    if left_name and right_name:
        return left_name.strip().casefold() == right_name.strip().casefold()
    return False


def _is_effective(contract: Contract, today: date) -> bool:
    return (
        contract.status in CONTRACT_EFFECTIVE_STATUSES
        and contract.start_date <= today <= contract.end_date
    )


def _is_expired(contract: Contract, today: date) -> bool:
    # Only contracts that were actually in force can "expire".  Drafts and
    # cancelled rows never did, so they fall through to rule 1 instead.
    return contract.status in CONTRACT_EXPIRED_STATUSES or (
        contract.status in CONTRACT_EFFECTIVE_STATUSES and contract.end_date < today
    )


def _is_active_lease(lease: Lease, today: date) -> bool:
    return (
        lease.status in LEASE_ACTIVE_STATUSES
        and lease.start_date <= today <= lease.end_date
    )


def _contracts_for(contracts: Iterable[Contract], space_id: str) -> list[Contract]:
    return [contract for contract in contracts if contract.space_id == space_id]


def _active_lease_for(leases: Iterable[Lease], space_id: str, today: date) -> Lease | None:
    active = [lease for lease in leases if lease.space_id == space_id and _is_active_lease(lease, today)]
    if not active:
        return None
    return max(active, key=lambda lease: lease.end_date)


def _format_tenant(tenant_id: str | None, tenant_name: str | None) -> str:
    if tenant_id and tenant_name:
        return f"{tenant_id}/{tenant_name}"
    return tenant_id or tenant_name or "(空)"


def _check_rented_room(
    room: Room,
    contracts: Sequence[Contract],
    leases: Sequence[Lease],
    today: date,
) -> list[Diff]:
    """Rule 1: a rented room needs a matching effective contract and lease."""
    space_contracts = _contracts_for(contracts, room.room_id)
    effective = [contract for contract in space_contracts if _is_effective(contract, today)]

    if not effective:
        # Rule 3 owns the expired-contract variant; avoid reporting the same
        # room twice under two different types.
        if any(_is_expired(contract, today) for contract in space_contracts):
            return []
        return [
            Diff(
                kind=TYPE_RENTED_CONTRACT,
                room=room.room_id,
                contract="-",
                expected="存在覆盖核对日的生效合同（租户与到期日一致）",
                actual="无生效合同",
            )
        ]

    if len(effective) > 1:
        identifiers = ",".join(sorted(contract.contract_id for contract in effective))
        return [
            Diff(
                kind=TYPE_RENTED_CONTRACT,
                room=room.room_id,
                contract=identifiers,
                expected="同一房间仅一份生效合同",
                actual=f"{len(effective)} 份生效合同",
            )
        ]

    contract = effective[0]
    issues: list[str] = []
    if not _same_tenant(room.tenant_id, room.tenant_name, contract.tenant_id, contract.tenant_name):
        issues.append(
            "租户不一致："
            f"房态={_format_tenant(room.tenant_id, room.tenant_name)}，"
            f"合同={_format_tenant(contract.tenant_id, contract.tenant_name)}"
        )
    if room.lease_end != contract.end_date:
        issues.append(
            f"到期日不一致：房态={room.lease_end or '(空)'}，合同={contract.end_date}"
        )

    lease = _active_lease_for(leases, room.room_id, today)
    if lease is None:
        issues.append("房态为已租但缺少覆盖核对日的租约记录")
    else:
        if not _same_tenant(room.tenant_id, room.tenant_name, lease.tenant_id, lease.tenant_name):
            issues.append(
                "租约租户不一致："
                f"房态={_format_tenant(room.tenant_id, room.tenant_name)}，"
                f"租约={_format_tenant(lease.tenant_id, lease.tenant_name)}"
            )
        if room.lease_end != lease.end_date:
            issues.append(f"租约到期日不一致：房态={room.lease_end or '(空)'}，租约={lease.end_date}")

    if not issues:
        return []
    return [
        Diff(
            kind=TYPE_RENTED_CONTRACT,
            room=room.room_id,
            contract=contract.contract_id,
            expected="房态、租约、合同的租户与到期日一致",
            actual="；".join(issues),
        )
    ]


def _check_effective_contract_space(
    contract: Contract,
    rooms_by_id: Mapping[str, Room],
) -> list[Diff]:
    """Rule 2: an effective contract must point at a rented space."""
    room = rooms_by_id.get(contract.space_id)
    if room is None:
        actual = "空间不存在"
    elif room.status != "rented":
        actual = f"房态={room.status}"
    else:
        return []
    return [
        Diff(
            kind=TYPE_CONTRACT_NOT_RENTED,
            room=contract.space_id,
            contract=contract.contract_id,
            expected="空间状态=rented",
            actual=actual,
        )
    ]


def _check_expired_contract_room(
    room: Room,
    contracts: Sequence[Contract],
    today: date,
) -> list[Diff]:
    """Rule 3: a room with an expired contract must not still be rented."""
    space_contracts = _contracts_for(contracts, room.room_id)
    if any(_is_effective(contract, today) for contract in space_contracts):
        return []
    expired = [contract for contract in space_contracts if _is_expired(contract, today)]
    if not expired:
        return []
    latest = max(expired, key=lambda contract: (contract.end_date, contract.contract_id))
    return [
        Diff(
            kind=TYPE_EXPIRED_STILL_RENTED,
            room=room.room_id,
            contract=latest.contract_id,
            expected="空间状态=vacant（合同已到期）",
            actual=f"房态=rented，合同到期日={latest.end_date}",
        )
    ]


def _check_workstation_area(
    room: Room,
    contracts: Sequence[Contract],
    today: date,
) -> list[Diff]:
    """Rule 4: rented workstations in an open area == effective contract sum."""
    if room.status != "rented":
        return []
    effective = [contract for contract in _contracts_for(contracts, room.room_id) if _is_effective(contract, today)]
    expected = sum(contract.workstation_count for contract in effective)
    actual = room.rented_workstations if room.rented_workstations is not None else 0
    if expected == actual:
        return []
    identifiers = ",".join(sorted(contract.contract_id for contract in effective)) or "-"
    return [
        Diff(
            kind=TYPE_WORKSTATION,
            room=room.room_id,
            contract=identifiers,
            expected=str(expected),
            actual=str(actual),
        )
    ]


def _recalculated_occupancy(rooms: Sequence[Room]) -> tuple[int, int, Decimal | None]:
    # ``inactive`` spaces are outside the rentable stock; the API is expected to
    # omit soft-deleted rows already.
    total = sum(room.workstation_capacity for room in rooms if room.status != "inactive")
    rented = 0
    for room in rooms:
        if room.status != "rented":
            continue
        if room.space_type == "room":
            rented += room.workstation_capacity
        else:
            rented += room.rented_workstations if room.rented_workstations is not None else 0
    if total <= 0:
        return rented, total, None
    rate = (Decimal(rented) / Decimal(total)).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
    return rented, total, rate


def _check_occupancy(rooms: Sequence[Room], dashboard: Dashboard) -> list[Diff]:
    """Rule 5: occupancy recomputed from workstations must match the dashboard."""
    rented, total, rate = _recalculated_occupancy(rooms)
    issues: list[str] = []
    if rate is None:
        issues.append("重算出租率不可用：总工位数为 0")
    else:
        delta = abs(rate - dashboard.occupancy_rate)
        if delta > RATE_QUANTUM:
            issues.append(f"出租率不一致：重算={rate:.4f}，驾驶舱={dashboard.occupancy_rate:.4f}")
    if dashboard.rented_workstations is not None and dashboard.rented_workstations != rented:
        issues.append(f"已租工位数不一致：重算={rented}，驾驶舱={dashboard.rented_workstations}")
    if dashboard.total_workstations is not None and dashboard.total_workstations != total:
        issues.append(f"总工位数不一致：重算={total}，驾驶舱={dashboard.total_workstations}")
    if not issues:
        return []
    expected = f"重算出租率={rate if rate is not None else 'N/A'}（{rented}/{total}）"
    actual = "；".join(issues)
    return [
        Diff(
            kind=TYPE_OCCUPANCY,
            room="-",
            contract="-",
            expected=expected,
            actual=actual,
        )
    ]


def reconcile(
    rooms: Sequence[Room],
    leases: Sequence[Lease],
    contracts: Sequence[Contract],
    dashboard: Dashboard,
    today: date,
) -> list[Diff]:
    """Run all five rules and return a deterministically ordered diff list."""
    rooms_by_id = {room.room_id: room for room in rooms}
    diffs: list[Diff] = []

    for room in rooms:
        if room.space_type != "room" or room.status != "rented":
            continue
        diffs.extend(_check_rented_room(room, contracts, leases, today))
        diffs.extend(_check_expired_contract_room(room, contracts, today))

    for contract in contracts:
        if _is_effective(contract, today):
            diffs.extend(_check_effective_contract_space(contract, rooms_by_id))

    for room in rooms:
        if room.space_type == "open_workstation":
            diffs.extend(_check_workstation_area(room, contracts, today))

    diffs.extend(_check_occupancy(rooms, dashboard))
    diffs.sort(key=lambda item: (TYPE_ORDER.get(item.kind, 99), item.room, item.contract))
    return diffs


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read-only three-way reconciliation of rooms, leases and contracts (S4-E2E-045).",
    )
    parser.add_argument("--base-url", help="platform base URL (default: $RECONCILE_BASE_URL)")
    parser.add_argument(
        "--env",
        dest="target_env",
        help="target environment: test / staging / preprod (default: $RECONCILE_ENV)",
    )
    parser.add_argument(
        "--today",
        help="reconciliation reference date, YYYY-MM-DD (default: $RECONCILE_TODAY or system date)",
    )
    parser.add_argument(
        "--output",
        help=f"diff CSV path (default: $RECONCILE_OUTPUT or {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        help=f"HTTP timeout seconds (default: $RECONCILE_TIMEOUT or {DEFAULT_TIMEOUT})",
    )
    return parser.parse_args(argv)


def _resolve_settings(args: argparse.Namespace) -> dict[str, Any]:
    base_url = args.base_url or os.environ.get("RECONCILE_BASE_URL", "").strip()
    if not base_url:
        raise ConfigError("missing base URL: pass --base-url or set RECONCILE_BASE_URL")
    target_env = (args.target_env or os.environ.get("RECONCILE_ENV", "")).strip().lower()
    if not target_env:
        raise ConfigError("missing target environment: pass --env or set RECONCILE_ENV")
    if target_env in DENIED_ENVIRONMENTS:
        raise ConfigError(f"refusing to run against production-like environment {target_env!r}")
    if target_env not in ALLOWED_ENVIRONMENTS:
        raise ConfigError(
            f"unsupported environment {target_env!r}; expected one of {ALLOWED_ENVIRONMENTS}"
        )
    today_text = args.today or os.environ.get("RECONCILE_TODAY", "").strip()
    if today_text:
        try:
            today = date.fromisoformat(today_text)
        except ValueError as exc:
            raise ConfigError(f"--today must be YYYY-MM-DD, got {today_text!r}") from exc
    else:
        today = date.today()
    output_text = args.output or os.environ.get("RECONCILE_OUTPUT", "").strip() or DEFAULT_OUTPUT
    timeout_text = args.timeout if args.timeout is not None else os.environ.get("RECONCILE_TIMEOUT", "").strip()
    try:
        timeout = float(timeout_text) if timeout_text != "" else DEFAULT_TIMEOUT
    except ValueError as exc:
        raise ConfigError(f"invalid timeout {timeout_text!r}") from exc
    if timeout <= 0:
        raise ConfigError("timeout must be > 0")
    paths = {
        key: os.environ.get(f"RECONCILE_{(key.upper())}_PATH", "").strip() or default
        for key, default in DEFAULT_PATHS.items()
    }
    for key, path in paths.items():
        if not path.startswith("/"):
            raise ConfigError(f"RECONCILE_{key.upper()}_PATH must start with '/', got {path!r}")
    return {
        "base_url": base_url,
        "target_env": target_env,
        "today": today,
        "output": Path(output_text),
        "timeout": timeout,
        "paths": paths,
    }


def _load_dataset(client: ReadOnlyHttpGetClient, paths: Mapping[str, str]) -> tuple[
    list[Room], list[Lease], list[Contract], Dashboard
]:
    rooms = [Room.from_payload(item, index) for index, item in enumerate(_items(client.get_json(paths["rooms"]), "room-status"))]
    leases = [Lease.from_payload(item, index) for index, item in enumerate(_items(client.get_json(paths["leases"]), "leases"))]
    contracts = [
        Contract.from_payload(item, index)
        for index, item in enumerate(_items(client.get_json(paths["contracts"]), "contracts"))
    ]
    dashboard_payload = client.get_json(paths["dashboard"])
    if not isinstance(dashboard_payload, Mapping):
        raise PayloadError("dashboard: expected a JSON object")
    dashboard = Dashboard.from_payload(dashboard_payload)
    return rooms, leases, contracts, dashboard


def _write_csv(path: Path, diffs: Sequence[Diff]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(CSV_HEADER)
        for diff in diffs:
            writer.writerow([diff.kind, diff.room, diff.contract, diff.expected, diff.actual])


def run(argv: Sequence[str] | None = None) -> int:
    """Execute one reconciliation run and return the process exit code."""
    try:
        settings = _resolve_settings(_parse_args(argv))
    except SystemExit as exc:  # argparse usage error / --help
        return int(exc.code) if exc.code is not None else EXIT_ERROR
    except ConfigError as exc:
        print(f"[reconcile_rooms] ERROR: {exc}", file=sys.stderr)
        return EXIT_ERROR

    try:
        client = ReadOnlyHttpGetClient(settings["base_url"], settings["timeout"])
        rooms, leases, contracts, dashboard = _load_dataset(client, settings["paths"])
    except ReconcileError as exc:
        print(f"[reconcile_rooms] ERROR: {exc}", file=sys.stderr)
        print("[reconcile_rooms] result is NOT trustworthy; CSV was not updated", file=sys.stderr)
        return EXIT_ERROR

    diffs = reconcile(rooms, leases, contracts, dashboard, settings["today"])
    try:
        _write_csv(settings["output"], diffs)
    except OSError as exc:
        print(f"[reconcile_rooms] ERROR: cannot write CSV {settings['output']}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    print(
        f"[reconcile_rooms] env={settings['target_env']} base={settings['base_url']} "
        f"today={settings['today'].isoformat()}"
    )
    print(
        f"[reconcile_rooms] fetched rooms={len(rooms)} leases={len(leases)} contracts={len(contracts)}"
    )
    if diffs:
        counts = Counter(diff.kind for diff in diffs)
        summary = ", ".join(f"{kind}={count}" for kind, count in sorted(counts.items()))
        print(f"[reconcile_rooms] DIFFERENCES: {len(diffs)} ({summary}) -> {settings['output']}")
        return EXIT_DIFF
    print(f"[reconcile_rooms] OK: no differences -> {settings['output']}")
    return EXIT_OK


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()
