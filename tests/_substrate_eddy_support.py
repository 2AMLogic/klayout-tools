"""Shared loader for the substrate-eddy replay tests. Nothing here is a test."""

import runpy
import sys
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/em/substrate_eddy"


def load_compare(monkeypatch):
    """The globals of `compare.py`, loaded afresh so a test may patch them."""
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return runpy.run_path(str(EXAMPLE / "compare.py"))["main"].__globals__
