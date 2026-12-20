#!/usr/bin/env python3
"""Write ``ota/*.gds``: the five-transistor OTA's blocks as its recipe generates them.

The blocks are the three generator steps of the frozen layout corpus
(#8894, ``benchmarks/design-agent/layout-corpus/five-transistor-ota``), each
written without timestamps so the stream's bytes are fixed. The candidate case
``ota-case.json`` references them; the tests regenerate them and compare the
bytes. Needs the sky130A PDK the generators draw with:

    uv run --frozen python benchmarks/macro-packing/routed-candidates/make_ota_cells.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import klayout.db as kdb

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from design_agent_benchmark_layout import run_recipe  # noqa: E402

RECIPE = ROOT / "benchmarks/design-agent/layout-corpus/five-transistor-ota/recipe.json"


def write(out: Path) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    recipe = json.loads(RECIPE.read_text())
    steps = recipe["steps"][:-1]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        run_recipe({**recipe, "steps": steps}, work)
        options = kdb.SaveLayoutOptions()
        options.gds2_write_timestamps = False
        for step in steps:
            layout = kdb.Layout()
            layout.read(str(work / f"{step['id']}.gds"))
            layout.write(str(out / f"{step['id']}.gds"), options)
    return [step["id"] for step in steps]


if __name__ == "__main__":
    print(" ".join(write(HERE / "ota")))
