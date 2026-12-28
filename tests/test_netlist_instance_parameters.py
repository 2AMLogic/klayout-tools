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

from klayout_tools._instance_parameters import CardRef, ClassParameters, recording
from klayout_tools.netlist_normalize import (
    _MULTIPLICITY_PARAMS,
    NormalizeError,
    convert_reference_netlist,
)
from klayout_tools.netlist_normalize_includes import convert_subckt_call_closure
from klayout_tools.pdk_models import DeviceLookup, build_device_binding_map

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
    # A resistor's m=1 asks for nothing the converted card does not say.
    _, classes = _convert("X1 a b sub ppolyf_u_1k r_length=10u r_width=1u m=1\n")
    assert classes["ppolyf_u_1k"].read == ("m", "r_length", "r_width")
    assert classes["ppolyf_u_1k"].dropped == {}


@pytest.mark.parametrize("value", ["0.5", "0", "-1"])
@pytest.mark.parametrize(
    ("deck", "card", "names"),
    [
        (
            "gf180mcu",
            "X1 a b sub ppolyf_u_1k r_length=10u r_width=1u",
            ("m", "nf", "mult", "mf"),
        ),
        ("gf180mcu", f"X1 a b {CAP} c_length=10u c_width=20u", ("nf", "mult", "mf")),
        (
            "sky130",
            "X1 a b sky130_fd_pr__diode_pw2nd_05v5 area=4p perim=8u",
            ("m", "nf", "mult", "mf"),
        ),
        ("sky130", "X1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=1", ("mf",)),
    ],
    ids=["resistor", "capacitor", "diode", "mos"],
)
def test_a_multiplier_checked_but_left_off_the_card_is_dropped(
    deck, card, names, value
):
    """Only a multiplier above 1 is refused. A lower one passes the check and
    has no effect on the converted card, while a simulator scales the device
    by it: ``m=0.5`` on a poly resistor halves its current, as ``s=2`` does."""
    plain, _ = _convert(f"{card}\n", deck=deck)
    for name in names:
        result, classes = _convert(f"{card} {name}={value}\n", deck=deck)
        assert result.text == plain.text
        (row,) = classes.values()
        assert name not in row.read
        assert row.dropped == {name: [CardRef("X1", None)]}
        _, classes = _convert(f"{card} {name}=1\n", deck=deck)
        (row,) = classes.values()
        assert name in row.read
        assert row.dropped == {}


def test_a_multiplier_is_judged_card_by_card():
    card = "a b sub ppolyf_u_1k r_length=10u r_width=1u"
    _, classes = _convert(f"X1 {card} m=1\nX2 {card} m=0.5\n")
    row = classes["ppolyf_u_1k"]
    assert "m" in row.read
    assert row.dropped == {"m": [CardRef("X2", None)]}


def test_a_capacitor_mf_that_repeats_m_is_read():
    """``MF=2 m=2`` is one multiplier (issue #4951), and the card carries it."""
    _, classes = _convert(f"X1 a b {CAP} c_length=10u c_width=20u mf=2 m=2\n")
    assert classes[CAP].read == ("c_length", "c_width", "m", "mf")
    assert classes[CAP].dropped == {}


def test_a_diode_pj_is_dropped_when_perim_is_the_one_read():
    diode = "X1 a b sky130_fd_pr__diode_pw2nd_05v5 area=4p"
    both, classes = _convert(f"{diode} perim=8u pj=99u\n", deck="sky130")
    assert "P=8U" in both.text
    (row,) = classes.values()
    assert row.kind == "diode"
    assert row.read == ("area", "perim")
    assert row.dropped == {"pj": [CardRef("X1", None)]}

    alone, classes = _convert(f"{diode} pj=8u\n", deck="sky130")
    assert alone.text == both.text
    (row,) = classes.values()
    assert row.read == ("area", "pj")
    assert row.dropped == {}


_NODES = {"mos": "d g s b", "resistor": "a b", "capacitor": "a b", "diode": "a b"}

#: Every name a converter reads, and some none does.
_NAMES = sorted(
    {"l", "w", "r_length", "r_width", "c_length", "c_width", "area", "perim", "pj"}
    | {"ad", "as", "pd", "ps", "nrd", "nrs", "sa", "sb", "sd", "ng", "par", "s"}
    | {"trise", "no_such_parameter", *_MULTIPLICITY_PARAMS}
)
_VALUES = ("0", "0.5", "1", "2", "-1", "3u")


def _bases(lookup: DeviceLookup) -> list[dict[str, str]]:
    """Cards to add one parameter to: the bare call and the sized one."""
    sized = {name: "10u" for name in (lookup.length_param, lookup.width_param) if name}
    if lookup.kind == "mos":
        return [{"l": "10u", "w": "10u"}]
    if lookup.kind == "diode":
        return [{}, sized, {"area": "4p", "perim": "8u"}, {**sized, "area": "4p"}]
    return [{}, sized]


def _try(
    deck: str, name: str, nodes: str, params: dict[str, str]
) -> tuple[str, ClassParameters] | None:
    stated = "".join(f" {key}={value}" for key, value in params.items())
    try:
        result, classes = _convert(f"X1 {nodes} {name}{stated}\n", deck=deck)
    except NormalizeError:
        return None
    (row,) = classes.values()
    return result.text, row


@pytest.mark.parametrize("deck", ["sky130", "gf180mcu", "sg13g2", "sg13cmos5l"])
def test_a_read_parameter_changes_the_card_and_a_dropped_one_does_not(deck):
    """The rule behind the three buckets, over every device shape of a deck
    and every parameter name: a name listed as read changes the converted
    card, or is a multiplier of 1; any other name leaves the card as it is
    without the parameter. A refused card reports nothing."""
    shapes = {
        (b.kind, b.length_param, b.width_param, b.emitter_area_um2 is None): (name, b)
        for name, b in build_device_binding_map(deck).items()
    }
    checked = {"read": 0, "not read": 0}
    for subckt, lookup in shapes.values():
        nodes = _NODES.get(lookup.kind, "c b e")
        for base in _bases(lookup):
            for name in _NAMES:
                without = {key: base[key] for key in base if key != name}
                reference = _try(deck, subckt, nodes, without)
                for value in _VALUES:
                    converted = _try(deck, subckt, nodes, {**without, name: value})
                    if converted is None:
                        continue
                    case = f"{subckt} {without} {name}={value}"
                    text, row = converted
                    buckets = [name in row.read, name in row.ignored]
                    assert sum([*buckets, name in row.dropped]) == 1, case
                    changed = reference is None or text != reference[0]
                    neutral = value == "1" and name in (*_MULTIPLICITY_PARAMS, "ng")
                    if neutral:
                        assert name in row.read, case
                    if name in row.read:
                        assert changed or neutral, case
                        checked["read"] += 1
                    else:
                        assert not changed, case
                        checked["not read"] += 1
    assert all(checked.values()), checked


def test_mos_parasitic_estimates_are_ignored_not_dropped():
    result, classes = _convert(_SKY130_MOS, deck="sky130")
    assert "M1 y a vss vss nfet L=0.15U W=1U" in result.text
    row = classes["nfet"]
    assert row.kind == "mos"
    assert row.read == ("l", "m", "mult", "nf", "w")
    assert row.ignored == (
        "ad",
        "as",
        "nrd",
        "nrs",
        "pd",
        "ps",
        "sa",
        "sb",
        "sd",
    )
    assert row.dropped == {}


def test_non_unit_mos_mult_is_still_ignored():
    _, classes = _convert(_SKY130_MOS.replace("mult=1", "mult=2"), deck="sky130")
    row = classes["nfet"]
    assert "mult" in row.ignored
    assert "mult" not in row.read
    assert row.dropped == {}


@pytest.mark.parametrize(
    ("kind", "nodes"), [("inductor", "a b s"), ("varactor", "a b w s")]
)
def test_a_unit_multiplier_is_read_on_a_mapped_passive(kind, nodes):
    _, classes = _convert(
        f"X1 {nodes} cell m=1 nf=1 mf=1 mult=1 ng=1\n",
        device_map={"cell": {"kind": kind, "class": "device"}},
    )
    assert classes["device"].read == ("m", "mf", "mult", "nf", "ng")
    assert classes["device"].dropped == {}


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


def test_an_include_that_stays_as_written_for_its_path_records_nothing(
    tmp_path, capsys
):
    """``mid`` converts, but it names a path no quote can hold, so no copy of
    it is made and the reader opens the original: its cards were not
    converted either."""
    (tmp_path / "mid.spice").write_text(
        ".include it's.spice\n.subckt mid a b\n"
        f"X1 a b {CAP} c_length=10u c_width=20u par=2\n.ends\n"
    )
    top = tmp_path / "top.spice"
    text = (
        ".include mid.spice\n.subckt top a b sub\nX9 a b mid\n"
        "X8 a b sub ppolyf_u_1k r_length=10u r_width=1u s=2\n.ends\n"
    )
    top.write_text(text)
    with recording() as recorded:
        convert_subckt_call_closure(text, str(top), deck="gf180mcu")
    assert "cannot be made absolute" in capsys.readouterr().err
    assert list(_classes(recorded)) == ["ppolyf_u_1k"]
