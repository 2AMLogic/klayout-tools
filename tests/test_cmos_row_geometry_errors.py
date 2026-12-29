"""Rejected CMOS row inputs and schedules."""

import json

import pytest

from cmos_row_geometry_support import (
    NAND,
    NAND_PLAN,
    build,
    sized,
    tied,
)
from cmos_row_plan_support import FIXTURES, cell, fixture
from cmos_row_schedule_support import layout
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_geometry import _frame, complete_row_geometry
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import schedule_row
from klayout_tools.cmos_row_stack_rules import stack_rules


def test_named_errors():
    gf = fixture("gf180mcu")
    other = schedule_row(gf, plan_row(gf))
    gf["pdk"] = "sg13g2"
    with pytest.raises(RowError) as exc:
        complete_row_geometry(gf, other)
    assert (exc.value.code, str(exc.value)) == (
        "unsupported_pdk",
        "No CMOS row contract for 'sg13g2'",
    )
    row = sized(tied(cell({"N1": ("a", "A", "VSS")}, {"P1": ("c", "B", "VDD")})))
    row["devices"][0]["l_dbu"] = 155
    plan = layout("N1[S-D]", "P1[S-D]")
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule_row(row, plan))
    assert exc.value.code == "offgrid_dimension" and "N1: l_dbu 155" in str(exc.value)
    row["devices"][0]["l_dbu"] = 150
    row["dbu_um"] = 0.0003
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule_row(row, plan))
    assert exc.value.code == "unsupported_scale" and "0.005 um" in str(exc.value)
    row["dbu_um"] = 0.001
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule_row(row, plan))
    assert exc.value.code == "gate_conflict"
    assert "gates N1 (A) and P1 (B)" in str(exc.value)
    schedule = schedule_row(row, plan)
    schedule["strips"]["n"]["segments"][0]["devices"][0]["w_dbu"] += 5
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule)
    assert exc.value.code == "invalid_geometry"
    assert "schedule the row again" in str(exc.value)
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, {"schema_version": "klt.cmos_row.geometry/2"})
    assert exc.value.code == "invalid_geometry"


def test_no_room_when_the_p_strip_leaves_no_endcap():
    """A verified schedule always leaves the endcap, so the band placement is
    called directly with a p strip 400 DBU too low."""
    row = sized(tied(NAND))
    schedule = schedule_row(row, NAND_PLAN)
    schedule["strips"]["p"]["y_dbu"] -= 400
    with pytest.raises(RowError) as exc:
        _frame(schedule["strips"], *stack_rules(row), schedule["bounds_dbu"])
    assert exc.value.code == "no_room" and "endcap" in str(exc.value)


def inverter(gate="A"):
    row = tied(cell({"N1": ("Z", "A", "VSS")}, {"P1": ("Z", gate, "VDD")}))
    for device in row["devices"]:
        device["model"] = f"sky130_fd_pr__{device['polarity']}fet_01v8"
    return row


@pytest.mark.parametrize("long_gate", [0, 1])
def test_long_channel_touches_other_gate_landing(long_gate):
    row = inverter("B")
    row["devices"][long_gate].update(l_dbu=2000, l_um=2.0)
    with pytest.raises(RowError) as exc:
        build(row, plan_row(row))
    assert exc.value.code == "gate_conflict"


@pytest.mark.parametrize("index,flavour", [(0, "lvt"), (1, "hvt")])
def test_model_needing_a_marker_is_rejected(index, flavour):
    row = inverter()
    row["devices"][index]["model"] += "_" + flavour
    with pytest.raises(RowError) as exc:
        build(row, plan_row(row))
    assert exc.value.code == "unsupported_model"


@pytest.mark.parametrize("pin", ["S", "D", "G"])
def test_schedule_from_another_netlist(pin):
    row = inverter()
    schedule = schedule_row(row, plan_row(row))
    row["devices"][0]["terminals"][pin] = "B"
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule)
    assert exc.value.code == "invalid_geometry"


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "pin", "net", "device", "count"]
)
def test_schedule_must_cover_each_device_and_diffusion_terminal_once(change):
    row = inverter()
    schedule = schedule_row(row, plan_row(row))
    strip = schedule["strips"]["n"]
    segment = strip["segments"][0]
    left, right = segment["regions"]
    if change == "missing":
        left["terminals"].clear()
    elif change == "duplicate":
        strip["segments"].append(segment)
    elif change == "pin":
        right["terminals"] = left["terminals"]
        right["net"] = left["net"]
    elif change == "net":
        left["net"] = "unknown"
    elif change == "device":
        strip["segments"].clear()
    else:
        segment["regions"].pop()
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule)
    assert exc.value.code == "invalid_geometry"


@pytest.mark.parametrize("change", ["channel", "region", "bounds", "malformed"])
def test_schedule_rectangles_must_match_the_input(change):
    """The drawing reads the rectangles, not only the W and L beside them."""
    row = inverter()
    schedule = schedule_row(row, plan_row(row))
    segment = schedule["strips"]["n"]["segments"][0]
    if change == "channel":
        channel = segment["devices"][0]["channel_dbu"]
        channel[3] = channel[1] + 500
    elif change == "region":
        segment["regions"][0]["box_dbu"][2] += 5
    elif change == "bounds":
        schedule["bounds_dbu"][2] += 5
    else:
        segment["regions"][0]["terminals"] = [None]
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule)
    assert exc.value.code == "invalid_geometry"


def test_schedule_saved_before_the_field_poly_rule_is_rejected():
    """The saved v1 ``pair`` schedule keeps XN2 45 DBU from its taller
    neighbour, inside poly.4's 75 DBU."""
    saved = json.loads((FIXTURES / "sky130-pair.geometry.pre-poly4.json").read_text())
    with pytest.raises(RowError) as exc:
        complete_row_geometry(fixture("sky130"), saved)
    assert exc.value.code == "invalid_geometry"
    assert "schedule the row again" in str(exc.value)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "length,width,code",
    [
        (100, 1000, "invalid_geometry"),
        (150, 415, "narrow_width"),
        (150, 8000, "no_room"),
    ],
)
def test_physical_limits(index, length, width, code):
    row = inverter()
    row["devices"][index].update(
        l_dbu=length, w_dbu=width, l_um=length / 1000, w_um=width / 1000
    )
    with pytest.raises(RowError) as exc:
        build(row, plan_row(row))
    assert exc.value.code == code
