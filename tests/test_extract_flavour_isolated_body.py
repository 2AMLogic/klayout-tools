"""Flavoured NMOS body inside a gf180mcu DNWELL island (issue #8337).

Issue #1128 gave a default-class NMOS inside a `DNWELL` (12/0) island that
island's own body net. A `mos_flavours` NMOS (gf180mcu's `Dualgate` 55/0
`06v0` device) still bound the deck-wide `vsubs`, so its body and its own P+
tie landed on two different nets. These tests pin the fix, including the
four controls an operator ran against the foundry LVS runset on the issue:

| GDS change                    | expected body at D0, D1, D2 |
|-------------------------------|-----------------------------|
| 3.3 V devices                 | TIE0, TIE1, vsubs           |
| all three 6 V                 | TIE0, TIE1, vsubs           |
| only D0 and D2 6 V            | TIE0, TIE1, vsubs           |
| all 6 V, second tie renamed   | TIE0, BIAS1, vsubs          |

D0 and D1 each sit in their own DNWELL island with drawn LVPWELL (204/0),
Nplus over the device active (32/0) and a labelled P+ tie. D2 sits outside
every island with no tie. The foundry runset names D2's body `SUB`; the
curated deck's substrate global is `vsubs`.

Issue #8364 adds the flavour x isolation combinations #8343 left untested:
a dummy-suppressed gate in an island, a mirrored LDNMOS, and sky130's
ring-gated `dnwell` islands with an `hvi` NMOS.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ldmos import make_ldmos_layout
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import _describe_devices, _extract_netlist, run_extract
from test_extract import (
    _draw_sky130_nmos,
    _make_pdk_install,
    _nfet_by_drain,
    _write_gds,
)

DUALGATE = (55, 0)


def _draw(top: kdb.Cell, layer: tuple[int, int], box: kdb.Box) -> None:
    top.shapes(top.layout().layer(*layer)).insert(box)


def _label(top: kdb.Cell, text: str, x: int, y: int) -> None:
    top.shapes(top.layout().layer(34, 10)).insert(kdb.Text(text, kdb.Trans(x, y)))


def _nmos(top: kdb.Cell, x0: int, y0: int, index: int, *, six_volt: bool) -> None:
    """One contacted NMOS, Comp 2000 x 1000, gate at x0+800..x0+1200,
    labelled `S<index>`/`D<index>`. `six_volt` draws `Dualgate` over it."""
    _draw(top, (22, 0), kdb.Box(x0, y0, x0 + 2000, y0 + 1000))  # Comp
    _draw(top, (32, 0), kdb.Box(x0 - 100, y0 - 100, x0 + 2100, y0 + 1100))  # Nplus
    _draw(top, (30, 0), kdb.Box(x0 + 800, y0 - 200, x0 + 1200, y0 + 1200))  # Poly2
    _draw(top, (33, 0), kdb.Box(x0 + 100, y0 + 300, x0 + 300, y0 + 700))
    _draw(top, (33, 0), kdb.Box(x0 + 1700, y0 + 300, x0 + 1900, y0 + 700))
    _draw(top, (34, 0), kdb.Box(x0, y0 + 200, x0 + 400, y0 + 800))
    _draw(top, (34, 0), kdb.Box(x0 + 1600, y0 + 200, x0 + 2000, y0 + 800))
    _label(top, f"S{index}", x0 + 200, y0 + 500)
    _label(top, f"D{index}", x0 + 1800, y0 + 500)
    if six_volt:
        _draw(top, DUALGATE, kdb.Box(x0 - 300, y0 - 400, x0 + 2300, y0 + 1400))


def _tie(top: kdb.Cell, x0: int, label: str | None) -> None:
    """A contacted P+ substrate tie left of a unit at `x0`, optionally labelled."""
    _draw(top, (22, 0), kdb.Box(x0 - 700, -700, x0 - 500, -100))  # Comp
    _draw(top, (31, 0), kdb.Box(x0 - 800, -800, x0 - 400, 0))  # Pplus
    _draw(top, (33, 0), kdb.Box(x0 - 680, -650, x0 - 520, -150))  # Contact
    _draw(top, (34, 0), kdb.Box(x0 - 750, -600, x0 - 450, -200))  # Metal1
    if label is not None:
        _label(top, label, x0 - 600, -400)


def _island(top: kdb.Cell, x0: int, height: int = 1900) -> None:
    """DNWELL with an LVPWELL inside it, enclosing one unit at `x0`."""
    _draw(top, (12, 0), kdb.Box(x0 - 1200, -1200, x0 + 3200, height + 300))
    _draw(top, (204, 0), kdb.Box(x0 - 900, -900, x0 + 2900, height))


def _three_unit_layout(
    six_volt: tuple[bool, bool, bool],
    ties: tuple[str | None, str | None] = ("TIE0", "TIE1"),
) -> kdb.Layout:
    """D0 and D1 in separate DNWELL islands with their own ties, D2 outside."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    for index, x0 in enumerate((0, 20000)):
        _island(top, x0)
        _tie(top, x0, ties[index])
    for index, x0 in enumerate((0, 20000, 40000)):
        _nmos(top, x0, 0, index, six_volt=six_volt[index])
    return layout


def _extract(layout: kdb.Layout, tmp_path: Path, name: str, **kwargs) -> dict:
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    return run_extract(
        path, "gf180mcu", output=str(tmp_path / f"{name}.spice"), **kwargs
    )


def _bodies(report: dict) -> list[str]:
    return [_nfet_by_drain(report["devices"], f"D{i}")["nets"]["b"] for i in range(3)]


@pytest.mark.parametrize(
    ("six_volt", "ties", "expected"),
    [
        ((False, False, False), ("TIE0", "TIE1"), ["TIE0", "TIE1", "vsubs"]),
        ((True, True, True), ("TIE0", "TIE1"), ["TIE0", "TIE1", "vsubs"]),
        ((True, False, True), ("TIE0", "TIE1"), ["TIE0", "TIE1", "vsubs"]),
        ((True, True, True), ("TIE0", "BIAS1"), ["TIE0", "BIAS1", "vsubs"]),
    ],
    ids=["3v3", "all-6v", "mixed-6v", "all-6v-renamed-tie"],
)
def test_flavoured_nmos_body_joins_its_island_tie(tmp_path, six_volt, ties, expected):
    """The four controls from the issue. The renamed tie checks that the
    body follows the tie it is actually connected to, not a name pattern."""
    report = _extract(_three_unit_layout(six_volt, ties), tmp_path, "controls")
    assert _bodies(report) == expected
    assert report["device_counts"] == {"nfet": 3}
    # No synthesized per-island placeholder survives next to a labelled tie.
    names = {net["name"] for net in report["nets"]}
    assert not {"vsubs_iso0", "vsubs_iso1"} & names


def test_unlabelled_tie_keeps_island_identity_and_no_orphan_vsubs(tmp_path):
    """One isolated 6 V NMOS with an unlabelled tie: body `vsubs_iso0`, on
    the tie's own net, and no zero-device `vsubs` net beside it."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _island(top, 0)
    _tie(top, 0, None)
    _nmos(top, 0, 0, 0, six_volt=True)
    report = _extract(layout, tmp_path, "unlabelled")
    assert _nfet_by_drain(report["devices"], "D0")["nets"]["b"] == "vsubs_iso0"
    names = {net["name"] for net in report["nets"]}
    assert "vsubs_iso0" in names
    assert "vsubs" not in names


def test_two_islands_get_distinct_synthesized_bodies(tmp_path):
    """Unlabelled ties in two islands: `vsubs_iso0` and `vsubs_iso1`, while
    the 6 V NMOS outside every island stays on the shared `vsubs`."""
    report = _extract(
        _three_unit_layout((True, True, True), (None, None)), tmp_path, "two"
    )
    assert _bodies(report) == ["vsubs_iso0", "vsubs_iso1", "vsubs"]


def test_default_and_flavoured_nmos_in_one_island_share_a_body(tmp_path):
    """A 3.3 V and a 6 V NMOS in one island, one tie: one body net."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _island(top, 0, height=3900)
    _tie(top, 0, None)
    _nmos(top, 0, 0, 0, six_volt=False)
    _nmos(top, 0, 2400, 1, six_volt=True)
    report = _extract(layout, tmp_path, "shared")
    devices = report["devices"]
    assert _nfet_by_drain(devices, "D0")["nets"]["b"] == "vsubs_iso0"
    assert _nfet_by_drain(devices, "D1")["nets"]["b"] == "vsubs_iso0"


def test_pdk_still_binds_nfet_06v0_for_isolated_dualgate_nmos(tmp_path):
    """The per-island pass keeps the flavour tag, so `--pdk` binds each gate
    by its own marker, as the foundry netlists did in the mixed control."""
    root = _make_pdk_install(tmp_path, "gf180mcuA")
    report = _extract(
        _three_unit_layout((True, False, True)),
        tmp_path,
        "pdk",
        pdk_variant="gf180mcuA",
        pdk_root=root,
    )
    assert report["device_counts"] == {"nfet": 3}
    assert {d["class"] for d in report["devices"]} == {"nfet"}
    text = Path(report["netlist_path"]).read_text()
    cards = {
        next(tok for tok in line.split() if tok.startswith("D")): line
        for line in text.splitlines()
        if line.startswith("X")
    }
    assert " nfet_06v0 " in cards["D0"]
    assert " nfet_03v3 " in cards["D1"]
    assert " nfet_06v0 " in cards["D2"]
    assert " TIE0 " in cards["D0"]


def _netlist_text(layout: kdb.Layout, deck) -> tuple[str, list[dict]]:
    netlist = _extract_netlist(layout, layout.top_cell(), deck)[0]
    circuit = netlist.circuit_by_name(layout.top_cell().name)
    return netlist.to_s(), _describe_devices(circuit)[0]


def test_isolation_disabled_keeps_global_body_for_flavoured_nmos():
    """With `substrate_isolation=None` the flavoured path is the unsplit
    pre-#8337 one: DNWELL is inert, so the netlist is byte for byte the one
    the same layout gives with its DNWELL shapes deleted, and the two ties
    merge onto one global body as in the default-class opt-in test."""
    deck = get_extraction_deck("gf180mcu")
    disabled = dataclasses.replace(deck, substrate_isolation=None)
    layout = _three_unit_layout((True, True, True))
    text, devices = _netlist_text(layout, disabled)
    bodies = {_nfet_by_drain(devices, f"D{i}")["nets"]["b"] for i in range(3)}
    assert bodies == {"TIE0|TIE1"}
    layout.top_cell().shapes(layout.layer(12, 0)).clear()
    assert _netlist_text(layout, disabled)[0] == text


def _ldnmos_in_dnwell(mirrored: bool) -> kdb.Layout:
    layout = make_ldmos_layout("n", mirrored=mirrored)
    top = layout.top_cell()
    _draw(top, (12, 0), kdb.Box(-2500, -2500, 5000, 3000))  # DNWELL
    _tie(top, -800, None)
    return layout


@pytest.mark.parametrize("mirrored", [False, True])
def test_isolated_ldnmos_keeps_distinct_source_and_drain(tmp_path, mirrored):
    """Issue #8438: the foundry runset derives no N-LDMOS inside DNWELL
    (`mos_derivations.lvs` subtracts it; MDN.14 forbids MVSD on DNWELL), so
    the real deck extracts no device (no fall-through to a 6 V or 3.3 V
    NMOS either) and reports the LDMOS_XTOR marker instead of dropping it."""
    report = _extract(_ldnmos_in_dnwell(mirrored), tmp_path, "ldnmos")
    assert report["device_counts"] == {}
    (entry,) = report["unsupported_devices"]
    assert (entry["kind"], entry["marker"]) == ("ldmos", "226/0")


@pytest.mark.parametrize("mirrored", [False, True])
def test_isolated_drain_marker_flavour_keeps_island_body_and_terminals(
    tmp_path, monkeypatch, mirrored
):
    """The #8337 split still holds for a `drain_marker` flavour that does not
    exclude the isolation layer: with `exclude_layers` cleared, the LDNMOS
    takes the island body and its `tS`/`tD` terminals stay D, G, S."""
    deck = get_extraction_deck("gf180mcu")
    flavours = tuple(
        dataclasses.replace(f, exclude_layers=()) for f in deck.mos_flavours
    )
    deck = dataclasses.replace(deck, mos_flavours=flavours)
    monkeypatch.setattr("klayout_tools.extract.get_extraction_deck", lambda *_: deck)
    report = _extract(_ldnmos_in_dnwell(mirrored), tmp_path, "ldnmos")
    (device,) = report["devices"]
    # The drain is the MVSD side whichever physical side that is.
    assert device["nets"] == {"s": "S", "g": "G", "d": "D", "b": "vsubs_iso0"}
    card = next(
        line
        for line in Path(report["netlist_path"]).read_text().splitlines()
        if line.startswith("M")
    )
    assert card.split()[1:4] == ["D", "G", "S"]


def _dw_resistor(top: kdb.Cell, y0: int) -> None:
    """A contacted `ppolyf_u_1k_dw` body (4 x 4 um, no SAB) in its own
    DNWELL at `y0`, so the deck's inside-well conductor is registered."""
    _draw(top, (12, 0), kdb.Box(-2000, y0 - 2000, 14000, y0 + 6000))  # DNWELL
    _draw(top, (30, 0), kdb.Box(0, y0, 12000, y0 + 4000))  # Poly2
    _draw(top, (110, 5), kdb.Box(4000, y0, 8000, y0 + 4000))  # RES_MK
    _draw(top, (62, 0), kdb.Box(3800, y0 - 200, 8200, y0 + 4200))  # Resistor
    for x, pin in ((1000, "RA"), (11000, "RB")):
        _draw(top, (33, 0), kdb.Box(x - 110, y0 + 1890, x + 110, y0 + 2110))
        _draw(top, (34, 0), kdb.Box(x - 400, y0 + 1600, x + 400, y0 + 2400))
        _label(top, pin, x, y0 + 2000)


@pytest.mark.parametrize("mirrored", [False, True])
def test_dw_resistor_well_tap_skips_gated_diffusion(tmp_path, monkeypatch, mirrored):
    """Issue #8355: with a `_dw` resistor present the DNWELL conductor and its
    `ntap_dw` tap are registered, but N+ a gate crosses is a MOS, not a tap:
    the LDNMOS in DNWELL keeps distinct D, G, S instead of shorting through
    the well."""
    deck = get_extraction_deck("gf180mcu")
    flavours = tuple(
        dataclasses.replace(f, exclude_layers=()) for f in deck.mos_flavours
    )
    deck = dataclasses.replace(deck, mos_flavours=flavours)
    monkeypatch.setattr("klayout_tools.extract.get_extraction_deck", lambda *_: deck)
    layout = _ldnmos_in_dnwell(mirrored)
    _dw_resistor(layout.top_cell(), 10000)
    report = _extract(layout, tmp_path, "ldnmos_dw")
    by_class = {d["class"]: d for d in report["devices"]}
    assert set(by_class) == {"ppolyf_u_1k_dw", "nfet"}
    assert by_class["nfet"]["nets"] == {
        "s": "S",
        "g": "G",
        "d": "D",
        "b": "vsubs_iso0",
    }


def test_excluded_isolation_layer_skips_the_island_split(tmp_path, monkeypatch):
    """A flavour whose `exclude_layers` holds `substrate_isolation` has no
    device left inside an island, so it never takes the per-island body
    split (the foundry binds `nfet_10v0_asym` `'W' => sub`). Even a finger
    whose cut diffusion only touches DNWELL is handed no island."""
    from klayout_tools import extract_flavour

    seen: dict[str, int] = {}
    real = extract_flavour._isolated_nfet_passes

    def spy(l2n, flavour, nfet, nfet_body, isolation):
        seen[flavour.flavour] = len(isolation[0])
        return real(l2n, flavour, nfet, nfet_body, isolation)

    monkeypatch.setattr(extract_flavour, "_isolated_nfet_passes", spy)
    layout = make_ldmos_layout("n")
    # DNWELL up to the gate's source edge: the source diffusion is cut away,
    # what is left of the device touches the island.
    _draw(layout.top_cell(), (12, 0), kdb.Box(-2500, -2500, 800, 3000))
    _extract(layout, tmp_path, "edge")
    assert seen["10v0_asym_n"] == 0
    assert seen["06v0"] == 1


GF180_DUMMY = (100, 50)


@pytest.mark.parametrize("dummy_index", [0, 2], ids=["inside", "outside"])
def test_default_dummy_stays_suppressed_in_isolation_passes(tmp_path, dummy_index):
    layout = _three_unit_layout((False, False, False))
    x = 20000 * dummy_index
    _draw(layout.top_cell(), GF180_DUMMY, kdb.Box(x + 700, -300, x + 1300, 1300))
    report = _extract(layout, tmp_path, "dummy")
    assert report["dummy_devices_dropped"] == 1
    bodies = {d["nets"]["d"]: d["nets"]["b"] for d in report["devices"]}
    expected = {"D0": "TIE0", "D1": "TIE1", "D2": "vsubs"}
    del expected[f"D{dummy_index}"]
    assert bodies == expected


@pytest.mark.parametrize("island", [True, False], ids=["in-island", "no-island"])
def test_partial_dummy_cuts_the_default_gate_once(tmp_path, island):
    layout = _three_unit_layout((False, False, False))
    if not island:
        layout.top_cell().shapes(layout.layer(12, 0)).clear()
    _draw(layout.top_cell(), GF180_DUMMY, kdb.Box(700, 600, 1300, 1300))
    report = _extract(layout, tmp_path, "partial")
    assert report["dummy_devices_dropped"] == 0
    assert report["device_counts"] == {"nfet": 3}
    device = _nfet_by_drain(report["devices"], "D0")
    assert device["params"]["w_um"] == pytest.approx(0.6)
    assert device["nets"]["b"] == ("TIE0" if island else "TIE0|TIE1")


@pytest.mark.parametrize("island", [True, False], ids=["in-island", "no-island"])
def test_dummy_marked_flavoured_nmos_in_island_stays_suppressed(tmp_path, island):
    """A `dummy` marker over only D0's 6 V gate drops D0 alone, whether or
    not D0 sits in a DNWELL island: the island split must not bring the
    suppressed gate back, and the drop is counted once."""
    layout = _three_unit_layout((True, True, True))
    if not island:
        layout.top_cell().shapes(layout.layer(12, 0)).clear()
    _draw(layout.top_cell(), GF180_DUMMY, kdb.Box(700, -300, 1300, 1300))
    report = _extract(layout, tmp_path, "dummy")
    assert report["device_counts"] == {"nfet": 2}
    assert report["dummy_devices_dropped"] == 1
    drains = {_nfet_by_drain(report["devices"], f"D{i}")["nets"]["d"] for i in (1, 2)}
    assert drains == {"D1", "D2"}
    assert not any(d["nets"]["d"] == "D0" for d in report["devices"])
    d1_body = _nfet_by_drain(report["devices"], "D1")["nets"]["b"]
    assert d1_body == ("TIE1" if island else "TIE0|TIE1")


def _sky130_ring_layout(ring: str, *, hvi: bool) -> kdb.Layout:
    """D0 inside a sky130 `dnwell` (64/18) plate, D1 far outside it; neither
    has a tap. `hvi` draws the 5 V marker (75/20) over D0 only. `ring`
    ("closed" | "open" | "none") draws an n-well (64/20) ring round the
    plate; "open" leaves a gap in its left side."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw_sky130_nmos(top, layout, 0, "S0", drain_label="D0")
    _draw_sky130_nmos(top, layout, 20000, "S1", drain_label="D1")
    if hvi:
        _draw(top, (75, 20), kdb.Box(-500, -500, 2500, 1500))
    _draw(top, (64, 18), kdb.Box(-1500, -1500, 3500, 2500))
    sides = [
        kdb.Box(-2500, -2500, 4500, -1000),
        kdb.Box(-2500, 2000, 4500, 3500),
        kdb.Box(3000, -2500, 4500, 3500),
    ]
    if ring == "closed":
        sides.append(kdb.Box(-2500, -2500, -1000, 3500))
    elif ring == "open":
        sides += [kdb.Box(-2500, -2500, -1000, 0), kdb.Box(-2500, 1000, -1000, 3500)]
    else:
        sides = []
    for box in sides:
        _draw(top, (64, 20), box)
    return layout


@pytest.mark.parametrize("hvi", [True, False], ids=["hvi", "default-class"])
@pytest.mark.parametrize(
    ("ring", "expected"),
    [
        ("closed", ["vsubs_iso0", "vsubs"]),
        ("open", ["vsubs", "vsubs"]),
        ("none", ["vsubs", "vsubs"]),
    ],
    ids=["closed-ring", "open-ring", "no-ring"],
)
def test_sky130_flavoured_nmos_island_needs_closed_nwell_ring(
    tmp_path, ring, expected, hvi
):
    """sky130 gates `dnwell` islands on a closed n-well ring
    (`substrate_isolation_needs_nwell_ring`). An `hvi` NMOS follows the same
    rule as a default-class one (the `default-class` rows): its own island
    body only when the ring is closed, the shared `vsubs` otherwise. `--pdk`
    shows D0 kept its `g5v0d10v5` binding in every case."""
    root = _make_pdk_install(tmp_path, "sky130A")
    path = _write_gds(_sky130_ring_layout(ring, hvi=hvi), tmp_path / "ring.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "ring.spice"),
        pdk_variant="sky130A",
        pdk_root=root,
    )
    assert report["device_counts"] == {"nfet": 2}
    bodies = [_nfet_by_drain(report["devices"], f"D{i}")["nets"]["b"] for i in (0, 1)]
    assert bodies == expected
    cards = {
        next(tok for tok in line.split() if tok.startswith("D")): line
        for line in Path(report["netlist_path"]).read_text().splitlines()
        if line.startswith("X")
    }
    d0_model = "nfet_g5v0d10v5" if hvi else "nfet_01v8"
    assert f"sky130_fd_pr__{d0_model} " in cards["D0"]
    assert "sky130_fd_pr__nfet_01v8 " in cards["D1"]
