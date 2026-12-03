"""The flat substrate body-pin check grades a pin only on evidence attributable
to it (issue #8325, review of #8594).

The census of every NMOS body in the layout is attributed back to the pin: a
pin is checked against the devices inside a placed instance of a cell whose
LEF declares it -- not the whole layout, where another master's or another
DNWELL island's bodies would be blamed on (or vouch for) the pin. A body on the
deck's synthesized substrate identity never matches a declared rail, and a
block promoted from "unchecked" keeps every declaration.

Controls run at the ``run_lvs`` entry point on the corpus ``inv_1`` (sky130)
and on a synthetic gf180mcu DNWELL-island row (adapted from
``test_extract_body_nets_isolated_region.py``); unit tests pin the scoping.
"""

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_module
from klayout_tools.extract import run_extract
from klayout_tools.lvs_substrate import (
    FlatNmosBulk,
    NmosBody,
    apply_substrate_pins,
    nmos_bodies,
    substrate_pin_findings,
)
from test_abstract_nwell_body_pins import _lef, _lvs
from test_abstract_substrate_body_pins import (
    _EXPECTED,
    _INV_CELL,
    _INV_LEF,
    _INV_PINS,
    _METHOD,
    _corpus_row,
    _excluded_block,
    _in_cell,
    _inline,
    _spice_bodies,
    _substrate_finding,
    _write,
)

# --- Finding 1a: a pin only an unplaced macro declares ------------------------

_GHOST_LEF = _lef("GHOST_CELL", [("BODY_GHOST", "GROUND", "pwell", [(0, 0, 1, 1)])])


def _ghost_power(tmp_path, expected, *, lef_text=_INV_LEF + _GHOST_LEF):
    lef = tmp_path / "ghost.lef"
    lef.write_text(lef_text)
    return _inline(
        tmp_path,
        _write(tmp_path, _corpus_row("VGND"), "ghost.gds"),
        str(lef),
        expected,
        cells=(_INV_CELL,),
        cell=_INV_CELL,
        pins=_INV_PINS,
    )


def test_pin_only_an_unplaced_macro_declares_stays_unchecked(tmp_path, monkeypatch):
    """Review #1: ``BODY_GHOST`` is a ``pwell`` pin of a LEF macro the layout
    never places. Its expectation has nothing to be checked on -- it stays in
    ``unchecked_expected_pins`` and is never certified by the other masters'
    tied bodies -- and, named alone, it does not even pay for a flat
    extraction."""
    real = extract_module.extract_netlist_from_layout
    calls = []
    monkeypatch.setattr(
        extract_module,
        "extract_netlist_from_layout",
        lambda *args, **kwargs: calls.append(1) or real(*args, **kwargs),
    )
    ghost = {"VPWR": "VPWR", "VGND": "VGND", "BODY_GHOST": "VGND"}
    power = _ghost_power(tmp_path, ghost)
    assert calls == []
    assert power["substrate_pin_method"] is None
    assert power["unchecked_expected_pins"] == ["BODY_GHOST"]
    assert "BODY_GHOST" not in power["power_pins"]
    assert power["findings"] == []

    # Beside a placed substrate pin it is still left out, VNB answered alone.
    power = _ghost_power(tmp_path, {**_EXPECTED, "BODY_GHOST": "VGND"})
    assert len(calls) == 1
    assert power["status"] == "match", power["findings"]
    assert power["substrate_pin_method"] == _METHOD
    assert power["unchecked_expected_pins"] == ["BODY_GHOST"]


# --- Finding 1b / 3: a gf180mcu DNWELL-island row -----------------------------

_ROW_PINS = {"A": "SIGNAL", "Y": "SIGNAL", "VPW": "GROUND"}
_ROW_LEF = _lef(
    "ROW_A",
    [
        ("A", "SIGNAL", "Metal1", [(0.0, 0.2, 0.4, 0.8)]),
        ("Y", "SIGNAL", "Metal1", [(1.6, 0.2, 2.0, 0.8)]),
        ("VPW", "GROUND", "Pwell", [(-0.9, -0.9, 2.9, 1.9)]),
    ],
)


def _island_unit(shapes, x0, index, tie_label):
    """One NMOS in its own DNWELL island, its substrate tie labelled
    ``tie_label`` (none: an open island) -- drawn into ``shapes(layer, dt)``."""

    def draw(layer, datatype, box):
        shapes(layer, datatype).insert(box)

    draw(22, 0, kdb.Box(x0, 0, x0 + 2000, 1000))  # Comp
    draw(30, 0, kdb.Box(x0 + 800, -200, x0 + 1200, 1200))  # Poly2 (gate)
    draw(33, 0, kdb.Box(x0 + 100, 300, x0 + 300, 700))  # Contact (S)
    draw(33, 0, kdb.Box(x0 + 1700, 300, x0 + 1900, 700))  # Contact (D)
    draw(34, 0, kdb.Box(x0, 200, x0 + 400, 800))  # Metal1 (S)
    draw(34, 0, kdb.Box(x0 + 1600, 200, x0 + 2000, 800))  # Metal1 (D)
    draw(12, 0, kdb.Box(x0 - 900, -900, x0 + 2900, 1900))  # DNWELL island
    for text, x in ((f"S{index}", x0 + 200), (f"D{index}", x0 + 1800)):
        shapes(34, 10).insert(kdb.Text(text, kdb.Trans(x, 500)))
    if tie_label is not None:
        draw(22, 0, kdb.Box(x0 - 700, -700, x0 - 500, -100))  # tie Comp
        draw(31, 0, kdb.Box(x0 - 700, -700, x0 - 500, -100))  # Pplus
        draw(33, 0, kdb.Box(x0 - 680, -650, x0 - 520, -150))  # tie contact
        draw(34, 0, kdb.Box(x0 - 750, -600, x0 - 450, -200))  # Metal1
        shapes(34, 10).insert(kdb.Text(tie_label, kdb.Trans(x0 - 600, -400)))


def _island_row(*, b_tie=None, b_in="top", second=True):
    """``ROW_A`` (placed, its LEF declares ``VPW``; island tied to ``A_GND``)
    and, when ``second``, an NMOS in a separate island tied to ``b_tie`` --
    drawn in the top cell or in an unabstracted ``ROW_B`` placement."""
    layout = kdb.Layout()

    def shapes_of(cell):
        return lambda layer, datatype: cell.shapes(layout.layer(layer, datatype))

    row_a, top = layout.create_cell("ROW_A"), layout.create_cell("top")
    _island_unit(shapes_of(row_a), 0, 0, "A_GND")
    top.insert(kdb.CellInstArray(row_a.cell_index(), kdb.Trans()))
    if second:
        host = top
        if b_in == "ROW_B":
            host = layout.create_cell("ROW_B")
            top.insert(kdb.CellInstArray(host.cell_index(), kdb.Trans(20000, 0)))
        _island_unit(shapes_of(host), 0 if host is not top else 20000, 1, b_tie)
    for name, x in (("a0", 200), ("y0", 1800)):
        top.shapes(layout.layer(34, 10)).insert(kdb.Text(name, kdb.Trans(x, 500)))
    return layout


def _island_power(tmp_path, expected, **row):
    lef = tmp_path / "row.lef"
    lef.write_text(_ROW_LEF)
    return _lvs(
        tmp_path,
        None,
        str(lef),
        "ROW_A",
        _ROW_PINS,
        ("A", "Y"),
        1,
        expected,
        layout={
            "file": _write(tmp_path, _island_row(**row), "islands.gds"),
            "deck": "gf180mcu",
            "top": "top",
            "abstract_cells": ["ROW_A"],
            "abstract_cell_lef": [str(lef)],
        },
    )


@pytest.mark.parametrize("b_in", ["top", "ROW_B"])
@pytest.mark.parametrize("b_tie", ["B_GND", None], ids=["b-tied", "b-open"])
def test_another_islands_bodies_do_not_blame_the_pin(tmp_path, b_tie, b_in):
    """Review #1: ``ROW_A``'s island is tied to ``A_GND`` and ``VPW`` expects
    it; an NMOS in a second island -- tied to ``B_GND`` or left open
    (``vsubs_iso<n>``) -- lies outside every cell that declares ``VPW`` and is
    not evidence about it, drawn in the top cell or in another master."""
    power = _island_power(tmp_path, {"VPW": "A_GND"}, b_tie=b_tie, b_in=b_in)
    assert power["status"] == "match", power["findings"]
    assert power["findings"] == []
    assert power["substrate_pin_method"] == {
        "method": "flat-device-bulk",
        "pins": ["VPW"],
    }
    assert power["unchecked_expected_pins"] == []
    assert power["excluded_pins"] == []


def test_the_pins_own_island_is_still_checked(tmp_path):
    """Control: the same row with ``ROW_A``'s own island open is a mismatch
    naming that island's synthesized net, and only its one device -- so the
    scoping did not turn the check off."""
    lef = tmp_path / "row.lef"
    lef.write_text(_ROW_LEF)
    power = _island_power(tmp_path, {"VPW": "WRONG_NET"}, second=False)
    assert power["status"] == "mismatch"
    finding = _substrate_finding(power, "VPW")
    assert [(g["net"], g["instance_count"]) for g in finding["nets"]] == [("A_GND", 1)]
    assert finding["instance_count"] == 1


def test_body_pin_alone_keeps_every_other_declaration(tmp_path):
    """Review #3: ``ROW_A`` declares two signal pins and ``VPW``, so the body
    pin is the only checkable power pin. The verdict it produces carries the
    resolved declaration and keeps the declared-but-unobserved pin visible,
    as it is in every block that has a metal pin to check."""
    expected = {"VPW": "A_GND", "UNOBSERVED": "OTHER"}
    power = _island_power(tmp_path, expected, second=False)
    assert power["status"] == "match", power["findings"]
    assert power["expected_nets"] == {"UNOBSERVED": "OTHER", "VPW": "A_GND"}
    assert power["unchecked_expected_pins"] == ["UNOBSERVED"]
    assert power["power_pins"] == ["VPW"]
    assert power["substrate_pin_method"] == {
        "method": "flat-device-bulk",
        "pins": ["VPW"],
    }


# --- Finding 2: a drawn rail named like the synthesized global ----------------


def test_disconnected_rail_named_like_the_synthesized_global_is_a_mismatch(tmp_path):
    """Review #2: on the untied corpus row a separate met1 rectangle labelled
    ``VSUBS`` is its own net no body reaches, while the bodies sit on the
    deck's synthesized ``vsubs`` -- two nets that only differ in case. Naming
    the rail ``VSUBS`` in ``expected_nets`` must not make the untied row
    match."""
    layout = _corpus_row(None)
    top = layout.cell("top")
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(-3000, 5000, -2000, 5400))
    top.shapes(layout.layer(68, 5)).insert(kdb.Text("VSUBS", kdb.Trans(-2500, 5200)))
    lef = tmp_path / "rail.lef"
    lef.write_text(_INV_LEF)
    gds = _write(tmp_path, layout, "rail.gds")
    # Both conductors exist: the drawn rail with no device, the synthesized
    # global with both bodies.
    nets = run_extract(gds, "sky130", output=str(tmp_path / "rail.spice"), top="top")[
        "nets"
    ]
    assert {
        n["name"]: n["device_count"] for n in nets if n["name"].lower() == "vsubs"
    } == {
        "VSUBS": 0,
        "vsubs": 2,
    }
    power = _inline(
        tmp_path,
        gds,
        str(lef),
        {**_EXPECTED, "VNB": "VSUBS"},
        cells=(_INV_CELL,),
        cell=_INV_CELL,
        pins=_INV_PINS,
    )
    assert power["status"] == "mismatch"
    finding = _substrate_finding(power)
    assert finding["expected_net"] == "VSUBS"
    assert [(g["net"], g["instance_count"]) for g in finding["nets"]] == [("vsubs", 2)]
    assert "differs from it only in case" in finding["description"]


# --- Unit: the scoping and the identity rule ----------------------------------


def test_synthesized_substrate_identity_never_matches_a_declared_rail():
    """``vsubs`` is the deck's synthesized global, not a drawn net, so it is
    offending even when the declared name case-folds to it -- a drawn
    ``VSUBS`` label is a different conductor no body reaches. A drawn
    lower-case rail still matches."""
    bodies = [NmosBody("vsubs"), NmosBody("vsubs")]
    (finding,) = substrate_pin_findings("VNB", "VSUBS", bodies, "vsubs")
    assert [(g["net"], g["instance_count"]) for g in finding["nets"]] == [("vsubs", 2)]
    assert "differs from it only in case" in finding["description"]
    island = [NmosBody("vsubs_iso1")]
    (finding,) = substrate_pin_findings("VNB", "VSUBS_ISO1", island, "vsubs")
    assert [g["net"] for g in finding["nets"]] == ["vsubs_iso1"]
    assert substrate_pin_findings("VNB", "VGND", [NmosBody("vgnd")], "vsubs") == []


def test_nmos_bodies_attributes_devices_by_instance_path(tmp_path):
    """Each device carries the upper-cased GDS cells on its instance path,
    looked up in the top circuit's paths only (a device with no entry, or in
    another circuit, has none)."""
    netlist = _spice_bodies(tmp_path)
    (circuit,) = netlist.each_circuit()
    untied = next(
        device.id()
        for device in circuit.each_device()
        if device.device_class().name == "NFET"
        and device.net_for_terminal(3).expanded_name() == "VSUBS"
    )
    paths = {untied: [{"cell": "Row_A"}, {"cell": "inv", "array_index": None}]}

    def census(top):
        return sorted(
            (body.net, body.cells) for body in nmos_bodies(netlist, "NFET", top, paths)
        )

    assert census(circuit.name) == [
        ("VGND", ()),
        ("VGND", ()),
        ("VSUBS", ("ROW_A", "INV")),
    ]
    assert census("OTHER") == [("VGND", ()), ("VGND", ()), ("VSUBS", ())]


def test_apply_substrate_pins_grades_each_pin_on_its_own_masters():
    """Two masters with distinct body pins, each tied to its own rail: both
    expectations match against their own devices (the other's bodies would
    have blamed each). A master placed with no NMOS inside it cannot answer
    its pin -- indeterminate, with the cause -- however many bodies sit
    elsewhere."""
    block = {
        **_excluded_block(),
        "unchecked_expected_pins": ["BODY_A", "BODY_B"],
        "excluded_pins": [
            {"pin": "BODY_A", "cells": ["ROW_A"], "instance_count": 1, "reason": "x"},
            {"pin": "BODY_B", "cells": ["ROW_B"], "instance_count": 1, "reason": "x"},
        ],
    }
    substrate = frozenset({("ROW_A", "BODY_A"), ("ROW_B", "BODY_B")})
    expected = {"BODY_A": "A_GND", "BODY_B": "B_GND"}
    devices = _in_cell("A_GND", 1, "ROW_A") + _in_cell("B_GND", 2, "ROW_B")
    out = apply_substrate_pins(
        dict(block), expected, substrate, lambda: FlatNmosBulk(devices=devices)
    )
    assert out["status"] == "match", out["findings"]
    assert out["substrate_pin_method"]["pins"] == ["BODY_A", "BODY_B"]
    assert out["unchecked_expected_pins"] == []

    # B's master holds no device: only A's evidence exists.
    out = apply_substrate_pins(
        dict(block),
        expected,
        substrate,
        lambda: FlatNmosBulk(devices=_in_cell("A_GND", 1, "ROW_A")),
    )
    assert out["substrate_pin_method"]["pins"] == ["BODY_A"]
    assert out["unchecked_expected_pins"] == ["BODY_B"]
    (excluded,) = out["excluded_pins"]
    assert excluded["pin"] == "BODY_B"
    assert "no NMOS device of the flat extraction lies inside" in excluded["reason"]
    assert "ROW_B" in excluded["reason"]

    # A pin no placed instance carries (no excluded entry) is never selected,
    # so the census is not even taken.
    untouched = dict(block, excluded_pins=[])
    out = apply_substrate_pins(untouched, expected, substrate, lambda: 1 / 0)
    assert out["substrate_pin_method"] is None
