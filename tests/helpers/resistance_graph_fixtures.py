"""Per-PDK layout builders for deck-resolved per-landing cut resistance
(issue #6917).

Each builder draws one minimal net whose landings exercise a specific
deck-curation state of ``ParasiticsDeck.cuts`` / ``.poly_contact``:

- sky130 mixed contact: a poly->li1 (licon) **and** a li1->met1 (mcon)
  landing in one net, both curated, with the two nominal values unequal;
- sg13g2 two level: one metal0->metal1 landing, curated at 9 ohm (issue
  #9895); :func:`drop_sg13g2_cuts` serves that landing uncurated instead.

Every current-entry patch sits on a strip end face, so each fixture's
terminal-pair resistance is the analytic series sum of its strips' sheet
resistance terms plus the per-cut values, hand-computable from the deck
coefficients (the ``_make_two_level_series_layout`` pattern in
``tests/test_extract.py``).
"""

from __future__ import annotations

import klayout.db as kdb
import pytest


def _draw(top: kdb.Cell, layout: kdb.Layout, layer: int, datatype: int, box):
    top.shapes(layout.layer(layer, datatype)).insert(box)


def _label(top: kdb.Cell, layout: kdb.Layout, layer: int, datatype: int, text, x, y):
    top.shapes(layout.layer(layer, datatype)).insert(kdb.Text(text, kdb.Trans(x, y)))


def make_sky130_mixed_contact_layout() -> kdb.Layout:
    """One sky130 net, poly -licon-> li1 -mcon-> met1 in series (issue #6917).

    Strips (dbu, all y 0..170 = the 0.17 um cut width): poly 0..4000,
    li1 300..4000, met1 300..2000. Cuts: licon 0..170 (poly only: terminal),
    licon 3830..4000 (poly<->li1 landing), mcon 300..470 (li1<->met1
    landing), via 1830..2000 (met1 only: terminal). One cut per landing, so
    the pair resistance is poly 48.2 ohm/sq * 4000/170 + licon + li1
    12.8 ohm/sq * 3700/170 + mcon + met1 0.125 ohm/sq * 1700/170."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw(top, layout, 66, 20, kdb.Box(0, 0, 4000, 170))  # poly.drawing
    _draw(top, layout, 67, 20, kdb.Box(300, 0, 4000, 170))  # li1.drawing
    _draw(top, layout, 68, 20, kdb.Box(300, 0, 2000, 170))  # met1.drawing
    _draw(top, layout, 66, 44, kdb.Box(0, 0, 170, 170))  # licon: poly terminal
    _draw(top, layout, 66, 44, kdb.Box(3830, 0, 4000, 170))  # licon landing
    _draw(top, layout, 67, 44, kdb.Box(300, 0, 470, 170))  # mcon landing
    _draw(top, layout, 68, 44, kdb.Box(1830, 0, 2000, 170))  # via: met1 terminal
    _label(top, layout, 67, 5, "VB", 1000, 85)
    return layout


def make_sg13g2_two_level_layout() -> kdb.Layout:
    """One sg13g2 net: a Metal1 strip joined to a Metal2 strip by a single
    Via1, terminals via a Cont cut that touches only Metal1 and a Via2 cut
    that touches only Metal2. The metal0->metal1 landing takes the deck's
    9 ohm Via1 row; the Cont touches no poly or active, so it is a terminal
    and never a landing."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw(top, layout, 8, 0, kdb.Box(0, 0, 4000, 300))  # Metal1.drawing
    _draw(top, layout, 10, 0, kdb.Box(2000, 0, 4000, 300))  # Metal2.drawing
    _draw(top, layout, 6, 0, kdb.Box(0, 0, 300, 300))  # Cont: Metal1 terminal
    _draw(top, layout, 19, 0, kdb.Box(3700, 0, 4000, 300))  # Via1 landing
    _draw(top, layout, 29, 0, kdb.Box(2000, 0, 2300, 300))  # Via2: Metal2 term.
    _label(top, layout, 8, 25, "N", 1000, 150)
    return layout


def drop_sg13g2_cuts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve ``klt extract`` the real sg13g2 deck without its ``cuts``.

    Issue #9895 curates every landing the graph models on sg13g2, so a test
    keeps the two-level fixture's metal0->metal1 landing uncurated on purpose
    this way: ``via_resistance_unknown`` and the legacy scalar."""
    from dataclasses import replace

    from klayout_tools import extract

    deck = replace(extract.get_parasitics_deck("sg13g2"), cuts=())
    monkeypatch.setattr(extract, "get_parasitics_deck", lambda name: deck)


def make_sky130_trunk_stub_layout(
    extra_unattached_terminal: bool = False,
) -> kdb.Layout:
    """The multi-terminal fixture of issue #6899: one sky130 net ``NT`` -- a
    10 um x 0.7 um li1 trunk carrying two current-carrying resistor heads
    (``R1``/``R2`` at the ends) and three dead stub heads (``S1``..``S3``)
    in between, each head a poly resistor hanging below the trunk.

    Every head is the canonical contacted-resistor shape: a poly bar
    overlapped by one licon that also sits inside the trunk (a proper
    poly<->li1 landing, not a terminal), a res marker over the bar's middle
    (the device body), and a far licon + labelled li1 island on its own net.
    Net ``NT`` therefore extracts with five device terminals, one per head,
    and its resistance graph solves ``ok`` with the five matching
    ``device@`` terminals -- the dead stubs contribute arms the reduced
    terminal network keeps out of the R1-R2 current path, while the legacy
    series sum charges them in full.

    ``extra_unattached_terminal`` adds one licon box inside the trunk that
    touches li1 only (no poly under it): a sixth ``via@`` graph terminal
    with no device behind it, so the one-to-one device-terminal mapping
    fails and the net must report ``terminal_mismatch`` and keep the star."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    li1, li1_lbl = (67, 20), (67, 5)
    poly, marker, licon = (66, 20), (66, 13), (66, 44)
    draw(*li1, kdb.Box(1000, 2000, 11000, 2700))
    label(*li1_lbl, "NT", 6000, 2350)
    for x, name in (
        (1500, "R1"),
        (10500, "R2"),
        (4000, "S1"),
        (6000, "S2"),
        (8000, "S3"),
    ):
        draw(*poly, kdb.Box(x - 100, 1000, x + 100, 2370))
        draw(*marker, kdb.Box(x - 100, 1200, x + 100, 1800))
        draw(*licon, kdb.Box(x - 85, 2200, x + 85, 2370))
        draw(*licon, kdb.Box(x - 85, 1000, x + 85, 1170))
        draw(*li1, kdb.Box(x - 400, 1000, x + 400, 1600))
        label(*li1_lbl, name, x, 1300)
    if extra_unattached_terminal:
        draw(*licon, kdb.Box(2915, 2200, 3085, 2370))
    return layout
