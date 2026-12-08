"""Replaying a variant selection through compose, checked against the stream (#9395).

The search saves a ``klt gen-compose`` request for its selected variants.
The replay is checked independently of the search: instance transforms and
pin labels are recomputed from the manifest and the source cells, never from
the search's own report or compose's response.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json

import klayout.db as kdb
import pytest

from helpers import macro_packing_variants as fixtures
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from test_gen_compose import pdk_root as pdk_root

DATA, SEARCH = fixtures.DATA, fixtures.SEARCH
LI1, LI1_PIN = fixtures.LI1, fixtures.LI1_PIN


@pytest.mark.usefixtures("pdk_isolation")
def test_saved_request_replays_variants_ports_and_instances(tmp_path, pdk_root, capsys):
    from klayout_tools.cli import main

    case = fixtures.replayable(tmp_path / "case.json", pdk_root)
    request_path = tmp_path / "request.json"
    result = fixtures.search(
        case, "--work-limit", 16, "--compose-request", request_path
    )
    saved = json.loads(request_path.read_text())
    doc = fixtures.document()
    assert saved["placement"] == result["placement"]
    assert saved["pins"] == doc["pins"]
    assert saved["pdk"] == {"variant": "sky130A", "root": str(pdk_root)}
    assert saved["options"] == {
        "cell_name": "matched-pair-parent",
        "output": str(tmp_path / "request.gds"),
    }
    assert [
        (b["id"], b["cell"]["cell_name"], b["orientation"]) for b in saved["blocks"]
    ] == [
        ("pad", "pad", "rotate_180"),
        ("pair", "pair_wide", "mirror_x"),
    ]
    assert main(["gen-compose", str(request_path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["warnings"] == []
    assert [(b["id"], b["placed_cell_name"]) for b in report["blocks"]] == [
        ("pad", "pad__pad"),
        ("pair", "pair__pair_wide"),
    ]

    # Independent of the search and of compose's report: the stream and the
    # manifest decide every expected transform and pin position.
    layout = kdb.Layout()
    layout.read(str(tmp_path / "request.gds"))
    top = layout.top_cell()
    assert top.name == "matched-pair-parent"
    source = kdb.Layout()
    source.read(str(DATA / "variants.gds"))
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
    placed = {}
    for inst in top.each_inst():
        block, cell_name = inst.cell.name.split("__", 1)
        variant = next(
            s
            for s in fixtures.shapes(doc, block)
            if s["layout"]["cell_name"] == cell_name
        )
        assert variant["name"] == result["variants"][block]
        signs = fixtures.signs(variant["orientations"][0])
        assert inst.trans * kdb.Vector(1, 0) == kdb.Vector(signs[0], 0)
        assert inst.trans * kdb.Vector(0, 1) == kdb.Vector(0, signs[1])
        box = source.cell(cell_name).bbox()
        assert (box.width(), box.height()) == (
            variant["width_nm"],
            variant["height_nm"],
        )
        target = result["placement"]["target_bbox_um"][block]
        lower = (round(target["x"] * 1000), round(target["y"] * 1000))
        assert inst.trans.disp == kdb.Vector(
            lower[0] - min(signs[0] * box.left, signs[0] * box.right),
            lower[1] - min(signs[1] * box.bottom, signs[1] * box.top),
        )
        assert (inst.bbox().left, inst.bbox().bottom) == lower
        # The matched group stays whole: its leaves sit where the variant declares.
        assert fixtures.leaf_boxes(inst.cell) == fixtures.declared_leaves(variant)
        placed[block] = (variant, signs, lower)
    assert set(placed) == {"pad", "pair"}

    assert len(result["pins"]) == len(doc["pins"])
    for pin, claim in zip(doc["pins"], result["pins"], strict=True):
        variant, signs, lower = placed[pin["block"]]
        port = next(p for p in variant["ports"] if p["name"] == pin["port"])
        offset = (
            variant["width_nm"] - port["x_nm"] if signs[0] < 0 else port["x_nm"],
            variant["height_nm"] - port["y_nm"] if signs[1] < 0 else port["y_nm"],
        )
        expected = (lower[0] + offset[0], lower[1] + offset[1])
        assert labels[pin["net"]] == (*expected, LI1_PIN)
        assert (round(claim["x_um"] * 1000), round(claim["y_um"] * 1000)) == expected
        assert claim["layer"] == {"layer": LI1[0], "datatype": LI1[1]}
        assert claim["direction_deg"] == fixtures.facing(port["direction_deg"], signs)
        composed = next(p for p in report["ports"] if p["name"] == pin["net"])
        assert (composed["block"], composed["port"]) == (pin["block"], pin["port"])
        assert (
            round(composed["x_um"] * 1000),
            round(composed["y_um"] * 1000),
        ) == expected
        assert composed["direction_deg"] == claim["direction_deg"]


def test_request_resolves_relative_layout_paths_against_the_manifest(tmp_path):
    request = tmp_path / "request.json"
    fixtures.search(fixtures.CASE, "--work-limit", 16, "--compose-request", request)
    saved = json.loads(request.read_text())
    assert {b["cell"]["gds_path"] for b in saved["blocks"]} == {
        str(DATA / "variants.gds")
    }
    assert saved["options"]["output"] == str(tmp_path / "request.gds")
    assert "pdk" not in saved


def test_replay_refuses_what_it_cannot_place(tmp_path):
    witness = tmp_path / "wide.csv"
    fixtures.search(fixtures.CASE, "--work-limit", 16, "--csv", witness)
    request = tmp_path / "request.json"
    proc = fixtures.run(
        SEARCH,
        fixtures.CASE,
        "--work-limit",
        0,
        "--compose-request",
        request,
        check=False,
    )
    assert (proc.returncode, request.exists()) == (2, False)
    assert "no legal placement to replay" in proc.stderr

    bare = fixtures.document()
    del bare["footprints"]["pair"]["variants"][0]["layout"]
    proc = fixtures.run(
        SEARCH,
        fixtures.manifest(tmp_path / "bare.json", bare),
        "--initial",
        witness,
        "--work-limit",
        0,
        "--compose-request",
        request,
        check=False,
    )
    assert (proc.returncode, request.exists()) == (2, False)
    assert "'pair' at variant 'wide' has no layout" in proc.stderr

    wrong = fixtures.document()
    wrong["footprints"]["pair"]["variants"][0]["layout"]["cell_name"] = "pair_tall"
    proc = fixtures.run(
        SEARCH,
        fixtures.manifest(tmp_path / "wrong.json", wrong),
        "--initial",
        witness,
        "--work-limit",
        0,
        "--compose-request",
        request,
        check=False,
    )
    assert (proc.returncode, request.exists()) == (2, False)
    assert "measures 20 x 50 nm, not the declared 50 x 20 nm" in proc.stderr


def test_layout_fixture_matches_its_manifest_and_generator(tmp_path):
    doc = fixtures.document()
    gds = DATA / "variants.gds"
    assert hashlib.sha256(gds.read_bytes()).hexdigest() == doc["source"]["sha256"]
    spec = importlib.util.spec_from_file_location(
        "make_variants", DATA / "make_variants.py"
    )
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    regenerated = tmp_path / "variants.gds"
    generator.write(regenerated)
    for path in (gds, regenerated):
        layout = kdb.Layout()
        layout.read(str(path))
        li1 = layout.layer(*LI1)
        for block in doc["footprints"]:
            for shape in fixtures.shapes(doc, block):
                cell = layout.cell(shape["layout"]["cell_name"])
                box = cell.bbox()
                assert (box.left, box.bottom, box.right, box.top) == (
                    0,
                    0,
                    shape["width_nm"],
                    shape["height_nm"],
                )
                assert fixtures.leaf_boxes(cell) == fixtures.declared_leaves(shape)
                pads = [s.box for s in cell.shapes(li1).each()]
                assert all(
                    any(pad.contains(port["x_nm"], port["y_nm"]) for pad in pads)
                    for port in shape["ports"]
                )
