"""The recorded two-port spiral comparison (issue #10061), for its replay
tests."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/em/spiral_two_port"
RESULTS = EXAMPLE / "comparison.json"


@pytest.fixture(scope="module")
def compare():
    """The globals of `compare.py`."""
    saved = sys.path.copy()
    try:
        yield runpy.run_path(str(EXAMPLE / "compare.py"))["main"].__globals__
    finally:
        sys.path[:] = saved


@pytest.fixture(scope="module")
def recorded():
    return json.loads(RESULTS.read_text())
