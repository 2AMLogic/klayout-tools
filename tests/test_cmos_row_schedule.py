"""Check the strip scheduler against hand-computed geometry and named errors."""

import copy
import json

import pytest

from cmos_row_plan_support import FIXTURES, cell, fixture
from cmos_row_schedule_support import access, devices, layout, regions, sizes
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import RowScheduleError, schedule_row
from klayout_tools.cmos_row_strip_rules import strip_rules

#: Trails whose every facing pair presents net ``a`` or ``x``.
N = {"N1": ("a", "A", "b"), "N2": ("x", "B", "a"), "N3": ("y", "C", "x")}
P = {"P1": ("a", "A", "d"), "P2": ("x", "B", "a")}
ALIGNED = [("N1", "P1", "A"), ("N2", "P2", "B")]
SKY130_ACCESS = [
    ["Z", "li1.drawing", [0, 0, 420, 650], "XN1", "D"],
    ["MID", "li1.drawing", [670, 0, 1090, 650], "XN1", "S"],
    ["MID", "li1.drawing", [670, 0, 1090, 650], "XN2", "D"],
    ["Vn", "li1.drawing", [1400, 0, 1820, 500], "XN2", "S"],
    ["Vp", "li1.drawing", [0, 1370, 420, 2570], "XP", "S"],
    ["Z", "li1.drawing", [670, 1370, 1090, 2570], "XP", "D"],
]
SKY130_FIXTURE = FIXTURES / "sky130-pair.geometry.json"


def tuples(geometry):
    """Access entries as (net, layer, box, device, terminal) tuples."""
    return [
        (a["net"], a["layer"], a["box_dbu"], a["device_id"], a["terminal"])
        for a in geometry["access"]
    ]


def doubled(value):
    if isinstance(value, int):
        return 2 * value
    if isinstance(value, list):
        return [doubled(v) for v in value]
    if isinstance(value, dict):
        return {k: doubled(v) for k, v in value.items()}
    return value


def test_sky130_fixture_is_hand_computed():
    row = fixture("sky130")
    geometry = schedule_row(row, plan_row(row))
    expected = json.loads(SKY130_FIXTURE.read_text())
    assert [list(t) for t in tuples(geometry)] == SKY130_ACCESS
    assert geometry == expected
    assert json.loads(json.dumps(geometry)) == geometry


def test_gf180mcu_fixture_values():
    """MN1 (W 800) sits beside the shared 1250-DBU region, so its gate keeps
    PL.5b's 100 DBU from it; the other gates keep the 80-DBU contact floor."""
    row = fixture("gf180mcu")
    geometry = schedule_row(row, plan_row(row))
    n, p = devices(geometry, "n"), devices(geometry, "p")
    assert geometry["bounds_dbu"] == [0, 0, 2225, 4270]
    assert [n[k]["column_dbu"] for k in ("MN1", "MN2")] == [675, 1570]
    assert p["MP"]["column_dbu"] == 675
    assert n["MN1"]["channel_dbu"] == [535, 0, 815, 800]
    assert n["MN2"]["channel_dbu"] == [1415, 0, 1725, 1250]
    assert p["MP"]["channel_dbu"] == [500, 2270, 850, 4270]
    assert [r["box_dbu"] for r in regions(geometry, "n")] == [
        [15, 0, 435, 800],
        [915, 0, 1335, 1250],
        [1805, 0, 2225, 1250],
    ]
    assert [r["boundary_dbu"] for r in regions(geometry, "n")] == [None, 1125, None]
    assert [r["box_dbu"] for r in regions(geometry, "p")] == [
        [0, 2270, 420, 4270],
        [930, 2270, 1350, 4270],
    ]
    assert geometry["strips"]["n"]["x_dbu"] == [15, 2225]
    assert geometry["strips"]["p"]["x_dbu"] == [0, 1350]
    assert {a[1] for a in tuples(geometry)} == {"Metal1"}
    assert access(geometry, "MP", "S")["net"] == "Vp"


@pytest.mark.parametrize("pdk", ["sky130", "gf180mcu"])
def test_determinism_and_input_untouched(pdk):
    row = fixture(pdk)
    before = copy.deepcopy(row)
    plan = plan_row(row)
    first = schedule_row(row, plan)
    assert row == before
    assert schedule_row(copy.deepcopy(row), copy.deepcopy(plan)) == first
    assert json.loads(json.dumps(first)) == first


def test_access_covers_every_terminal_once():
    row = fixture("sky130")
    geometry = schedule_row(row, plan_row(row))
    expected = sorted(
        (d["id"], t, d["terminals"][t]) for d in row["devices"] for t in "DS"
    )
    assert sorted((a[3], a[4], a[0]) for a in tuples(geometry)) == expected
    shared = access(geometry, "XN1", "S")
    assert (shared["net"], shared["box_dbu"]) == ("MID", [670, 0, 1090, 650])
    assert access(geometry, "XN2", "D") == shared | {
        "device_id": "XN2",
        "terminal": "D",
    }


def trail_row(n, p):
    """A cell holding exactly the devices a pair of trails names."""
    pool = N | P | {"N3": ("y", "C", "x")}
    named = [t.split("[")[0] for t in (n + " " + p).split() if t != "|"]
    return cell(
        {k: pool[k] for k in named if k[0] == "N"},
        {k: pool[k] for k in named if k[0] == "P"},
    )


@pytest.mark.parametrize(
    "n,p,pairs",
    [
        ("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", ALIGNED),
        ("N1[S-D] | N2[S-D]", "P1[S-D] P2[S-D]", ALIGNED),
        ("N1[S-D] N2[S-D]", "P1[S-D] | P2[S-D]", ALIGNED),
        ("N1[S-D] | N2[S-D] | N3[S-D]", "", []),
    ],
)
def test_shared_boundaries_and_isolation(n, p, pairs):
    """A shared pad meets at one exact DBU on both devices; a break keeps 270."""
    row = trail_row(n, p)
    geometry = schedule_row(row, layout(n, p, pairs))
    nets = {d["id"]: d["terminals"] for d in row["devices"]}
    for pol in "np":
        placed = devices(geometry, pol)
        segments = geometry["strips"][pol]["segments"]
        for before, after in zip(segments, segments[1:], strict=False):
            assert after["x_dbu"][0] - before["x_dbu"][1] >= 270
        for segment in segments:
            for region in segment["regions"]:
                ((a, ta), *rest) = [
                    (t["device_id"], t["terminal"]) for t in region["terminals"]
                ]
                assert region["net"] == nets[a][ta]
                if rest:
                    b, tb = rest[0]
                    assert nets[b][tb] == region["net"]
                    assert placed[a]["x_dbu"][1] == region["boundary_dbu"]
                    assert placed[b]["x_dbu"][0] == region["boundary_dbu"]
                else:
                    assert region["boundary_dbu"] is None


def test_break_costs_a_contact_region_and_the_isolation_gap():
    row = trail_row("N1[S-D] N2[S-D]", "P1[S-D]")
    shared = schedule_row(
        row, layout("N1[S-D] N2[S-D]", "P1[S-D]", [("N1", "P1", "A")])
    )
    broken = schedule_row(
        row, layout("N1[S-D] | N2[S-D]", "P1[S-D]", [("N1", "P1", "A")])
    )
    assert shared["bounds_dbu"][2] == 1760
    assert broken["bounds_dbu"][2] == 1760 + 420 + 270
    assert [s["x_dbu"] for s in broken["strips"]["n"]["segments"]] == [
        [0, 1090],
        [1360, 2450],
    ]
    assert [r["box_dbu"] for r in regions(broken, "n")] == [
        [0, 0, 420, 1000],
        [670, 0, 1090, 1000],
        [1360, 0, 1780, 1000],
        [2030, 0, 2450, 1000],
    ]


@pytest.mark.parametrize("pdk,offset", [("sky130", 50), ("gf180mcu", 80)])
def test_contact_access_clearances(pdk, offset):
    """Every pad clears its gates by the family offset and holds a contact region."""
    row = sizes(trail_row("N1 N2", "P1 P2"), pdk=pdk)
    geometry = schedule_row(
        row, layout("N1[S-D] | N2[S-D]", "P1[S-D] P2[S-D]", ALIGNED)
    )
    for pol in "np":
        for segment in geometry["strips"][pol]["segments"]:
            pads = segment["regions"]
            assert len(pads) == len(segment["devices"]) + 1
            for k, device in enumerate(segment["devices"]):
                x0, y0, x1, y1 = device["channel_dbu"]
                assert x1 - x0 == device["l_dbu"] == 150
                assert y1 - y0 == device["w_dbu"] == 1000
                assert pads[k]["box_dbu"][2] + offset <= x0
                assert x1 + offset <= pads[k + 1]["box_dbu"][0]
                for pad in pads[k : k + 2]:
                    x0, y0, x1, y1 = pad["box_dbu"]
                    assert x1 - x0 >= 420 and y1 - y0 >= 420


@pytest.mark.parametrize(
    "pdk,dbu,length,offset",
    [
        ("sky130", 0.001, 150, 50),
        ("sky130", 0.001, 160, 45),
        ("sky130", 0.001, 280, 0),
        ("sky130", 0.001, 100, 75),
        ("sky130", 0.0005, 300, 100),
        ("sky130", 0.0003, 500, 167),
        ("gf180mcu", 0.001, 150, 80),
        ("gf180mcu", 0.001, 300, 80),
        ("gf180mcu", 0.001, 100, 80),
    ],
)
def test_gate_clearance_rule(pdk, dbu, length, offset):
    """S/D pads stay 0.25um apart across a gate; gf180mcu adds its CO.7 floor."""
    row = cell({"N1": N["N1"]}, {"P1": P["P1"]})
    row.update(pdk=pdk, dbu_um=dbu)
    assert strip_rules(row)[1].offset(length) == offset


def test_paired_gates_of_different_parity_share_a_column():
    """150 and 151 DBU have no common integer centre; both sit on 545."""
    row = sizes(cell({"N1": N["N1"]}, {"P1": P["P1"]}), N1=(1000, 150), P1=(1000, 151))
    geometry = schedule_row(row, layout("N1[S-D]", "P1[S-D]", [("N1", "P1", "A")]))
    n, p = devices(geometry, "n")["N1"], devices(geometry, "p")["P1"]
    assert n["column_dbu"] == p["column_dbu"] == 545
    assert n["channel_dbu"] == [470, 0, 620, 1000]
    assert p["channel_dbu"] == [470, 1720, 621, 2720]
    assert n["x_dbu"] == [0, 1090] and p["x_dbu"] == [0, 1091]
    assert geometry["bounds_dbu"] == [0, 0, 1091, 2720]


def test_mixed_widths_step_the_diffusion():
    """A narrow device keeps its channel and borrows the taller neighbour's pad."""
    row = sizes(
        trail_row("N1 N2", "P1 P2"), N2=(300, 150), P1=(200, 150), P2=(150, 150)
    )
    geometry = schedule_row(row, layout("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", ALIGNED))
    assert [r["box_dbu"][3] - r["box_dbu"][1] for r in regions(geometry, "n")] == [
        1000,
        1000,
        420,
    ]
    assert {r["box_dbu"][3] - r["box_dbu"][1] for r in regions(geometry, "p")} == {420}
    assert [
        d["channel_dbu"][3] - d["channel_dbu"][1]
        for d in devices(geometry, "n").values()
    ] == [1000, 300]
    assert [
        d["channel_dbu"][3] - d["channel_dbu"][1]
        for d in devices(geometry, "p").values()
    ] == [200, 150]
    assert geometry["strips"]["n"]["height_dbu"] == 1000
    assert geometry["strips"]["p"]["height_dbu"] == 420
    assert geometry["bounds_dbu"][3] == 2140


def test_pairs_are_by_occurrence_not_gate_net():
    row = cell(
        {"N1": ("a", "A", "b"), "N2": ("x", "A", "a")},
        {"P1": ("a", "A", "d"), "P2": ("x", "A", "a")},
    )
    trails = ("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]")
    geometry = schedule_row(
        row, layout(*trails, [("N1", "P1", "A"), ("N2", "P2", "A")])
    )
    n, p = devices(geometry, "n"), devices(geometry, "p")
    assert n["N1"]["column_dbu"] == p["P1"]["column_dbu"]
    assert n["N2"]["column_dbu"] == p["P2"]["column_dbu"]
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(row, layout(*trails, [("N1", "P2", "A"), ("N2", "P1", "A")]))
    assert exc.value.code == "alignment_conflict"


@pytest.mark.parametrize(
    "p_spec,pairs,named",
    [
        (
            {"P1": ("a", "B", "d"), "P2": ("x", "C", "a"), "P3": ("d", "A", "x")},
            [("N1", "P3", "A"), ("N2", "P1", "B")],
            ("N1", "P3", "N2", "P1"),
        ),
        (
            {"P1": ("a", "B", "d"), "P2": ("x", "C", "a"), "P3": ("d", "A", "x")},
            [("N1", "P3", "A"), ("N2", "P1", "B"), ("N3", "P2", "C")],
            ("N1", "P3", "N2", "P1"),
        ),
        (
            {"P1": ("a", "A", "d"), "P2": ("x", "C", "a"), "P3": ("d", "B", "x")},
            [("N2", "P3", "B"), ("N3", "P2", "C")],
            ("N2", "P3", "N3", "P2"),
        ),
    ],
)
def test_infeasible_alignment_names_the_crossing_pairs(p_spec, pairs, named):
    """Crossing pairs admit no schedule; nothing is drawn."""
    row = cell(N, p_spec)
    plan = layout("N1[S-D] N2[S-D] N3[S-D]", "P1[S-D] P2[S-D] P3[S-D]", pairs)
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(row, plan)
    assert exc.value.code == "alignment_conflict"
    assert isinstance(exc.value, RowError)
    a, b, c, d = named
    assert str(exc.value) == (
        f"gate pairs {a}/{b} and {c}/{d} cross: "
        f"{a} precedes {c} in the n strip but {b} follows {d} in the p strip"
    )


@pytest.mark.parametrize(
    "pdk,model,w,message",
    [
        ("sky130", "nfet", 149, "MN1: W 149 DBU is 1 DBU below diff.width.1 (sky130)"),
        ("sky130", "nfet", 150, None),
        (
            "gf180mcu",
            "nfet",
            219,
            "MN1: W 219 DBU is 1 DBU below comp.width.1 (gf180mcu)",
        ),
        ("gf180mcu", "nfet", 220, None),
        (
            "gf180mcu",
            "nfet_06v0",
            299,
            "MN1: W 299 DBU is 1 DBU below comp.width.mv.1 (gf180mcu)",
        ),
        ("gf180mcu", "nfet_06v0", 300, None),
    ],
)
def test_width_floors(pdk, model, w, message):
    """Below the deck's diffusion width nothing can be drawn; below the contact
    region the channel keeps W and the S/D regions grow heads."""
    row = cell({"MN1": N["N1"]}, {"MP1": P["P1"]})
    row["pdk"] = pdk
    for device in row["devices"]:
        device["model"], device["w_dbu"] = model, w
    plan = layout("MN1[S-D]", "MP1[S-D]", [("MN1", "MP1", "A")])
    if message is not None:
        with pytest.raises(RowScheduleError) as exc:
            schedule_row(row, plan)
        assert (exc.value.code, str(exc.value)) == ("narrow_width", message)
        return
    geometry = schedule_row(row, plan)
    assert devices(geometry, "n")["MN1"]["channel_dbu"][3] == w
    assert {r["box_dbu"][3] for r in regions(geometry, "n")} == {420}
    assert geometry["strips"]["n"]["height_dbu"] == 420


def test_gf180mcu_dualgate_devices_use_the_mv_column():
    row = sizes(trail_row("N1 N2", "P1"), pdk="gf180mcu")
    plan = layout("N1[S-D] | N2[S-D]", "P1[S-D]", [("N1", "P1", "A")])

    def gap(models):
        for device in row["devices"]:
            device["model"] = models.get(device["id"], "nfet")
        first, second = [
            s["x_dbu"] for s in schedule_row(row, plan)["strips"]["n"]["segments"]
        ]
        return second[0] - first[1]

    assert gap({}) == 280
    assert gap({"N2": "nfet_06v0"}) == 280
    assert gap({"N1": "nfet_06v0"}) == 280
    assert gap({"N1": "nfet_06v0", "N2": "nfet_06v0"}) == 360
    assert gap({"N1": "nfet_05v0", "N2": "nfet_10v0_asym"}) == 360


def test_empty_polarity():
    geometry = schedule_row(cell({"N1": N["N1"]}, {}), layout("N1[S-D]", ""))
    assert geometry["strips"]["p"] == {
        "x_dbu": [0, 0],
        "y_dbu": 1720,
        "height_dbu": 0,
        "segments": [],
    }
    assert geometry["bounds_dbu"] == [0, 0, 1090, 1720]
    assert len(tuples(geometry)) == 2
    empty = schedule_row(cell({}, {}), layout())
    assert empty["bounds_dbu"] == [0, 0, 0, 720]
    assert empty["access"] == []


def test_database_unit_scales_every_value():
    coarse = sizes(trail_row("N1 N2", "P1 P2"))
    fine = sizes(trail_row("N1 N2", "P1 P2"), w=2000, length=300)
    fine["dbu_um"] = 0.0005
    plan = layout("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", ALIGNED)
    assert schedule_row(fine, plan) == doubled(schedule_row(coarse, plan))


def test_non_dividing_database_unit_rounds_minimums_up():
    row = sizes(cell({"N1": N["N1"]}, {"P1": P["P1"]}), w=3333, length=500)
    row["dbu_um"] = 0.0003
    rules = strip_rules(row)[1]
    assert (rules.contact_region, rules.gap, rules.offset(500)) == (1402, 2402, 167)
    assert rules.isolation(False, False) == 900
    geometry = schedule_row(row, layout("N1[S-D]", "P1[S-D]", [("N1", "P1", "A")]))
    assert geometry["bounds_dbu"] == [0, 0, 3638, 9068]
    assert [r["box_dbu"] for r in regions(geometry, "n")] == [
        [0, 0, 1402, 3333],
        [2236, 0, 3638, 3333],
    ]


BASE = trail_row("N1 N2", "P1 P2")
BASE_PLAN = layout("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", ALIGNED)
