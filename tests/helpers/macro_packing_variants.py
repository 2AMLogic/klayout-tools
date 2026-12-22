"""Shared preamble for the macro-packing variant tests (issues #9395, #9985).

``tests/test_macro_packing_variants.py`` (the model, the oracle and the
search) and ``tests/test_macro_packing_hierarchy.py`` (the replay through
compose, and flexible groups) split from one file that outgrew the per-file
size limit; the fixture paths, the script runners, the manifest helpers and
the checks that read a composed stream back moved here. The routing-space
tests (#10004) share the same paths and runners.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from itertools import combinations
from pathlib import Path

import klayout.db as kdb

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
DATA = ROOT / "benchmarks" / "macro-packing" / "variants"
CASE = DATA / "case.json"
#: The Phase 3 fixtures (#9985): flexible groups that interlock or exchange.
INTERLOCK = ROOT / "benchmarks" / "macro-packing" / "interlock"
#: The Phase 4 fixtures (#10004): declared routing space a dense arrangement blocks.
SPACE = ROOT / "benchmarks" / "macro-packing" / "space"
SEARCH = SCRIPTS / "search_macro_packing.py"
VERIFY = SCRIPTS / "verify_macro_packing.py"
#: The ports' li1 layer and the li1.pin layer ``klt gen-compose`` labels them on.
LI1, LI1_PIN = (67, 20), (67, 5)
HEADER = ["id", "x_nm", "y_nm", "width_nm", "height_nm"]
#: The header the search writes when a selected size is ambiguous (#9985).
NAMED = [*HEADER, "variant"]


def run(script: Path, *args, check=True, cwd=None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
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


def document(case: Path = CASE, gds: Path = DATA / "variants.gds") -> dict:
    """A checked-in case, its layout paths made absolute for copies elsewhere."""
    doc = json.loads(case.read_text(encoding="utf-8"))
    for block in doc["footprints"].values():
        for shape in (block, *block.get("variants", [])):
            if "layout" in shape:
                shape["layout"]["gds_path"] = str(gds)
    return doc


def interlock(stem: str = "interlock") -> dict:
    """A checked-in interlock fixture, its layout paths made absolute."""
    return document(INTERLOCK / f"{stem}-case.json", INTERLOCK / "interlock.gds")


def sealed(doc: dict) -> dict:
    """The case with every group sealed into one rectangle: straight cuts only."""
    for block in doc["footprints"].values():
        block.pop("flexible", None)
    return doc


def space() -> dict:
    """The routing-space fixture as declared, channels, corridor and pin access."""
    return json.loads((SPACE / "dense-case.json").read_text(encoding="utf-8"))


def unrouted(doc: dict) -> dict:
    """The same case with no routing space declared: the absent-constraint control."""
    del doc["routing"]
    for block in doc["footprints"]:
        for shape in shapes(doc, block):
            for port in shape.get("ports", []):
                port.pop("access_sides", None)
    return doc


def write_rows(path: Path, rows: list[dict], header: list[str] = HEADER) -> Path:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)
    return path


def read_rows(path: Path) -> list[dict]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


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


def absolute_leaves(inst: kdb.Instance) -> list[tuple[int, int, int, int]]:
    """The rectangles an instance's own child instances cover, in top coordinates."""
    return sorted(
        (b.left, b.bottom, b.right, b.top)
        for b in (i.bbox().transformed(inst.trans) for i in inst.cell.each_inst())
    )


def oriented_leaves(shape: dict) -> list[tuple[int, int, int, int]]:
    """A rectangle's declared leaves where its orientation puts them."""
    sx, sy = signs(shape.get("orientations", ["none"])[0])
    out = []
    for leaf in shape.get("leaves", []):
        x0, y0, x1, y1 = leaf["rect_nm"]
        if sx < 0:
            x0, x1 = shape["width_nm"] - x1, shape["width_nm"] - x0
        if sy < 0:
            y0, y1 = shape["height_nm"] - y1, shape["height_nm"] - y0
        out.append((x0, y0, x1, y1))
    return out


def check_stream(tmp_path: Path, doc: dict, result: dict, name: str) -> dict:
    """Read ``request.gds`` back and check every block against the manifest.

    The expected cell, orientation, instance translation and leaf occupancy
    come from the manifest and the search's targets, never from its
    verification block or compose's report. Returns ``placed``:
    ``block -> (variant, signs, lower left, absolute leaf boxes, instance box)``.
    """
    layout = kdb.Layout()
    layout.read(str(tmp_path / "request.gds"))
    top = layout.top_cell()
    assert top.name == name
    source = kdb.Layout()
    source.read(next(iter(doc["footprints"].values()))["layout"]["gds_path"])
    placed = {}
    for inst in top.each_inst():
        block, cell_name = inst.cell.name.split("__", 1)
        variant = next(
            s for s in shapes(doc, block) if s["layout"]["cell_name"] == cell_name
        )
        assert variant["name"] == result["variants"][block]
        turn = signs(variant.get("orientations", ["none"])[0])
        assert inst.trans * kdb.Vector(1, 0) == kdb.Vector(turn[0], 0)
        assert inst.trans * kdb.Vector(0, 1) == kdb.Vector(0, turn[1])
        box = source.cell(cell_name).bbox()
        assert (box.width(), box.height()) == (
            variant["width_nm"],
            variant["height_nm"],
        )
        target = result["placement"]["target_bbox_um"][block]
        lower = (round(target["x"] * 1000), round(target["y"] * 1000))
        assert inst.trans.disp == kdb.Vector(
            lower[0] - min(turn[0] * box.left, turn[0] * box.right),
            lower[1] - min(turn[1] * box.bottom, turn[1] * box.top),
        )
        assert (inst.bbox().left, inst.bbox().bottom) == lower
        # The group stays whole: its leaves sit where the variant declares.
        assert leaf_boxes(inst.cell) == declared_leaves(variant)
        box = inst.bbox()
        placed[block] = (
            variant,
            turn,
            lower,
            absolute_leaves(inst),
            (box.left, box.bottom, box.right, box.top),
        )
    assert set(placed) == set(doc["footprints"])
    return {"layout": layout, "top": top, "placed": placed}


#: One axis-aligned rectangle in nm: ``(x0, y0, x1, y1)``.
Rect = tuple[int, int, int, int]


def gap(a: Rect, b: Rect) -> int:
    """Axis-aligned separation of two rectangles, negative when they overlap."""
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def overlaps(a: Rect, b: Rect) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def box_of(row: dict) -> Rect:
    """The rectangle a placement row names."""
    x, y = int(row["x_nm"]), int(row["y_nm"])
    return (x, y, x + int(row["width_nm"]), y + int(row["height_nm"]))


def placed_leaves(doc: dict, rows: list[dict]) -> dict[str, list[Rect]]:
    """Where each row's leaves land, read from the manifest and the row alone."""
    out = {}
    for row in rows:
        shape = next(
            s
            for s in shapes(doc, row["id"])
            if s["name"] == row.get("variant", "default")
        )
        x, y = int(row["x_nm"]), int(row["y_nm"])
        out[row["id"]] = [
            (a + x, b + y, c + x, d + y) for a, b, c, d in oriented_leaves(shape)
        ]
    return out


def worst_gap(leaves: dict[str, list[Rect]]) -> int:
    """The smallest separation between leaves of different groups."""
    placed = [(block, rect) for block, rects in leaves.items() for rect in rects]
    return min(gap(a[1], b[1]) for a, b in combinations(placed, 2) if a[0] != b[0])


def check_pins(doc: dict, result: dict, report: dict, stream: dict) -> None:
    """Every top-level pin: on its layer in the stream, where the search said."""
    layout, top, placed = stream["layout"], stream["top"], stream["placed"]
    labels = {}
    for layer in layout.layer_indexes():
        for shape in top.shapes(layer).each():
            if shape.is_text():
                info = layout.get_info(layer)
                labels[shape.text.string] = (
                    shape.text.trans.disp.x,
                    shape.text.trans.disp.y,
                    (info.layer, info.datatype),
                )
    assert len(result["pins"]) == len(doc["pins"])
    for pin, claim in zip(doc["pins"], result["pins"], strict=True):
        variant, turn, lower = placed[pin["block"]][:3]
        port = next(p for p in variant["ports"] if p["name"] == pin["port"])
        offset = (
            variant["width_nm"] - port["x_nm"] if turn[0] < 0 else port["x_nm"],
            variant["height_nm"] - port["y_nm"] if turn[1] < 0 else port["y_nm"],
        )
        expected = (lower[0] + offset[0], lower[1] + offset[1])
        assert labels[pin["net"]] == (*expected, LI1_PIN)
        assert (round(claim["x_um"] * 1000), round(claim["y_um"] * 1000)) == expected
        assert claim["layer"] == {"layer": LI1[0], "datatype": LI1[1]}
        assert claim["direction_deg"] == facing(port["direction_deg"], turn)
        composed = next(p for p in report["ports"] if p["name"] == pin["net"])
        assert (composed["block"], composed["port"]) == (pin["block"], pin["port"])
        assert (
            round(composed["x_um"] * 1000),
            round(composed["y_um"] * 1000),
        ) == expected
        assert composed["direction_deg"] == claim["direction_deg"]
