"""Makes the TypeDB client in brain/ importable from the API.

The API runs from backend/, so the repo root is not on the import path.
typedb-driver itself is imported only when a graph query runs.
"""
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

from brain import categories, client as graph  # noqa: E402,F401
