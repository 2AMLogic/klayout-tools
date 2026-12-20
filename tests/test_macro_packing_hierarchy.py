"""Replaying a variant selection through compose, checked against the stream (#9395).

The search saves a ``klt gen-compose`` request for its selected variants.
The replay is checked independently of the search: instance transforms and
pin labels are recomputed from the manifest and the source cells, never from
the search's own report or compose's response. A flexible group's replay
(#9985) is held to the same checks, leaf by leaf.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from decimal import Decimal
from itertools import combinations

import klayout.db as kdb
import pytest

from helpers import macro_packing_variants as fixtures
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from test_gen_compose import pdk_root as pdk_root

DATA, SEARCH, INTERLOCK = fixtures.DATA, fixtures.SEARCH, fixtures.INTERLOCK
LI1, LI1_PIN = fixtures.LI1, fixtures.LI1_PIN
gap, overlaps = fixtures.gap, fixtures.overlaps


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
    stream = fixtures.check_stream(tmp_path, doc, result, "matched-pair-parent")
    assert set(stream["placed"]) == {"pad", "pair"}
    # The matched group stays whole: its leaves sit where the variant declares.
    assert stream["placed"]["pair"][3] == [(0, 30, 20, 50), (30, 30, 50, 50)]
    fixtures.check_pins(doc, result, report, stream)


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


@pytest.mark.parametrize(
    ("case", "gds", "generator"),
    [
        (fixtures.CASE, DATA / "variants.gds", "make_variants.py"),
        *[
            (
                INTERLOCK / f"{stem}-case.json",
                INTERLOCK / "interlock.gds",
                "make_interlock.py",
            )
            for stem in ("interlock", "snug", "exchange")
        ],
    ],
)
def test_layout_fixture_matches_its_manifest_and_generator(
    tmp_path, case, gds, generator
):
    doc = fixtures.document(case, gds)
    assert hashlib.sha256(gds.read_bytes()).hexdigest() == doc["source"]["sha256"]
    spec = importlib.util.spec_from_file_location(gds.stem, gds.with_name(generator))
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    regenerated = tmp_path / gds.name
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


@pytest.mark.usefixtures("pdk_isolation")
def test_saved_request_replays_interlocked_alternatives(tmp_path, pdk_root, capsys):
    """A flexible group's replay is read back leaf by leaf (#9985)."""
    from klayout_tools.cli import main

    doc = fixtures.interlock()
    doc["pdk"] = {"variant": "sky130A", "root": str(pdk_root)}
    case = fixtures.manifest(tmp_path / "case.json", doc)
    request_path = tmp_path / "request.json"
    result = fixtures.search(
        case, "--work-limit", 64, "--compose-request", request_path
    )
    saved = json.loads(request_path.read_text())
    assert saved["placement"] == result["placement"]
    assert [
        (b["id"], b["cell"]["cell_name"], b["orientation"]) for b in saved["blocks"]
    ] == [
        ("ana", "ana_pair_small", "none"),
        ("ctl", "ctl_open_tl", "none"),
        ("dll", "dll_b", "mirror_x"),
    ]
    assert main(["gen-compose", str(request_path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["warnings"] == []

    # The stream, not the search: the mirrored alternatives are the cells
    # written, each leaf sits where its declaration puts it after the
    # orientation, and the written leaves keep the clearance inside the core.
    stream = fixtures.check_stream(tmp_path, doc, result, "interlock")
    placed = stream["placed"]
    assert [placed["dll"][3], placed["ctl"][3]] == [
        [(0, 32, 10, 52), (0, 52, 30, 62)],
        [(12, 30, 42, 40), (32, 42, 42, 62)],
    ]
    for a, b in combinations(placed.values(), 2):
        assert overlaps(a[4], b[4])
    assert (
        min(
            gap(x, y)
            for p, q in combinations(placed.values(), 2)
            for x in p[3]
            for y in q[3]
        )
        == 2
    )
    assert all(
        0 <= a and 0 <= b and c <= 62 and d <= 62
        for entry in placed.values()
        for a, b, c, d in entry[3]
    )
    fixtures.check_pins(doc, result, report, stream)


def _pin_precision_case(axis, origin, mirrored_default):
    def xy(along, across):
        return (along, across) if axis == "x" else (across, along)

    def rectangle(mirrored):
        width, height = xy(4, 2)
        ports = []
        for name, offset in (("P", 3 if mirrored else 4), ("Q", 2)):
            x, y = xy(offset, 2)
            ports.append(
                {
                    "name": name,
                    "x_nm": x,
                    "y_nm": y,
                    "layer": {"layer": 67, "datatype": 20},
                    "access_sides": ["top" if axis == "x" else "right"],
                }
            )
        return {
            "width_nm": width,
            "height_nm": height,
            "ports": ports,
            "orientations": [f"mirror_{axis}" if mirrored else "none"],
        }

    return {
        "schema_version": 1,
        "case_id": "pin-precision",
        "core_nm": [*xy(origin, 0), *xy(origin + 6, 4)],
        "regions_nm": {},
        "clearance_nm": 0,
        "target": {"open_fraction_max": [1, 2]},
        "routing": {"access_nm": 1},
        "footprints": {
            "block": {
                "kind": "analog",
                **rectangle(mirrored_default),
                "variants": [{"name": "alternate", **rectangle(not mirrored_default)}],
            }
        },
        "pins": [{"net": port, "block": "block", "port": port} for port in ("P", "Q")],
    }


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("mirrored_default", [False, True])
@pytest.mark.parametrize("origin", [0, 10**16])
def test_search_keeps_exact_transformed_pins(tmp_path, axis, mirrored_default, origin):
    doc = _pin_precision_case(axis, origin, mirrored_default)
    path = fixtures.manifest(tmp_path / "case.json", doc)
    raw = fixtures.run(SEARCH, path, "--work-limit", 0)
    result = json.loads(raw.stdout, parse_float=Decimal)
    assert result["outcome"] == "verified_geometry"
    exact = "alternate" if mirrored_default else "default"
    expected = [exact] if origin else ["default", "alternate"]
    assert [c["variants"]["block"] for c in result["candidates"]] == expected
    winner = result["candidates"][0]
    assert (result["variants"], result["pins"]) == (winner["variants"], winner["pins"])
    for candidate in result["candidates"]:
        mirrored = candidate["variants"]["block"] != exact
        assert {
            pin["net"]: pin[f"{axis}_um"] * 1000 - origin for pin in candidate["pins"]
        } == {"P": 1 if mirrored else 4, "Q": 2}
