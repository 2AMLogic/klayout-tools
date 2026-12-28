"""`klt lef-abstract --antenna` (issue #11330): the per-PIN ``ANTENNA*``
statements and the hand-computed areas behind them.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.lef_antenna_fixtures import (
    DIFF,
    IN_GATE,
    IN_LI1,
    IN_PIN,
    LI1,
    LICON1,
    MCON,
    MET1,
    MET2,
    OUT_DIFF,
    OUT_LI1,
    OUT_PIN,
    POLY,
    _assert_block,
    _Block,
    _descriptor,
    _hierarchical_block,
    _pin,
    _resistor_block,
    _run,
    _two_pin_block,
)

# --------------------------------------------------------------------------- #
# the areas: hand-computed sky130 fixtures
# --------------------------------------------------------------------------- #


def test_gate_area_is_poly_over_diff_reached_through_a_via(tmp_path, monkeypatch):
    """``IN``: met1 -> mcon -> li1 -> licon1 -> poly. ``ANTENNAGATEAREA`` is
    the ``poly ∩ diff`` area (0.24), not the whole poly stripe (0.63)."""
    report, lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, OUT_PIN)
    )
    pin = _pin(report, "IN")
    _assert_block(pin, gate=IN_GATE, diff=0.0, metal={"li1": IN_LI1})
    assert pin["antenna"]["lef_statements"] == [
        "ANTENNAGATEAREA 0.240000",
        "ANTENNAPARTIALMETALAREA 0.391000 LAYER li1",
    ]
    pin_block = lef.split("  PIN IN\n", 1)[1].split("  END IN", 1)[0]
    assert pin_block.splitlines()[:5] == [
        "    DIRECTION INOUT ;",
        "    USE ANALOG ;",
        "    ANTENNAGATEAREA 0.240000 ;",
        "    ANTENNAPARTIALMETALAREA 0.391000 LAYER li1 ;",
        "    PORT",
    ]
    # Additive keys only (`antenna`, issue #10902's `obs_covering_layers`).
    assert set(pin) == {
        "name",
        "direction",
        "use",
        "layer",
        "gds_layer",
        "geometry_source",
        "rects_um",
        "polygons_um",
        "antenna",
        "obs_covering_layers",
    }


def test_diff_area_is_the_contacted_diffusion_excluding_the_channel(
    tmp_path, monkeypatch
):
    """``OUT``: the left source/drain only (0.40) -- not the whole island
    (0.64), and the gate stripe crossing it, which connects to nothing,
    contributes no gate area. The right source/drain (0.32) is another net."""
    report, lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, OUT_PIN)
    )
    pin = _pin(report, "OUT")
    _assert_block(pin, gate=0.0, diff=OUT_DIFF, metal={"li1": OUT_LI1})
    assert pin["antenna"]["lef_statements"] == [
        "ANTENNADIFFAREA 0.400000",
        "ANTENNAPARTIALMETALAREA 0.266900 LAYER li1",
    ]
    assert (
        "ANTENNAGATEAREA" not in lef.split("  PIN OUT\n", 1)[1].split("  END OUT", 1)[0]
    )
    # No pin picked up the transistor nobody reaches (gate 0.15 um^2).
    assert sum(p["antenna"]["gate_area_um2"] for p in report["pins"]) == pytest.approx(
        IN_GATE
    )


def test_self_check_passes_and_klayout_db_reads_the_lef(tmp_path, monkeypatch):
    report, _lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, OUT_PIN)
    )
    assert report["self_check"]["status"] == "pass"
    assert report["warnings"] == []
    read = kdb.Layout()
    read.read(report["output"])
    assert [cell.name for cell in read.each_cell()] == ["analog_block"]


def test_pin_with_no_device_reports_computed_zeroes(tmp_path, monkeypatch):
    """A computed zero is ``status: "computed"`` with ``0.0``, never the
    ``not_computed`` a missing trace reports; it writes no area statement."""
    block = _Block()
    block.add(MET1, (0.0, 0.5, 0.5, 1.5))  # a bare pad, nothing under it
    report, lef = _run(tmp_path, monkeypatch, block, _descriptor(IN_PIN))
    pin = _pin(report, "IN")
    # The pad is the PORT: the reader counts it, so there is no *additional*
    # metal to declare.
    _assert_block(pin, gate=0.0, diff=0.0, metal={})
    assert pin["antenna"]["lef_statements"] == []
    assert "ANTENNA" not in lef


def test_same_name_socket_entries_get_one_set_of_values(tmp_path, monkeypatch):
    """``IN`` declared on met1 and on li1: one LEF ``PIN`` with two PORTs,
    one set of values, the shared net counted once (0.24, not 0.48)."""
    on_li1 = {"name": "IN", "layer": list(LI1), "x": 1.0, "y": 0.98}
    report, lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, on_li1)
    )
    assert [p["name"] for p in report["pins"]] == ["IN", "IN"]
    for entry in report["pins"]:
        _assert_block(entry, gate=IN_GATE, diff=0.0, metal={})
    assert lef.count("  PIN IN\n") == 1
    assert lef.count("    PORT\n") == 2
    assert lef.count("ANTENNAGATEAREA 0.240000 ;") == 1


def test_net_is_traced_through_child_cells_and_several_metals(tmp_path, monkeypatch):
    clk = {"name": "CLK", "layer": list(MET2), "x": 1.0, "y": 3.0}
    report, _lef = _run(tmp_path, monkeypatch, _hierarchical_block(), _descriptor(clk))
    # li1: the top run 2.0..3.5 merged with the child's stub 3.0..3.5.
    _assert_block(
        _pin(report, "CLK"),
        gate=0.24,
        diff=0.0,
        metal={"li1": 0.255, "met1": 0.221},
    )


def test_poly_resistor_body_joins_no_net(tmp_path, monkeypatch):
    """The gate past the resistor body (0.24 um^2) is not on the port's
    net: the body the deck's ``res_generic_po`` marker selects is cut out
    of poly, as ``klt extract`` cuts it."""
    report, _lef = _run(tmp_path, monkeypatch, _resistor_block(), _descriptor(IN_PIN))
    _assert_block(_pin(report, "IN"), gate=0.0, diff=0.0, metal={"li1": 0.476})


def test_metal_resistor_body_joins_no_net(tmp_path, monkeypatch):
    """A met1 resistor (``res_generic_m1``) is cut the same way: the port
    keeps the 0.2 um of metal before the body (0.034, outside the pad) and
    never reaches the gate beyond it."""
    met1_res = (68, 13)
    block = _Block()
    for layer, rect in [
        (MET1, (0.0, 0.5, 0.5, 1.5)),  # the port
        (MET1, (0.5, 0.9, 2.0, 1.07)),  # the resistor's ends and body
        (met1_res, (0.7, 0.85, 1.3, 1.12)),  # marks the body: 0.7..1.3
        (MCON, (1.5, 0.9, 1.67, 1.07)),
        (LI1, (1.5, 0.9, 3.0, 1.07)),
        (LICON1, (2.76, 0.9, 2.93, 1.07)),
        (POLY, (2.7, 0.5, 3.0, 2.6)),
        (DIFF, (1.9, 1.4, 3.8, 2.2)),  # gate 0.24 um^2, if the body conducted
    ]:
        block.add(layer, rect)
    report, _lef = _run(tmp_path, monkeypatch, block, _descriptor(IN_PIN))
    _assert_block(_pin(report, "IN"), gate=0.0, diff=0.0, metal={"met1": 0.034})
