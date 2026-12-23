#!/usr/bin/env python3
"""Generate the `klt pex --digital-in-place` worked example (issue #10244).

The gap this closes: for a `mixed-signal` block, T1 item 7's analog claim is
"post-layout re-verified with the digital block in place" -- the analog
partition's spec suite re-run on parasitics extracted with the routed
digital partition placed, while the digital logic switches. Before #10244 no
`klt` verb produced that evidence, so a manifest could only declare the
shortfall as a gap (#9559). This directory is the copy-paste starting point
for the coupled run, and `tests/test_pex_digital_in_place_example.py` runs it.

What gets written -- every file is an *input*; nothing simulated is
committed, so nothing here can drift from what `klt` emits:

- `mixed-signal.gds` -- one stream, one top `MIXED_TOP`, two placed cells:
  `INV`, a sky130 inverter (one NMOS, one PMOS, both bodies tied to their
  rail in metal), and `ANALOG_R`, a poly resistor. A top-level `li1` wire
  drives the resistor from the inverter's output, so the digital cell's
  switching reaches the analog cell through real interconnect. The layout
  draws no crossover, and the resistor has no `VPWR`/`VGND` terminal, so the
  extracted netlist has no inter-block coupling capacitor and no shared
  supply path (`digital_in_place.boundary_paths`). Enough geometry for a
  real `--parasitics` extraction against the built-in `sky130` deck; **not**
  a manufacturable block, and not a substitute for one.
- `schematic.spice` -- the schematic DUT every testbench `.include`s: the
  enclosing top's own devices, declaring the pins the extracted
  `.SUBCKT MIXED_TOP` declares (`--pins A,VPWR,VGND,VOUT` fixes the set).
- `testbench.spice` -- the analog suite: generic level=1 MOS models (no PDK
  install needed), DC supplies, and `Vsw`, a `PULSE` source on the
  inverter's input -- the declared switching source.
- `pex.request.json` -- the `klt sim` request: one corner, two spec rows on
  the analog output (`vout_avg`, `vout_delay`).
- `manifest.json` -- a `mixed-signal` block manifest whose analog item 7
  cites the coupled report with `require_digital_in_place: true` and names
  the digital cell it expects, `digital_in_place_cell: "INV"` (issue
  #10301): `ANALOG_R` is placed under the top too, so a run declaring it
  would otherwise grade the same.

No PDK required, no ngspice required to *generate*; running the example
(README.md) needs ngspice, which CI installs.
"""

from __future__ import annotations

import json
import os

import klayout.db as kdb

_DIR = os.path.dirname(os.path.abspath(__file__))

#: The pins of the enclosing top, in the order `--pins` declares them -- the
#: order the extracted `.SUBCKT MIXED_TOP` header then carries, so the
#: schematic DUT below can declare the same list and `pin_order_mismatch`
#: stays `null`.
PINS = ("A", "VPWR", "VGND", "VOUT")

#: Sheet resistance of `res_generic_po` on the sky130 deck (ohms/square);
#: the resistor below is six 1 um squares, so `R = 289.2` -- the value the
#: schematic DUT's `R1` card carries too.
_RES_SQUARES = 6.0
_RES_SHEET_RHO = 48.2


def _draw(layout, cell, layer, datatype, box):
    cell.shapes(layout.layer(layer, datatype)).insert(box)


def _label(layout, cell, layer, datatype, text, x, y):
    cell.shapes(layout.layer(layer, datatype)).insert(kdb.Text(text, kdb.Trans(x, y)))


def _inverter(layout: kdb.Layout) -> kdb.Cell:
    """`INV`: one NMOS (active outside nwell) and one PMOS (inside nwell)
    sharing a poly gate, contacted up to `li1`; every net labelled on
    `li1.pin`. The two drain pads are strapped into one `Y` net and each
    body is tied to its rail in metal, so the extraction reports both bodies
    biased (`body_bias.status: "biased"`)."""
    cell = layout.create_cell("INV")

    def draw(layer, datatype, box):
        _draw(layout, cell, layer, datatype, box)

    def label(text, x, y):
        _label(layout, cell, 67, 5, text, x, y)

    # 65/20 diff, 64/20 nwell, 66/20 poly, 66/44 licon1, 67/20 li1, 67/5 li1 label.
    draw(65, 20, kdb.Box(0, 0, 2000, 1000))  # NMOS active
    draw(65, 20, kdb.Box(0, 2000, 2000, 3000))  # PMOS active
    draw(64, 20, kdb.Box(-500, 1500, 2500, 3500))  # nwell
    draw(66, 20, kdb.Box(800, -200, 1200, 3200))  # shared poly gate
    for y0 in (0, 2000):
        draw(66, 44, kdb.Box(100, y0 + 300, 300, y0 + 700))
        draw(66, 44, kdb.Box(1700, y0 + 300, 1900, y0 + 700))
        draw(67, 20, kdb.Box(0, y0 + 200, 400, y0 + 800))
        draw(67, 20, kdb.Box(1600, y0 + 200, 2000, y0 + 800))
    draw(66, 44, kdb.Box(900, 1400, 1100, 1600))  # gate contact
    draw(67, 20, kdb.Box(850, 1350, 1150, 1650))
    draw(67, 20, kdb.Box(1600, 200, 2000, 2800))  # Y strap: both drains
    label("A", 1000, 1500)
    label("Y", 1800, 500)
    # nwell tap wired to the VPWR pad: the PMOS body is biased.
    draw(65, 44, kdb.Box(-400, 2400, -200, 2600))
    draw(66, 44, kdb.Box(-380, 2450, -220, 2550))
    draw(67, 20, kdb.Box(-450, 2400, 400, 2600))
    label("VPWR", 200, 2500)
    # substrate tap below the NMOS wired to the VGND pad: the NMOS body too.
    draw(65, 44, kdb.Box(-400, -800, -200, -200))
    draw(66, 44, kdb.Box(-380, -650, -220, -550))
    draw(67, 20, kdb.Box(-450, -700, -150, 800))
    draw(67, 20, kdb.Box(-450, 600, 400, 800))
    label("VGND", 200, 500)
    return cell


def _resistor(layout: kdb.Layout) -> kdb.Cell:
    """`ANALOG_R`: a poly resistor with a contacted head at each end. The
    left head carries no label -- the top-level wire gives it the inverter
    output's name -- and the right head is the analog output `VOUT`."""
    cell = layout.create_cell("ANALOG_R")

    def draw(layer, datatype, box):
        _draw(layout, cell, layer, datatype, box)

    draw(66, 20, kdb.Box(0, 0, 12000, 1000))  # poly
    draw(66, 13, kdb.Box(3000, 0, 9000, 1000))  # poly.res marker
    for x in (1500, 10500):
        draw(66, 44, kdb.Box(x - 100, 400, x + 100, 600))  # licon1
        draw(67, 20, kdb.Box(x - 400, 200, x + 400, 800))  # li1
    _label(layout, cell, 67, 5, "VOUT", 10500, 500)
    return cell


def build_layout() -> kdb.Layout:
    """`MIXED_TOP` with `INV` at the origin and `ANALOG_R` 6 um to its
    right, joined by one `li1` wire from the inverter's `Y` pad to the
    resistor's left head."""
    layout = kdb.Layout()
    inv = _inverter(layout)
    res = _resistor(layout)
    top = layout.create_cell("MIXED_TOP")
    top.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(res.cell_index(), kdb.Trans(6000, 0)))
    _draw(layout, top, 67, 20, kdb.Box(1600, 200, 7900, 800))
    return layout


SCHEMATIC = """\
* Schematic DUT for the digital-in-place example (issue #10244): the
* enclosing top's own devices, declaring the pins the extracted
* `.SUBCKT MIXED_TOP` carries. `klt pex` swaps exactly the testbench's one
* `.include` line for the extracted netlist on the extracted leg; the
* schematic leg runs this file, switching source and all.
.SUBCKT MIXED_TOP A VPWR VGND VOUT
M1 Y A VGND VGND nfet L=0.4U W=1U
M2 Y A VPWR VPWR pfet L=0.4U W=1U
R1 Y VOUT {res_ohm:g} res_generic_po L={squares:g}U W=1U
.ENDS MIXED_TOP
"""

TESTBENCH = """\
* klt pex testbench for the digital-in-place example (issue #10244): an
* analog RC (R1 into VOUT) driven by a digital inverter whose input
* switches. Both cells are placed under MIXED_TOP, so the one `.include`
* below is the schematic DUT and nothing else.
.model nfet nmos level=1 kp=1.5e-4 vto=0.5
.model pfet pmos level=1 kp=1.5e-4 vto=-0.5
.model res_generic_po r
.options rshunt=1e12
.include "schematic.spice"
Vpwr VPWR 0 DC 1.8
Vgnd VGND 0 DC 0
Vsw A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)
Xdut A VPWR VGND VOUT MIXED_TOP
"""

REQUEST = {
    "netlist": "testbench.spice",
    "engine": "ngspice",
    "analysis": {"kind": "tran", "args": "0.05n 200n"},
    "measurements": [
        {
            "name": "vout_avg",
            "spice": ".meas tran vout_avg AVG v(VOUT) FROM=82n TO=162n",
            "unit": "V",
            "limits": {"min": 0.8, "max": 1.0},
        },
        {
            "name": "vout_delay",
            "spice": (
                ".meas tran vout_delay TRIG v(A) VAL=0.9 RISE=2 "
                "TARG v(VOUT) VAL=0.45 FALL=2"
            ),
            "unit": "s",
            "limits": {"max": 2e-9},
        },
    ],
    "options": {"timeout_s": 60, "keep_artifacts": False},
}

MANIFEST = {
    "block": "example-mixed-signal",
    "kind": "mixed-signal",
    "partition_boundary": {
        "analog": "ANALOG_R: poly resistor R1 on nets Y and VOUT",
        "digital": "INV: inverter M1/M2 on nets A, Y, VPWR and VGND",
    },
    "evidence": {
        "7.analog": {
            "file": "examples/signoff/digital-in-place/pex.json",
            "require_digital_in_place": True,
            "digital_in_place_cell": "INV",
        }
    },
}


def _write_text(name: str, text: str) -> None:
    path = os.path.join(_DIR, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"wrote {path}")


def _write_json(name: str, doc: object) -> None:
    _write_text(name, json.dumps(doc, indent=2) + "\n")


def _write_gds(name: str) -> None:
    """Write the layout with GDS timestamps suppressed, so regeneration is
    byte-identical and the stream's content hash is stable."""
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    path = os.path.join(_DIR, name)
    build_layout().write(path, options)
    print(f"wrote {path}")


def main() -> None:
    _write_gds("mixed-signal.gds")
    _write_text(
        "schematic.spice",
        SCHEMATIC.format(res_ohm=_RES_SQUARES * _RES_SHEET_RHO, squares=_RES_SQUARES),
    )
    _write_text("testbench.spice", TESTBENCH)
    _write_json("pex.request.json", REQUEST)
    _write_json("manifest.json", MANIFEST)


if __name__ == "__main__":
    main()
