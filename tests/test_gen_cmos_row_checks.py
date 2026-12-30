"""Independent checks of ``klt gen cmos_row`` results.

Break counts and widths are compared with the planner and scheduler oracles,
exact port requests are read back from the stream, and the emitted metal is
checked for the wide-metal space with rule literals transcribed from the PDK
rule sources (``_cmos_row_grid_support``).
"""

import json

import klayout.db as kdb
import pytest

import test_cmos_row_plan_oracle as planner_oracle
import test_cmos_row_schedule_oracle as schedule_oracle
from _cmos_row_grid_support import FAMILIES, dbu
from cmos_row_cli_support import (
    ACTIVE_LAYERS,
    VARIANTS,
    corpus_row,
    merged,
    read_top,
    run_row,
    write_params,
)
from cmos_row_schedule_support import sizes
from klayout_tools.cmos_row_geometry import complete_row_geometry
from klayout_tools.cmos_row_grid import build_row_grid
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import schedule_row
from klayout_tools.drc import run_drc
from test_cmos_row_ports import boundary_labels
from test_cmos_row_router import METALS, STACKS

#: ``(cell, diffusion breaks in each strip)``.
ORACLE_CASES = [("nand2", 0), ("aoi21", 0), ("mux2", 1)]
#: The scheduler's column rules at 1 nm, in DBU: the contact region (0.22 um
#: cut plus 0.10 um enclosure twice), the diffusion space (``diff.space.1``,
#: ``comp.space.1``), the S/D pad gap kept across a gate (0.25 um) and the
#: contact-to-gate floor.
COLUMN_RULES = {
    "sky130": {"region": 420, "space": 270, "pad_gap": 250, "floor": 0},
    "gf180mcu": {"region": 420, "space": 280, "pad_gap": 250, "floor": 80},
}
# N-well enclosure of the p diffusion in DBU (sky130 difftap.8 and gf180mcu
# DF.4c_LV). It governs the side clearance on both ends of the completed row.
SIDE_ENCLOSURE_DBU = {"sky130": 180, "gf180mcu": 430}


def specs(row):
    """The planner oracle's ``{id: (D, G, S)}`` of each polarity."""
    return {
        pol: {
            d["id"]: tuple(d["terminals"][pin] for pin in "DGS")
            for d in row["devices"]
            if d["polarity"] == pol
        }
        for pol in "np"
    }


def narrowest(row, plan):
    """Minimum strip width of ``plan``: the longest chain of column spacings.

    The schedule oracle's column model gives the constraints; the least width of
    such a system is its longest path from the left edge to the right edge.
    """
    columns, edges, where, lead, reach = schedule_oracle.model(row, plan)
    region = schedule_oracle.CR
    place = [0] * len(columns)
    for pol in "np":
        first = where[pol, 0]
        place[first] = max(place[first], lead(plan["rows"][pol][0]["id"]) + region)
    for _ in columns:
        for a, b, spacing in edges:
            place[b] = max(place[b], place[a] + spacing)
    return max(
        place[where[pol, len(rows) - 1]] + reach(rows[-1]["id"]) + region
        for pol, rows in plan["rows"].items()
    )


def column_rules(monkeypatch, pdk, row):
    rules = COLUMN_RULES[pdk]
    offsets = {
        d["l_dbu"]: max((rules["pad_gap"] - d["l_dbu"]) // 2, rules["floor"])
        for d in row["devices"]
    }
    monkeypatch.setattr(schedule_oracle, "CR", rules["region"])
    monkeypatch.setattr(schedule_oracle, "ISO", rules["space"])
    monkeypatch.setattr(schedule_oracle, "OFFSET", offsets)


@pytest.mark.parametrize("cell,breaks", ORACLE_CASES)
@pytest.mark.parametrize("pdk", VARIANTS)
def test_report_breaks_and_width_match_the_oracles(
    pdk, cell, breaks, tmp_path, capsys, monkeypatch
):
    gds = tmp_path / "row.gds"
    params = write_params(tmp_path, pdk, cell)
    code, out = run_row(capsys, "--params", params, "--pdk", VARIANTS[pdk], "-o", gds)
    assert code == 0, out.err
    report = json.loads(out.out)

    row = corpus_row(pdk, cell)
    strips = specs(row)
    kind, _, plan = planner_oracle.oracle(strips["n"], strips["p"], {})
    assert kind == "plan"
    assert report["orientations"] == plan["rows"]
    assert report["gate_pairs"] == plan["gate_pairs"]
    assert report["break_counts"] == {"n": breaks, "p": breaks}
    assert [planner_oracle.formula(strips[pol]) for pol in "np"] == [breaks] * 2

    column_rules(monkeypatch, pdk, row)
    strip_width = narrowest(row, plan)
    expected_width = strip_width + 2 * SIDE_ENCLOSURE_DBU[pdk]
    loaded, top = read_top(gds)
    diffusion, poly, _ = (merged(loaded, top, pair) for pair in ACTIVE_LAYERS[pdk])
    assert diffusion.interacting(poly).bbox().width() == strip_width
    assert report["width_dbu"] == expected_width == top.bbox().width()


@pytest.mark.parametrize("cell,breaks", ORACLE_CASES)
def test_the_scheduled_width_is_the_exhaustive_minimum(cell, breaks):
    """At the oracle's own 0.05 um grid every legal schedule is enumerated."""
    row = corpus_row("sky130", cell)
    row["dbu_um"] = 0.05
    sizes(row, w=20, length=3)
    plan = plan_row(row)
    assert len(plan["breaks_before"]["n"]) == breaks
    width = schedule_row(row, plan)["bounds_dbu"][2]
    columns, edges, where, lead, reach = schedule_oracle.model(row, plan)
    widths = []
    for x in schedule_oracle.schedules(columns, edges, window=width):
        strips = schedule_oracle.extents(x, plan, where, lead, reach).values()
        widths.append(max(hi for _, hi in strips) - min(lo for lo, _ in strips))
    assert min(widths) == width == narrowest(row, plan)


def wide_metal_violations(metal, threshold, space):
    """Edge pairs closer than ``space`` to a polygon wider than ``threshold``.

    Metal is wide where a square of more than ``threshold`` fits inside it; a
    shape exactly that wide is ordinary metal.
    """
    core = metal.sized(-(threshold // 2)).sized(threshold // 2)
    wide = metal.interacting(core)
    return (
        wide.separation_check(metal - wide, space).count()
        + wide.space_check(space).count()
    )


REQUESTS = {
    "Y": {"edge": "top", "x_dbu": 1005},
    "A": {"edge": "left"},
    "B": {"edge": "right"},
}


@pytest.mark.parametrize("pdk", VARIANTS)
def test_an_exact_off_track_port_reaches_the_stream(pdk, tmp_path, capsys):
    gds = tmp_path / "row.gds"
    params = write_params(tmp_path, pdk, "nand2", port_constraints=REQUESTS)
    code, out = run_row(capsys, "--params", params, "--pdk", VARIANTS[pdk], "-o", gds)
    assert code == 0, out.err
    ports = {p["name"]: p for p in json.loads(out.out)["ports"]}

    row = corpus_row(pdk, "nand2")
    geometry = complete_row_geometry(row, schedule_row(row, plan_row(row)))
    left, bottom, right, top_edge = bounds = geometry["bounds_dbu"]
    grid = build_row_grid(
        pdk=pdk,
        variant=VARIANTS[pdk],
        dbu_um=0.001,
        bounds_dbu=bounds,
        access=geometry["access"],
        obstacles=geometry["obstacles"],
        net="Y",
    )
    assert REQUESTS["Y"]["x_dbu"] not in grid["xs"]
    y = ports["Y"]
    assert (y["edge"], y["x_dbu"], y["y_dbu"]) == ("top", 1005, top_edge)
    assert (ports["A"]["x_dbu"], ports["B"]["x_dbu"]) == (left, right)

    loaded, top = read_top(gds)
    assert boundary_labels(loaded, pdk, bounds) == {
        (p["name"], p["layer"], p["x_dbu"], p["y_dbu"]): 1 for p in ports.values()
    }
    for port in ports.values():
        metal = merged(loaded, top, STACKS[pdk][port["layer"]])
        point = kdb.Point(port["x_dbu"], port["y_dbu"])
        assert any(shape.inside(point) for shape in metal.each()), port
    drc = run_drc(str(gds), pdk)
    assert (drc["status"], drc["violations"]) == ("clean", [])
    check_wide_metal(pdk, loaded, top)


def check_wide_metal(pdk, loaded, top):
    """The emitted metal keeps the wide space, also beside a wide plate.

    No row shape reaches the width threshold, so each routing metal is checked
    again next to a plate that does, placed at both spaces from its left edge.
    """
    family = FAMILIES[pdk]
    threshold = dbu(family["threshold"])
    for index, layer in enumerate(METALS[pdk]):
        plain, wide = dbu(family["space"][index]), dbu(family["wide"][index])
        metal = merged(loaded, top, STACKS[pdk][layer])
        assert not metal.is_empty()
        assert wide_metal_violations(metal, threshold, wide) == 0
        left, bottom = metal.bbox().left, metal.bbox().bottom
        for side, gap, violates in (
            (threshold + 10, plain, True),
            (threshold + 10, wide, False),
            (threshold, plain, False),  # exactly at the threshold: not wide
        ):
            plate = kdb.Box(left - gap - side, bottom, left - gap, bottom + side)
            found = wide_metal_violations(
                (metal + kdb.Region(plate)).merged(), threshold, wide
            )
            assert bool(found) is violates, (layer, side, gap, found)
