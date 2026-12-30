"""The interchangeable-pair fixture of ``tests/test_lvs_runset_pin_anchors*.py``
(issue #11984): two identical NFETs with a common source ``S`` and body ``B``,
each with its own drain (``D1``/``D2``) and gate (``G1``/``G2``) label, against
a reference that says ``D1`` is driven by ``G1`` and ``D2`` by ``G2``.

The ``swap`` layout exchanges the two gate texts. Its extracted netlist is the
intact one with the two gate nets' wiring exchanged, so a compare that pairs
nets by topology alone matches it -- with layout ``G2`` paired with reference
``G1`` and vice versa -- unless the top-level pins are held to their names.
Whether a stock ``compare`` false-matches depends on the order of the nets in
the extracted netlist (the issue's correction); this deck, metal and contact
layers read first, is one that does, which the real-binary module asserts
before anything else.

Shared by the hermetic modules and the real-binary module so none carries a
copy of another's preamble.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

#: The issue's deck: a ``mos4`` NFET extractor over active and poly, contacted
#: through ``cont`` to ``met``, labels read on ``met`` and on layer 7 for the
#: body, top-level pins made from the named nets, and the stock ``compare``.
DECK = """source($input, $top)
report_lvs($report)
schematic($schematic)
met=input(3,0)
cont=input(4,0)
act=input(1,0); poly=input(2,0)
lbl=labels(5,0); sub=input(6,0)
gate=act&poly; sd=act-poly; body=sub-act
extract_devices(mos4("NFET"), {"SD"=>sd,"G"=>gate,"tS"=>sd,"tD"=>sd,
  "tG"=>poly,"W"=>sub})
connect(sd,cont)
connect(poly,cont)
connect(cont,met)
connect(met,lbl)
connect(sub,labels(7,0))
netlist
netlist.make_top_level_pins
compare
"""

#: The same deck without ``netlist.make_top_level_pins``: the layout top
#: carries no pin, so there is no pin name to anchor.
DECK_NO_PINS = DECK.replace("netlist.make_top_level_pins\n", "")

REFERENCE = """.subckt TOP D1 G1 D2 G2 S B
M1 D1 G1 S B NFET L=0.5U W=1U
M2 D2 G2 S B NFET L=0.5U W=1U
.ends
"""

ANCHOR = {"anchor_top_level_pins": True}

#: The wrapper's record for one anchored run of the fake runset: pins bound in
#: two circuits, one declared on both sides that the wrapper could not bind.
RECORD = {
    "anchored": [["TOP", "G2"], ["TOP", "G1"], ["LEAF", "A"]],
    "unbound": [["TOP", "VDD", "ambiguous_pin_name"]],
}

#: ``case`` -> the two gate texts. ``intact``: ``G1`` drives ``D1``. ``swap``:
#: exchanged, the layout the reference disagrees with. ``case_swap``: the two
#: gates spelled ``G1`` and ``g1`` -- two layout pins one upper-cased name, so
#: the name is ambiguous and an anchored run must say it did not bind it.
GATES = {
    "intact": ("G1", "G2"),
    "swap": ("G2", "G1"),
    "case_swap": ("G1", "g1"),
}

#: The six top-level pins the two sides share, upper-cased and sorted: what
#: an anchored run of this fixture binds.
PINS = ["B", "D1", "D2", "G1", "G2", "S"]


def layout(path: Path, gate_labels: tuple[str, str] = GATES["intact"]) -> None:
    """Write the two-NFET layout with ``gate_labels`` on the two gates."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")
    act, poly, met, cont, lbl, sub = (ly.layer(i, 0) for i in (1, 2, 3, 4, 5, 6))

    def box(layer: int, a: int, b: int, c: int, d: int) -> None:
        top.shapes(layer).insert(kdb.Box(a, b, c, d))

    def text(name: str, x: int, y: int) -> None:
        top.shapes(lbl).insert(kdb.Text(name, kdb.Trans(x, y)))

    for x, gate, drain in ((0, gate_labels[0], "D1"), (5000, gate_labels[1], "D2")):
        box(act, x, 0, x + 3000, 1000)
        box(poly, x + 1250, -500, x + 1750, 2000)
        for x0, name in ((x + 200, "S"), (x + 2400, drain)):
            box(cont, x0, 300, x0 + 400, 700)
            box(met, x0, 300, x0 + 400, 700)
            text(name, x0 + 200, 500)
        box(cont, x + 1300, 1400, x + 1700, 1800)
        box(met, x + 1300, 1400, x + 1700, 1800)
        text(gate, x + 1500, 1600)
    # The common source strap.
    box(met, 200, -2000, 5600, -1600)
    box(met, 200, -2000, 600, 700)
    box(met, 5200, -2000, 5600, 700)
    box(sub, -500, -3000, 9000, 3000)
    top.shapes(ly.layer(7, 0)).insert(kdb.Text("B", kdb.Trans(-200, -2800)))
    ly.write(str(path))


def request(tmp_path: Path, case: str = "intact", **extra) -> dict:
    """A ``klayout-runset`` request for ``case`` (a :data:`GATES` key), with
    ``extra`` merged in (``options``, ``hints``)."""
    gds = tmp_path / f"{case}.gds"
    layout(gds, GATES[case])
    return {
        "engine": "klayout-runset",
        "deck_file": str(tmp_path / "pair.lvs"),
        "layout": {"file": str(gds), "top": "TOP"},
        "reference": {"netlist": str(tmp_path / "pair.spice")},
        **extra,
    }


def write_inputs(tmp_path: Path, deck: str = DECK) -> None:
    """Write ``deck`` and the reference the requests of :func:`request` name."""
    (tmp_path / "pair.lvs").write_text(deck)
    (tmp_path / "pair.spice").write_text(REFERENCE)


needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)
