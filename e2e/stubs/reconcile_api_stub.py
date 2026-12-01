"""Local HTTP stub for the S4-E2E-045 room/lease/contract reconciler.

The stub serves the four read-only endpoints consumed by
``e2e/tools/reconcile_rooms.py`` from a JSON fixture and records every request
method/path it receives.  Tests assert that the reconciler only issues GET
requests; the same log can be inspected when running the manual demo.

Fixture shape::

    {
      "rooms": [...],       # served at /api/v1/space/room-status
      "leases": [...],      # served at /api/v1/space/leases
      "contracts": [...],   # served at /api/v1/sales/contracts
      "dashboard": {...}    # served at /api/v1/dashboard/occupancy
    }

Run manually::

    python e2e/stubs/reconcile_api_stub.py \
        --dataset e2e/fixtures/inconsistent_dataset.json \
        --port 8765 --request-log reports/stub-requests.json
"""

from __future__ import annotations

import argparse
import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlparse

ENDPOINTS = {
    "/api/v1/space/room-status": "rooms",
    "/api/v1/space/leases": "leases",
    "/api/v1/sales/contracts": "contracts",
}

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class StubState:
    def __init__(self, dataset: dict[str, Any], request_log: Path | None = None) -> None:
        self.dataset = dataset
        self.request_log = request_log
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        if request_log is not None:
            request_log.parent.mkdir(parents=True, exist_ok=True)

    def record(self, method: str, path: str) -> None:
        entry = {
            "method": method.upper(),
            "path": path,
            "at": datetime.now(UTC).isoformat(),
        }
        with self._lock:
            self.requests.append(entry)
            if self.request_log is not None:
                self.request_log.write_text(
                    json.dumps(self.requests, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )


class _Handler(BaseHTTPRequestHandler):
    server_version = "ReconcileStub/1.0"

    @property
    def state(self) -> StubState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve(self) -> None:
        path = urlparse(self.path).path
        self.state.record(self.command, path)

        if self.command != "GET":
            self._send_json(
                405,
                {"error": "method_not_allowed", "message": "this stub only serves GET requests"},
            )
            return

        if path == "/health":
            self._send_json(200, {"ok": True})
            return

        if path in ENDPOINTS:
            self._send_json(200, {"items": self.state.dataset.get(ENDPOINTS[path], [])})
            return

        if path == "/api/v1/dashboard/occupancy":
            self._send_json(200, self.state.dataset.get("dashboard", {}))
            return

        self._send_json(404, {"error": "not_found", "path": path})

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()

    def do_PUT(self) -> None:
        self._serve()

    def do_PATCH(self) -> None:
        self._serve()

    def do_DELETE(self) -> None:
        self._serve()


class ReconcileStubServer:
    """Context-managed stub server bound to an ephemeral local port."""

    def __init__(
        self,
        dataset: dict[str, Any],
        host: str = "127.0.0.1",
        port: int = 0,
        request_log: Path | None = None,
    ) -> None:
        self.state = StubState(dataset, request_log)
        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.state = self.state  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.state.requests

    def start(self) -> Self:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile endpoint stub (read-only).")
    parser.add_argument("--dataset", required=True, help="path to a JSON fixture")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--request-log", help="write the received request log to this file")
    args = parser.parse_args(argv)

    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    request_log = Path(args.request_log) if args.request_log else None
    server = ReconcileStubServer(dataset, host=args.host, port=args.port, request_log=request_log)
    print(f"stub listening on {server.base_url}")
    if request_log is not None:
        print(f"request log: {request_log}")
    print("press Ctrl+C to stop")
    try:
        server._httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server._httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
