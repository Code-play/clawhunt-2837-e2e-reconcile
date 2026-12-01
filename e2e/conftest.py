"""Pytest bootstrap for the S4-E2E-045 end-to-end tools.

Keeps ``tools`` and ``stubs`` importable when pytest is started from the
repository root or from ``e2e/``.
"""

from __future__ import annotations

import sys
from pathlib import Path

E2E_ROOT = Path(__file__).resolve().parent
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))
