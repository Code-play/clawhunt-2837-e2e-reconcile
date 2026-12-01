"""Regenerate the committed diff-CSV samples from the shipped fixtures.

Usage (from the repository root)::

    uv run --python 3.13 --no-project -- python e2e/tools/generate_samples.py

The script starts the local read-only stub for each fixture, runs the real
reconciler against it, and writes the resulting CSV to ``e2e/samples/``.  It is
a development helper; the production entry point remains
``e2e/tools/reconcile_rooms.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

from stubs.reconcile_api_stub import ReconcileStubServer

from tools.reconcile_rooms import run

FIXTURES = E2E_ROOT / "fixtures"
SAMPLES = E2E_ROOT / "samples"
TODAY = "2026-11-30"

CASES = (
    ("consistent_dataset.json", "diff_consistent.csv"),
    ("inconsistent_dataset.json", "diff_inconsistent.csv"),
    ("occupancy_mismatch_dataset.json", "diff_occupancy_mismatch.csv"),
)


def main() -> int:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    failures = 0
    for fixture, sample in CASES:
        dataset = json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))
        output = SAMPLES / sample
        with ReconcileStubServer(dataset) as stub:
            code = run(
                [
                    "--base-url",
                    stub.base_url,
                    "--env",
                    "test",
                    "--today",
                    TODAY,
                    "--output",
                    str(output),
                ]
            )
            methods = sorted({request["method"] for request in stub.requests})
        print(f"[generate_samples] {fixture} -> {sample} exit={code} methods={methods}")
        if methods != ["GET"]:
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
