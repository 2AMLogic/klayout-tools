"""Curated sky130 DRC, tap distance and the router grid on completed rows."""

import klayout.db as kdb
import pytest

from cmos_row_geometry_support import build, cases, placed, region, written
from cmos_row_plan_support import ROLES
from klayout_tools.cmos_row import RowError, normalize_spice_row
from klayout_tools.cmos_row_geometry import write_row_geometry
from klayout_tools.cmos_row_grid import build_row_grid
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.drc import run_drc
from klayout_tools.tap_distance import run_tap_distance

CASES = [name for name, _, _ in cases()]
#: FEOL and BEOL rules the completed row exercises, by deck id.
EXERCISED = [
    "diff.width.1",
    "diff.space.1",
    "tap.width.1",
    "poly.width.1",
    "poly.space.1",
    "poly.endcap.diff.1",
    "licon1.width.1",
    "diff.enclosing.licon.1",
    "poly.enclosing.licon.1",
    "li1.enclosing_adjacent.licon1.1",
    "tap.enclosing_adjacent.licon.1",
    "npc.width.1",
    "nsdm.width.1",
    "psdm.width.1",
    "nwell.width.1",
    "tap.enclosed.nwell.1",
    "mcon.width.1",
    "met1.width.1",
    "met1.enclosing_adjacent.mcon.1",
    "met1.area.1",
    "diff.ongrid.1",
    "poly.ongrid.1",
    "licon1.ongrid.1",
    "li1.ongrid.1",
    "mcon.ongrid.1",
    "met1.ongrid.1",
    "nwell.ongrid.1",
]


def case(name):
    return next(c for c in cases() if c[0] == name)


def gds(name, path):
    _, row, plan = case(name)
    doc = build(row, plan)
    return doc, write_row_geometry(doc, path)


@pytest.mark.parametrize("name", CASES)
def test_curated_sky130_drc_is_clean(name, tmp_path):
    """The completed, unrouted row has zero violations on the curated deck, and
    the rules its wells, ties, contacts and rails depend on were checked."""
    doc, path = gds(name, tmp_path / "row.gds")
    report = run_drc(path, "sky130")
    assert (report["status"], report["violation_count"], report["violations"]) == (
        "clean",
        0,
        [],
    )
    assert set(EXERCISED) <= set(report["coverage"]["rules_checked"])


def test_close_npc_shapes_are_merged(tmp_path):
    """Gate contacts 635 DBU apart leave 265 DBU between their npc squares,
    under npc.2's 270 DBU: the two are bridged into one shape."""
    spice = tmp_path / "cell.spice"
    spice.write_text(
        ".subckt cell Z A B C Q R VDD VSS\n"
        "M1 MID A VSS VSS nmos W=1u L=0.15u\n"
        "M2 Z B MID VSS nmos W=1u L=0.38u\n"
        "M3 Z A VDD VDD pmos W=1u L=0.15u\n"
        "M4 Q C R VDD pmos W=1u L=0.27u\n"
        ".ends\n"
    )
    row = normalize_spice_row(spice, top="cell", pdk="sky130", dbu_um=0.001, **ROLES)
    doc = build(row, plan_row(row))
    columns = sorted({d["column_dbu"] for pol in "np" for d in placed(doc, pol)})
    assert [b - a for a, b in zip(columns, columns[1:], strict=False)][-1] == 635
    loaded, top = written(doc, tmp_path / "row.gds")
    npc = region(loaded, top, doc["layers"]["npc.drawing"])
    assert npc.count() == len(columns) - 1
    assert npc.space_check(270).count() == 0
    report = run_drc(str(tmp_path / "row.gds"), "sky130")
    assert (report["status"], report["violations"]) == ("clean", [])


def test_drc_sees_a_tie_outside_its_well(tmp_path):
    """Negative control: moving the n+ tie band out of the n-well must fire."""
    doc, path = gds("nand", tmp_path / "row.gds")
    layout = kdb.Layout()
    layout.read(path)
    top = layout.top_cell()
    tap = layout.layer(*doc["layers"]["tap.drawing"])
    for shape in list(top.shapes(tap).each()):
        if shape.bbox().bottom > doc["bounds_dbu"][3] // 2:
            shape.transform(kdb.Trans(-500, 0))
    out = tmp_path / "moved.gds"
    layout.write(str(out))
    rules = {v["rule"] for v in run_drc(str(out), "sky130")["violations"]}
    assert "tap.enclosed.nwell.1" in rules


@pytest.mark.parametrize("name", CASES)
def test_every_diffusion_point_is_within_a_tie_reach(name, tmp_path):
    """p+ diffusion inside each n-well lies within 6 um of an n+ tie, and n+
    diffusion within 6 um of a p+ tie: no tap-distance violation."""
    _, path = gds(name, tmp_path / "row.gds")
    inside = run_tap_distance(
        path, "65/20 & 94/20", "65/44 & 93/44", 6.0, island="64/20"
    )
    assert (inside["status"], inside["violation_count"]) == ("pass", 0)
    assert inside["islands"] and all(
        i["status"] == "pass" and i["tap_count"] for i in inside["islands"]
    )
    outside = run_tap_distance(path, "65/20 & 93/44", "65/44 & 94/20", 6.0)
    assert (outside["status"], outside["violation_count"]) == ("pass", 0)
    assert outside["measurement"]["measured_max_distance_um"] < 6.0


def test_tap_distance_fails_when_the_reach_is_too_small(tmp_path):
    _, path = gds("nand", tmp_path / "row.gds")
    report = run_tap_distance(path, "65/20 & 93/44", "65/44 & 94/20", 0.1)
    assert report["status"] == "fail" and report["violation_count"] >= 1
    assert all(v["rule"] == "tap_distance.too_far" for v in report["violations"])


def grid_for(doc, net):
    """The router grid of the row's handoff for routing ``net``."""
    return build_row_grid(
        pdk="sky130",
        variant="sky130A",
        dbu_um=doc["dbu_um"],
        bounds_dbu=doc["bounds_dbu"],
        access=doc["access"],
        obstacles=doc["obstacles"],
        net=net,
    )


@pytest.mark.parametrize("name", CASES)
def test_router_grid_accepts_the_handoff(name):
    """The handoff is on met1 throughout, so ``build_row_grid`` accepts every
    entry; each rail and tie pad holds a node of its own net's grid, and every
    node the grid files under an entry lies inside that entry's box.

    S/D and gate pads between the grid's 460 DBU x-tracks hold no node: a gate
    column sits 335 DBU from the S/D centres whose tracks survive the pitch.
    Reaching those pads is the router's step (#11300), not the geometry's.
    """
    _, row, plan = case(name)
    doc = build(row, plan)
    met1 = next(n for n, p in doc["layers"].items() if tuple(p) == (68, 20))
    assert {a["layer"] for a in doc["access"]} == {met1}
    assert {o["layer"] for o in doc["obstacles"]} == {met1}
    for net in sorted({a["net"] for a in doc["access"]}):
        grid = grid_for(doc, net)
        by_id = {n["id"]: n for n in grid["nodes"]}
        for entry, reached in zip(doc["access"], grid["access"], strict=True):
            assert reached["net"] == entry["net"]
            for node in reached["nodes"]:
                x, y = by_id[node]["x_dbu"], by_id[node]["y_dbu"]
                assert entry["box_dbu"][0] <= x <= entry["box_dbu"][2]
                assert entry["box_dbu"][1] <= y <= entry["box_dbu"][3]
            if entry["net"] == net and "role" in entry:
                assert reached["nodes"], entry
    with pytest.raises(RowError) as exc:
        build_row_grid(
            pdk="sky130",
            variant="sky130A",
            dbu_um=0.001,
            bounds_dbu=[0, 0, 1000, 1000],
            access=[
                {"net": "A", "layer": "li1.drawing", "box_dbu": [10, 10, 400, 400]}
            ],
        )
    assert exc.value.code == "unsupported_layer"
