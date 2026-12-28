"""Shared inputs for the hierarchical sky130 extraction tests.

The layout is the ``scripts/sky130_hierarchical_extract_bench.py``
PMOS array (side 4: 16 instances, two private diffusions per instance, a
shared gate column and well row per row and column).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import klayout.db as kdb

_SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "scripts"
    / ("sky130_hierarchical_extract_bench.py")
)
_spec = importlib.util.spec_from_file_location("sky130_hierarchical_bench", _SCRIPT)
assert _spec is not None and _spec.loader is not None
bench = importlib.util.module_from_spec(_spec)
sys.modules["sky130_hierarchical_bench"] = bench
_spec.loader.exec_module(bench)

LEFT, RIGHT = (350, 600), (1650, 600)  # the two private diffusions of a row


def write_side4(tmp_path: Path) -> str:
    """Write the side-4 array under ``tmp_path`` and return its path."""
    path = tmp_path / "array.gds"
    bench.write_array(path, 4)
    return str(path)


def _write_layout(path: Path, layout: kdb.Layout) -> str:
    layout.write(str(path))
    return str(path)
