"""Acceptance tests for the S4-E2E-045 reconciler.

Each test runs the real script logic against a local HTTP stub, so the HTTP
transport and CSV writing are exercised end to end.  The stub records every
request, which is how the "GET only" acceptance criterion is proven.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from stubs.reconcile_api_stub import WRITE_METHODS, ReconcileStubServer
from tools import reconcile_rooms as rr

E2E_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = E2E_ROOT / "fixtures"
TODAY = "2026-11-30"

FOUR_TYPES = (
    rr.TYPE_RENTED_CONTRACT,
    rr.TYPE_CONTRACT_NOT_RENTED,
    rr.TYPE_EXPIRED_STILL_RENTED,
    rr.TYPE_WORKSTATION,
)


def load_dataset(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def read_csv(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.reader(handle))


def run_dataset(
    tmp_path: Path,
    dataset: dict[str, Any],
    *,
    target_env: str = "test",
) -> tuple[int, list[list[str]], list[dict[str, Any]]]:
    output = tmp_path / "diff.csv"
    with ReconcileStubServer(dataset) as stub:
        code = rr.run(
            [
                "--base-url",
                stub.base_url,
                "--env",
                target_env,
                "--today",
                TODAY,
                "--output",
                str(output),
            ]
        )
        requests = list(stub.requests)
    rows = read_csv(output) if output.exists() else []
    return code, rows, requests


def run_case(
    tmp_path: Path,
    fixture: str,
    *,
    target_env: str = "test",
) -> tuple[int, list[list[str]], list[dict[str, Any]]]:
    return run_dataset(tmp_path, load_dataset(fixture), target_env=target_env)


@pytest.mark.acceptance
def test_consistent_data_exits_zero_with_header_only_csv(tmp_path: Path) -> None:
    """AC2: consistent data -> exit 0, CSV holds only the header row."""
    code, rows, requests = run_case(tmp_path, "consistent_dataset.json")

    assert code == rr.EXIT_OK
    assert rows == [list(rr.CSV_HEADER)]
    assert requests, "the script must actually read the four endpoints"
    assert {request["method"] for request in requests} == {"GET"}


@pytest.mark.acceptance
def test_four_constructed_inconsistencies_are_detected_once_each(tmp_path: Path) -> None:
    """AC1: all 4 constructed types are found, exactly one CSV row per type."""
    code, rows, _requests = run_case(tmp_path, "inconsistent_dataset.json")

    assert code == rr.EXIT_DIFF, "differences must produce a non-zero exit code"
    assert rows[0] == list(rr.CSV_HEADER)
    body = rows[1:]
    assert len(body) == 4, body

    counts = Counter(row[0] for row in body)
    assert counts == Counter({kind: 1 for kind in FOUR_TYPES}), counts
    assert {row[1] for row in body} == {"R-101", "R-102", "R-201", "OW-1"}
    for row in body:
        assert len(row) == len(rr.CSV_HEADER)
        assert row[3] and row[4], f"expected/actual must not be empty: {row}"


@pytest.mark.acceptance
def test_script_only_issues_get_requests(tmp_path: Path) -> None:
    """AC3: the mock records only GET calls; no write verb is ever used."""
    code, _rows, requests = run_case(tmp_path, "inconsistent_dataset.json")

    assert code == rr.EXIT_DIFF
    assert requests, "the stub must have served the reconciliation reads"
    assert all(request["method"] == "GET" for request in requests)
    assert not ({request["method"] for request in requests} & WRITE_METHODS)

    counts = Counter(request["path"] for request in requests)
    assert counts == Counter(
        {
            "/api/v1/space/room-status": 1,
            "/api/v1/space/leases": 1,
            "/api/v1/sales/contracts": 1,
            "/api/v1/dashboard/occupancy": 1,
        }
    )


@pytest.mark.acceptance
def test_recalculated_occupancy_matches_dashboard(tmp_path: Path) -> None:
    """AC4: when the data is consistent the dashboard metric matches the recalculation."""
    code, rows, _requests = run_case(tmp_path, "consistent_dataset.json")

    assert code == rr.EXIT_OK
    kinds = {row[0] for row in rows[1:]}
    assert rr.TYPE_OCCUPANCY not in kinds


@pytest.mark.acceptance
def test_occupancy_mismatch_is_reported(tmp_path: Path) -> None:
    """AC4 counterexample: a wrong dashboard rate is reported with both values."""
    code, rows, _requests = run_case(tmp_path, "occupancy_mismatch_dataset.json")

    assert code == rr.EXIT_DIFF
    body = rows[1:]
    assert len(body) == 1
    kind, room, contract, expected, actual = body[0]
    assert kind == rr.TYPE_OCCUPANCY
    assert (room, contract) == ("-", "-")
    assert "0.5000" in expected
    assert "0.4700" in actual


def test_tenant_mismatch_between_room_and_contract_is_reported(tmp_path: Path) -> None:
    """Rule 1 also covers the tenant/expiry consistency half of the clause."""
    code, rows, _requests = run_case(tmp_path, "tenant_mismatch_dataset.json")

    assert code == rr.EXIT_DIFF
    body = rows[1:]
    assert len(body) == 1
    kind, room, contract, _expected, actual = body[0]
    assert kind == rr.TYPE_RENTED_CONTRACT
    assert (room, contract) == ("R-101", "C-101")
    assert "租户不一致" in actual
    assert "T-999" in actual


def test_draft_contract_is_reported_as_missing_not_expired(tmp_path: Path) -> None:
    """A draft never expires: it falls under rule 1, not rule 3."""
    dataset = load_dataset("consistent_dataset.json")
    for contract in dataset["contracts"]:
        if contract["contract_id"] == "C-101":
            contract["status"] = "draft"

    code, rows, _requests = run_dataset(tmp_path, dataset)

    assert code == rr.EXIT_DIFF
    body = rows[1:]
    assert len(body) == 1
    kind, room, _contract, _expected, actual = body[0]
    assert kind == rr.TYPE_RENTED_CONTRACT
    assert room == "R-101"
    assert actual == "无生效合同"


def test_production_environment_is_refused(tmp_path: Path) -> None:
    """Safety guard: the script is for test/staging timers, never prod."""
    output = tmp_path / "diff.csv"
    code = rr.run(
        [
            "--base-url",
            "http://127.0.0.1:9",
            "--env",
            "prod",
            "--today",
            TODAY,
            "--output",
            str(output),
        ]
    )

    assert code == rr.EXIT_ERROR
    assert not output.exists()


def test_missing_base_url_exits_with_config_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RECONCILE_BASE_URL", raising=False)
    output = tmp_path / "diff.csv"
    code = rr.run(["--env", "test", "--today", TODAY, "--output", str(output)])

    assert code == rr.EXIT_ERROR
    assert not output.exists()
