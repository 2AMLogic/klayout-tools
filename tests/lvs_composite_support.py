"""Fixtures for the composite-reference LVS tests (issue #11156).

A sky130 mixed-signal top, extracted inline: two drawn MOSFETs beside four
abstracted ``mylib`` standard cells (two inverters, a tap and a filler).

* ``nfet`` -- gate on the digital output ``dout``, drain ``aout``, source
  ``AGND``; ``AGND`` also holds the substrate tap.
* ``pfet`` -- gate ``bias``, drain ``aout``, source ``VPWR``: a supply the
  analog device and the standard cells share.
* the cells' ground is a separate ``VGND`` rail over the same substrate.

The SPICE top carries the two devices and one ``X`` card for the Verilog
module ``buf2``, which holds the two inverters and the tap/filler.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb

LIBRARY = """\
.subckt mylib__inv_1 A VGND VPB VPWR Y
.ends
.subckt mylib__tap_1 VGND VPWR
.ends
.subckt mylib__fill_1 VGND VPWR
.ends
"""

VERILOG = """\
module buf2(a, y);
  input a;
  output y;
  wire mid;
  mylib__inv_1 u0 (.A(a), .Y(mid));
  mylib__inv_1 u1 (.A(mid), .Y(y));
  mylib__tap_1 t0 ();
  mylib__fill_1 f0 ();
endmodule
"""

NFET = "M1 aout dout AGND AGND nfet L=0.4U W=1U"
PFET = "M2 aout bias VPWR VPWR pfet L=0.4U W=1U"

SPICE = f"""\
.subckt mixed_top din bias aout VPWR VGND AGND
{NFET}
{PFET}
Xdig din dout buf2
.ends
"""

# The same top as an already-extracted netlist, with a supply-only analog block.
PRE_EXTRACTED = """\
.subckt mylib__inv_1 A VGND VPB VPWR Y
.ends
.subckt analog_ls VPWR AGND
.ends
.subckt mixed_top din bias aout VPWR VGND AGND
X0 din VGND VPWR VPWR mid mylib__inv_1
X1 mid VGND VPWR VPWR dout mylib__inv_1
X2 VPWR AGND analog_ls
M1 aout dout AGND AGND nfet L=0.4U W=1U
M2 aout bias VPWR VPWR pfet L=0.4U W=1U
.ends
"""

_LI, _LI_LABEL = (67, 20), (67, 5)
_MCON, _MET1, _MET1_LABEL = (67, 44), (68, 20), (68, 5)
_DIFF, _TAP, _POLY, _LICON = (65, 20), (65, 44), (66, 20), (66, 44)
_NWELL = (64, 20)


class _Draw:
    def __init__(self, layout: kdb.Layout) -> None:
        self.layout = layout

    def box(self, cell, layer, x0, y0, x1, y1) -> None:
        cell.shapes(self.layout.layer(*layer)).insert(kdb.Box(x0, y0, x1, y1))

    def text(self, cell, layer, text, x, y) -> None:
        cell.shapes(self.layout.layer(*layer)).insert(kdb.Text(text, kdb.Trans(x, y)))


def _cells(draw: _Draw) -> dict[str, kdb.Cell]:
    pads = {
        "mylib__inv_1": {
            "A": (0, 0),
            "Y": (0, 4000),
            "VPWR": (3000, 0),
            "VPB": (3000, 4000),
            "VGND": (6000, 0),
        },
        "mylib__tap_1": {"VPWR": (0, 0), "VGND": (3000, 0)},
        "mylib__fill_1": {"VPWR": (0, 0), "VGND": (3000, 0)},
    }
    cells = {}
    for name, pins in pads.items():
        cell = cells[name] = draw.layout.create_cell(name)
        for pin, (x, y) in pins.items():
            draw.box(cell, _LI, x, y, x + 1000, y + 1000)
            draw.text(cell, _LI_LABEL, pin, x + 500, y + 500)
    return cells


def _mosfet(draw: _Draw, top, x: int) -> None:
    """A 1 um x 0.4 um transistor with li pads for S (left), D and G (top)."""
    draw.box(top, _DIFF, x, 0, x + 2000, 1000)
    draw.box(top, _POLY, x + 800, -500, x + 1200, 1800)
    for x0 in (x + 200, x + 1600):
        draw.box(top, _LICON, x0, 400, x0 + 200, 600)
        draw.box(top, _LI, x0 - 100, 300, x0 + 300, 700)
    draw.box(top, _LICON, x + 900, 1400, x + 1100, 1600)
    draw.box(top, _LI, x + 800, 1300, x + 1200, 1700)


def _via(draw: _Draw, top, x: int, y: int) -> None:
    draw.box(top, _MCON, x - 100, y - 100, x + 100, y + 100)
    draw.box(top, _MET1, x - 200, y - 200, x + 200, y + 200)


def mixed_layout(
    *, swap_signal: bool = False, tap_supply_on: str = "VGND"
) -> kdb.Layout:
    """The mixed-signal top. ``swap_signal`` takes the analog nfet's gate from
    the digital midpoint instead of its output, and ``tap_supply_on="AGND"``
    wires the tap cell's ``VGND`` pin to the analog ground."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    draw = _Draw(layout)
    cells = _cells(draw)
    top = layout.create_cell("mixed_top")
    for name, x in (
        ("mylib__inv_1", 0),
        ("mylib__inv_1", 20000),
        ("mylib__tap_1", 40000),
        ("mylib__fill_1", 50000),
    ):
        top.insert(kdb.CellInstArray(cells[name].cell_index(), kdb.Trans(x, 0)))

    # VPWR above, VGND below; each cell pin straps to its rail.
    draw.box(top, _LI, 400, 6000, 83000, 6200)
    draw.text(top, _LI_LABEL, "VPWR", 30000, 6100)
    draw.box(top, _LI, 3400, -1500, 53600, -1300)
    draw.text(top, _LI_LABEL, "VGND", 30000, -1400)
    for x in (0, 20000):
        draw.box(top, _LI, x + 3400, 400, x + 3600, 6200)
        draw.box(top, _LI, x + 6400, -1500, x + 6600, 100)
    for x in (40000, 50000):
        draw.box(top, _LI, x + 400, 900, x + 600, 6200)
        if x == 40000 and tap_supply_on == "AGND":
            # On met1, over the digital rail and across to the analog one.
            _via(draw, top, x + 3500, 500)
            draw.box(top, _MET1, x + 3300, -4200, x + 3700, 500)
            draw.box(top, _MET1, x + 3300, -4200, 70300, -3800)
            draw.box(top, _MET1, 69900, -4200, 70300, -3100)
            _via(draw, top, 70100, -3100)
        else:
            draw.box(top, _LI, x + 3400, -1500, x + 3600, 100)

    # nfet: source to AGND, which also taps the substrate.
    _mosfet(draw, top, 70000)
    draw.box(top, _LI, 70100, -3200, 70500, 400)
    draw.box(top, _LI, 70000, -3200, 74000, -3000)
    draw.box(top, _TAP, 73000, -3400, 73600, -2800)
    draw.box(top, _LICON, 73200, -3200, 73400, -3000)
    draw.text(top, _LI_LABEL, "AGND", 72000, -3100)

    # pfet: in an n-well tied to VPWR, source on the shared rail.
    _mosfet(draw, top, 80000)
    draw.box(top, _NWELL, 79000, -1000, 85000, 3000)
    draw.box(top, _LI, 80100, 400, 80300, 6200)
    draw.box(top, _TAP, 82600, 1000, 83200, 1600)
    draw.box(top, _LICON, 82800, 1200, 83000, 1400)
    draw.box(top, _LI, 82700, 1100, 83000, 6200)

    # Signals on met1, clear of the li rails and straps.
    _via(draw, top, 500, 500)  # din at inv0.A
    draw.text(top, _MET1_LABEL, "din", 500, 500)
    _via(draw, top, 500, 4500)  # inv0.Y
    _via(draw, top, 20500, 500)  # inv1.A
    draw.box(top, _MET1, 300, 4300, 10200, 4700)
    draw.box(top, _MET1, 9800, 300, 10200, 4700)
    draw.box(top, _MET1, 9800, 300, 20700, 700)
    draw.text(top, _MET1_LABEL, "mid", 10000, 2000)
    _via(draw, top, 20500, 4500)  # inv1.Y
    _via(draw, top, 71000, 1500)  # nfet gate
    if swap_signal:
        draw.box(top, _MET1, 9800, 2400, 71200, 2600)
        draw.box(top, _MET1, 70800, 1500, 71200, 2600)
        draw.text(top, _MET1_LABEL, "dout", 20500, 4500)
    else:
        draw.box(top, _MET1, 20300, 4300, 71200, 4700)
        draw.box(top, _MET1, 70800, 1500, 71200, 4700)
        draw.text(top, _MET1_LABEL, "dout", 40000, 4500)

    # aout joins the two drains; bias drives the pfet gate.
    for x in (71700, 81700):
        _via(draw, top, x, 500)
    draw.box(top, _MET1, 71500, -800, 71900, 500)
    draw.box(top, _MET1, 71500, -800, 81900, -600)
    draw.box(top, _MET1, 81500, -800, 81900, 500)
    draw.text(top, _MET1_LABEL, "aout", 76000, -700)
    draw.text(top, _LI_LABEL, "bias", 81000, 1500)
    return layout


def write_inputs(
    root: Path,
    *,
    spice: str = SPICE,
    verilog: str = VERILOG,
    library: str = LIBRARY,
    **layout_options,
) -> dict:
    """Write the layout, the two references and the pin-order library under
    ``root`` and return the request comparing them."""
    root.mkdir(parents=True, exist_ok=True)
    mixed_layout(**layout_options).write(str(root / "mixed.gds"))
    (root / "top.spice").write_text(spice)
    (root / "buf2.v").write_text(verilog)
    (root / "mylib.spice").write_text(library)
    return {
        "layout": {
            "file": str(root / "mixed.gds"),
            "deck": "sky130",
            "top": "mixed_top",
            "abstract_cells": ["mylib__*"],
        },
        "reference": {
            "netlist": str(root / "top.spice"),
            "top": "mixed_top",
            "gate_level_verilog": [str(root / "buf2.v")],
            "pin_order_files": [str(root / "mylib.spice")],
        },
    }
