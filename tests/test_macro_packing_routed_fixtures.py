"""The routed-candidate fixtures: their layouts, generators and declarations.

``cells.gds`` and the OTA's three cells are the only geometry the
routed-candidate cases reference; each is checked against its manifest and,
where the generator needs the sky130A PDK, regenerated and compared.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import macro_packing_variants as fixtures

DATA = fixtures.ROOT / "benchmarks" / "macro-packing"
FIXTURE = DATA / "routed-candidates"
CASE, OTA = FIXTURE / "case.json", FIXTURE / "ota-case.json"
CORPUS = DATA.parent / "design-agent/layout-corpus/five-transistor-ota"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, FIXTURE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _deck_resolvable() -> bool:
    from klayout_tools import pdk

    try:
        pdk.find_pdk("sky130A")
    except pdk.PdkNotFoundError:
        return False
    return True


needs_pdk = pytest.mark.skipif(
    not _deck_resolvable(), reason="sky130A is not resolvable (klt gen needs it)"
)


def _read(path: Path) -> kdb.Layout:
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _corners(box) -> tuple[int, int, int, int]:
    return (box.left, box.bottom, box.right, box.top)


def _shapes(path: Path) -> dict[str, list[tuple]]:
    """Every top cell's shapes as sorted boxes, the one thing a rewrite may keep."""
    layout = _read(path)
    return {
        cell.name: sorted(
            (
                layout.get_info(li).layer,
                layout.get_info(li).datatype,
                *_corners(shape.box),
            )
            for li in layout.layer_indexes()
            for shape in cell.shapes(li).each()
        )
        for cell in layout.top_cells()
    }


def _pad_covers(cell, layer, port: dict) -> bool:
    return any(
        shape.box.contains(port["x_nm"], port["y_nm"])
        for shape in cell.shapes(layer).each()
    )


def test_cells_fixture_matches_its_manifest_and_generator(tmp_path):
    """The committed cells hash to the manifest's source and regenerate to
    the same shapes; each measures its rectangle and pads its ports."""
    doc = json.loads(CASE.read_text())
    gds = FIXTURE / "cells.gds"
    assert hashlib.sha256(gds.read_bytes()).hexdigest() == doc["source"]["sha256"]
    regenerated = tmp_path / gds.name
    _load("make_cells").write(regenerated)
    assert _shapes(gds) == _shapes(regenerated)
    layout = _read(gds)
    met1 = layout.layer(68, 20)
    for fp in doc["footprints"].values():
        cell = layout.cell(fp["layout"]["cell_name"])
        assert (cell.bbox().width(), cell.bbox().height()) == (
            fp["width_nm"],
            fp["height_nm"],
        )
        assert all(_pad_covers(cell, met1, port) for port in fp.get("ports", []))


def test_ota_cells_measure_their_declared_rectangles():
    """Offline: each committed OTA cell's box is the rectangle the case declares."""
    doc = json.loads(OTA.read_text())
    for name, fp in doc["footprints"].items():
        layout = _read(FIXTURE / fp["layout"]["gds_path"])
        (top,) = layout.top_cells()
        source = doc["source"]["cells"][name]
        assert top.name == fp["layout"]["cell_name"]
        assert (
            hashlib.sha256((FIXTURE / source["path"]).read_bytes()).hexdigest()
            == source["sha256"]
        )
        assert (top.bbox().width(), top.bbox().height()) == (
            fp["width_nm"],
            fp["height_nm"],
        )
        for port in fp.get("ports", []):
            assert 0 <= port["x_nm"] <= fp["width_nm"]
            assert 0 <= port["y_nm"] <= fp["height_nm"]


@needs_pdk
def test_ota_cells_regenerate_byte_for_byte_from_the_frozen_recipe(tmp_path):
    assert _load("make_ota_cells").write(tmp_path) == ["tail", "diffpair", "mirror"]
    for cell in (FIXTURE / "ota").glob("*.gds"):
        assert cell.read_bytes() == (tmp_path / cell.name).read_bytes(), cell.name


@needs_pdk
def test_ota_case_ports_are_the_generated_ports_from_each_lower_left(tmp_path):
    """The case declares each generated port in nm from its cell's lower-left corner."""
    sys.path.insert(0, str(fixtures.SCRIPTS))
    from design_agent_benchmark_layout import run_recipe

    recipe = json.loads((CORPUS / "recipe.json").read_text())
    work = tmp_path / "work"
    run_recipe({**recipe, "steps": recipe["steps"][:-1]}, work)
    case = json.loads(OTA.read_text())
    for step in recipe["steps"][:-1]:
        report = json.loads((work / f"{step['id']}.json").read_text())
        bbox = report["bbox_um"]
        ports = {
            p["name"]: (
                round((p["x_um"] - bbox["x0"]) * 1000),
                round((p["y_um"] - bbox["y0"]) * 1000),
            )
            for p in report["ports"]
        }
        fp = case["footprints"][step["id"]]
        assert ports == {p["name"]: (p["x_nm"], p["y_nm"]) for p in fp["ports"]}
        size = (
            round((bbox["x1"] - bbox["x0"]) * 1000),
            round((bbox["y1"] - bbox["y0"]) * 1000),
        )
        assert size == (fp["width_nm"], fp["height_nm"])
