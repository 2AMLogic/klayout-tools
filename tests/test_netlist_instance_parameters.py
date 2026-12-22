"""Which instance parameters a ``subckt-call`` conversion read (issue #10538).

``netlist_normalize`` carries a device card's geometry (and a multiplier it
can expand) onto the plain-element card and drops every other instance
parameter. :mod:`klayout_tools._instance_parameters` records, per
converted card, which parameter values the conversion consulted, so the
caller can tell what a compare of the converted netlist does not cover.

These tests drive the converter itself; ``tests/test_lvs_reference_parameters.py``
covers the ``klt lvs`` report.
"""

from __future__ import annotations

import pytest

from klayout_tools._instance_parameters import CardRef, recording
from klayout_tools.netlist_normalize import NormalizeError, convert_reference_netlist
from klayout_tools.netlist_normalize_includes import convert_subckt_call_closure

CAP = "cap_mim_2f0_m4m5_noshield"

_SKY130_MOS = (
    ".subckt inv a y vdd vss\n"
    "XM1 y a vss vss sky130_fd_pr__nfet_01v8 L=0.15 W=1 nf=1 ad=0.29 as=0.29 "
    "pd=2.58 ps=2.58 nrd=0.29 nrs=0.29 sa=0 sb=0 sd=0 mult=1 m=1\n"
    ".ends\n"
)


def _classes(recorded) -> dict[str, object]:
    return {row.device_class: row for row in recorded.classes()}


def _convert(text: str, deck: str = "gf180mcu", **kwargs):
    with recording() as recorded:
        result = convert_reference_netlist(text, deck=deck, **kwargs)
    return result, _classes(recorded)


def test_conversion_without_a_recording_is_unchanged():
    text = f"X1 a b {CAP} c_length=10u c_width=20u par=2\n"
    plain = convert_reference_netlist(text, deck="gf180mcu")
    recorded, _ = _convert(text)
    assert plain == recorded
    assert plain.text == f"C1 a b 0 {CAP} A=200P P=60U\n"


def test_capacitor_dimensions_are_read_and_nothing_is_dropped():
    _, classes = _convert(f"X1 a b {CAP} c_length=10u c_width=20u\n")
    row = classes[CAP]
    assert row.kind == "capacitor"
    assert row.cards == 1
    assert row.read == ("c_length", "c_width")
    assert row.ignored == ()
    assert row.dropped == {}


@pytest.mark.parametrize("name", ["par", "no_such_parameter"])
def test_an_unmapped_capacitor_parameter_is_dropped_and_names_its_card(name):
    text = f".subckt C a b\nX1 a b {CAP} c_length=10u c_width=20u {name}=2\n.ends\n"
    _, classes = _convert(text)
    row = classes[CAP]
    assert row.read == ("c_length", "c_width")
    assert row.dropped == {name: [CardRef("X1", "c")]}


def test_resistor_s_is_dropped_and_its_dimensions_are_read():
    _, classes = _convert("X1 a b sub ppolyf_u_1k r_length=10u r_width=1u s=2\n")
    row = classes["ppolyf_u_1k"]
    assert row.kind == "resistor"
    assert row.read == ("r_length", "r_width")
    # A card outside every .subckt has no circuit.
    assert row.dropped == {"s": [CardRef("X1", None)]}


def test_a_multiplier_the_conversion_expands_or_checks_is_read():
    _, classes = _convert(f"X1 a b {CAP} c_length=10u c_width=20u m=2\n")
    assert classes[CAP].read == ("c_length", "c_width", "m")
    assert classes[CAP].cards == 1
    # A resistor's m must be 1: the value is checked, so it is read.
    _, classes = _convert("X1 a b sub ppolyf_u_1k r_length=10u r_width=1u m=1\n")
    assert classes["ppolyf_u_1k"].read == ("m", "r_length", "r_width")
    assert classes["ppolyf_u_1k"].dropped == {}


def test_mos_parasitic_estimates_and_mult_are_ignored_not_dropped():
    """A schematic exporter writes these on every MOS card and the conversion
    documents them as not carried, so they are listed apart from a dropped
    parameter. ``mult`` is consulted (``netlist_normalize._check_mos_mult``
    checks it is numeric) and still ignored: no value of it changes the card."""
    result, classes = _convert(_SKY130_MOS, deck="sky130")
    assert "M1 y a vss vss nfet L=0.15U W=1U" in result.text
    row = classes["nfet"]
    assert row.kind == "mos"
    assert row.read == ("l", "m", "nf", "w")
    assert row.ignored == (
        "ad",
        "as",
        "mult",
        "nrd",
        "nrs",
        "pd",
        "ps",
        "sa",
        "sb",
        "sd",
    )
    assert row.dropped == {}


def test_a_mos_parameter_off_the_ignored_list_is_dropped():
    text = _SKY130_MOS.replace(" m=1", " m=1 dtemp=5")
    _, classes = _convert(text, deck="sky130")
    assert classes["nfet"].dropped == {"dtemp": [CardRef("XM1", "inv")]}
    assert "dtemp" not in classes["nfet"].ignored


def test_the_ignored_list_is_per_device_kind():
    """``ad`` on a resistor card is not a MOS parasitic estimate."""
    _, classes = _convert("X1 a b sub ppolyf_u_1k r_length=10u r_width=1u ad=1p\n")
    assert classes["ppolyf_u_1k"].ignored == ()
    assert classes["ppolyf_u_1k"].dropped == {"ad": [CardRef("X1", None)]}


def test_a_flavoured_mos_card_is_recorded_under_its_flavoured_class():
    text = "XM1 d g s b sky130_fd_pr__nfet_01v8_lvt L=0.15 W=1 dtemp=5\n"
    _, classes = _convert(text, deck="sky130", mos_flavour_classes=True)
    (name,) = classes
    assert name.startswith("nfet") and name != "nfet"
    assert classes[name].dropped == {"dtemp": [CardRef("XM1", None)]}
    _, classes = _convert(text, deck="sky130")
    assert list(classes) == ["nfet"]


def test_a_bipolar_mult_is_carried_so_it_is_read():
    text = "XQ1 c b e sky130_fd_pr__pnp_05v5_W3p40L3p40 mult=2 area=1\n"
    result, classes = _convert(text, deck="sky130")
    assert "NE=2" in result.text
    (row,) = classes.values()
    assert row.kind == "bipolar"
    assert row.read == ("mult",)
    assert row.dropped == {"area": [CardRef("XQ1", None)]}


def test_a_value_less_plain_card_keeps_its_own_instance_name():
    """A foundry-style plain ``C``/``R`` card takes the same conversion; the
    card is named as the file spells it, not by the route it took."""
    text = (
        ".subckt top a b sub\n"
        f"C7 a b {CAP} c_length=10u c_width=20u par=2\n"
        "R3 a b sub ppolyf_u_1k W=1u L=10u s=2\n"
        ".ends\n"
    )
    result, classes = _convert(text)
    assert f"C7 a b 0 {CAP} A=200P P=60U" in result.text
    assert classes[CAP].dropped == {"par": [CardRef("C7", "top")]}
    assert classes["ppolyf_u_1k"].read == ("l", "w")
    assert classes["ppolyf_u_1k"].dropped == {"s": [CardRef("R3", "top")]}


def test_a_hierarchical_instance_and_a_plain_m_card_are_not_recorded():
    text = (
        ".subckt top a b\n"
        "X1 a b child gain=3\n"
        "M1 a b a a nfet_03v3 L=0.28u W=0.22u ad=1p\n"
        ".ends\n"
    )
    _, classes = _convert(text)
    assert classes == {}


def test_rows_merge_instances_of_one_class_in_card_order():
    text = (
        ".subckt top a b c\n"
        f"X1 a b {CAP} c_length=10u c_width=20u par=2\n"
        f"X2 b c {CAP} c_length=10u c_width=20u\n"
        f"X3 a c {CAP} c_length=10u c_width=20u par=3 dtemp=1\n"
        ".ends\n"
    )
    _, classes = _convert(text)
    row = classes[CAP]
    assert row.cards == 3
    assert row.dropped == {
        "dtemp": [CardRef("X3", "top")],
        "par": [CardRef("X1", "top"), CardRef("X3", "top")],
    }


def test_a_refused_card_leaves_nothing_recorded():
    text = (
        f"X1 a b {CAP} c_length=10u c_width=20u par=2\n"
        "X2 a b sub ppolyf_u_1k r_length=10u r_width=1u m=2\n"
    )
    with recording() as outer:
        with pytest.raises(NormalizeError, match="m=2"):
            with recording():
                convert_reference_netlist(text, deck="gf180mcu")
    assert outer.classes() == []


def test_a_nested_recording_joins_the_enclosing_one():
    with recording() as outer:
        with recording() as inner:
            convert_reference_netlist(
                f"X1 a b {CAP} c_length=10u c_width=20u par=2\n", deck="gf180mcu"
            )
        assert _classes(inner)[CAP].cards == 1
    assert _classes(outer)[CAP].dropped == {"par": [CardRef("X1", None)]}


def test_included_files_are_recorded_and_a_refused_one_is_not(tmp_path, capsys):
    good = tmp_path / "good.spice"
    good.write_text(
        f".subckt blk a b\nX1 a b {CAP} c_length=10u c_width=20u par=2\n.ends\n"
    )
    bad = tmp_path / "bad.spice"
    bad.write_text(
        ".subckt res a b sub\n"
        "X1 a b sub ppolyf_u_1k r_length=10u r_width=1u s=2\n"
        "X2 a b sub ppolyf_u_1k r_length=10u r_width=1u m=2\n"
        ".ends\n"
    )
    top = tmp_path / "top.spice"
    top_text = (
        f".include '{good}'\n.include '{bad}'\n"
        ".subckt top a b\nX9 a b blk\n"
        f"X8 a b {CAP} c_length=1u c_width=2u dtemp=5\n.ends\n"
    )
    top.write_text(top_text)
    with recording() as recorded:
        closure = convert_subckt_call_closure(top_text, str(top), deck="gf180mcu")
    assert closure.scratch_dir is not None
    classes = _classes(recorded)
    # The refused include is read as written, so its cards are not converted.
    assert list(classes) == [CAP]
    assert classes[CAP].cards == 2
    assert classes[CAP].dropped == {
        "dtemp": [CardRef("X8", "top")],
        "par": [CardRef("X1", "blk")],
    }
    assert "bad.spice" in capsys.readouterr().err
