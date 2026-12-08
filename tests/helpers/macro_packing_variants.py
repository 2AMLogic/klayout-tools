"""Shared preamble for the macro-packing variant tests (issue #9395).

``tests/test_macro_packing_variants.py`` (the model, the oracle and the
search) and ``tests/test_macro_packing_hierarchy.py`` (the replay through
compose) split from one file that outgrew the per-file size limit; the
fixture paths, the script runners and the manifest helpers moved here.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
DATA = ROOT / "benchmarks" / "macro-packing" / "variants"
CASE = DATA / "case.json"
SEARCH = SCRIPTS / "search_macro_packing.py"
VERIFY = SCRIPTS / "verify_macro_packing.py"
#: The ports' li1 layer and the li1.pin layer ``klt gen-compose`` labels them on.
LI1, LI1_PIN = (67, 20), (67, 5)
HEADER = ["id", "x_nm", "y_nm", "width_nm", "height_nm"]


def run(script: Path, *args, check=True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )
    if check:
        assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    return proc


def search(case: Path, *args) -> dict:
    return json.loads(run(SEARCH, case, *args).stdout)


def verify(case: Path, placement: Path) -> subprocess.CompletedProcess[str]:
    return run(VERIFY, case, placement, check=False)


def manifest(path: Path, doc: dict) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def document() -> dict:
    """The checked-in case, its layout paths made absolute for copies elsewhere."""
    doc = json.loads(CASE.read_text(encoding="utf-8"))
    for block in doc["footprints"].values():
        for shape in (block, *block.get("variants", [])):
            if "layout" in shape:
                shape["layout"]["gds_path"] = str(DATA / "variants.gds")
    return doc


def shapes(doc: dict, block: str) -> list[dict]:
    """A footprint's own rectangle (as ``default``), then its declared variants."""
    own = {k: v for k, v in doc["footprints"][block].items() if k != "variants"}
    return [{"name": "default", **own}, *doc["footprints"][block].get("variants", [])]


def without_variants(path: Path) -> Path:
    """The case as a Phase 1 manifest: the matched group has one rectangle."""
    doc = document()
    del doc["footprints"]["pair"]["variants"]
    return manifest(path, doc)


def replayable(path: Path, pdk_root: Path) -> Path:
    """The case with a PDK, so the saved request runs as saved."""
    doc = document()
    doc["pdk"] = {"variant": "sky130A", "root": str(pdk_root)}
    return manifest(path, doc)


def signs(orientation: str) -> tuple[int, int]:
    """Which axes the orientation negates: ``(sx, sy)``."""
    return (
        -1 if orientation in ("mirror_x", "rotate_180") else 1,
        -1 if orientation in ("mirror_y", "rotate_180") else 1,
    )


def facing(direction: int, signs: tuple[int, int]) -> int:
    """A port's outward direction after the orientation's axis flips."""
    if signs[0] < 0:
        direction = {0: 180, 180: 0}.get(direction, direction)
    if signs[1] < 0:
        direction = {90: 270, 270: 90}.get(direction, direction)
    return direction


def leaf_boxes(cell: kdb.Cell) -> list[tuple[int, int, int, int]]:
    return sorted(
        (i.bbox().left, i.bbox().bottom, i.bbox().right, i.bbox().top)
        for i in cell.each_inst()
    )


def declared_leaves(shape: dict) -> list[tuple[int, int, int, int]]:
    return sorted(tuple(leaf["rect_nm"]) for leaf in shape.get("leaves", []))
