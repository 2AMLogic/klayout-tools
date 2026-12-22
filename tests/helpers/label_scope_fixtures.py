"""Synthetic sky130 buffer for the label-scope tests (issue #9298).

The sky130 analogue of the SG13G2 ``buf2`` the issue reports: a child ``INV``
cell carrying its own pin labels (``A``, ``Y``, ``VPWR``, ``VGND`` on
``li1.pin`` 67/5 and ``VPB`` on ``nwell.text`` 64/5), instanced twice into a
``BUF`` top cell that wires ``inv1.Y`` to ``inv2.A`` on li1, straps both
supply pads to a rail, and labels its own interface (``A``, ``Y``, ``VPWR``,
``VGND``) directly in the top cell.

Extraction is flat, so under the default recursive label policy the child
labels leak into the parent's naming: the net between the two child pins
reads ``A|Y`` (child ``Y`` of ``inv1`` joined with child ``A`` of ``inv2``)
and is promoted to a top-level pin, ``VPB`` lands on two separate wells, and
``A``/``Y`` each name two nets. ``label_scope="top"`` names nets from the
top cell's own labels only, which is exactly what the child-text-stripped
control (``child_labels=False``) extracts.

An optional ``CHIP`` cell instantiates ``BUF`` once and draws a single label
of its own, for the explicit-top-selection case: with ``CHIP`` as the top
cell, ``BUF``'s labels are themselves below the top.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb

#: ``li1.pin`` -- the label layer the sky130 deck reads net names from.
LI1_PIN = (67, 5)

#: ``nwell.text`` -- the sky130 deck's well label layer.
NWELL_TEXT = (64, 5)

#: A li1 purpose no sky130 deck reads by default; stands in for a `.text`
#: purpose a request selects with ``label_layers={"metal0": ...}``.
LI1_ALT_TEXT = (67, 80)

#: Where the top cell draws its four interface labels, as ``(text, x, y)``.
_TOP_LABELS = (
    ("A", 1000, 1500),
    ("Y", 7800, 2500),
    ("VPWR", 1000, 3900),
    ("VGND", 1000, -500),
)

#: Where the inverter cell draws its own pin labels, as ``(text, x, y)``.
_CHILD_LABELS = (
    ("A", 1000, 1500),
    ("Y", 1800, 500),
    ("Y", 1800, 2500),
    ("VPWR", 200, 2500),
    ("VGND", 200, 500),
)

#: The two inverters' x offsets under ``BUF``.
_INV_X = (0, 6000)

BUF2_FLAT_REFERENCE = """
.subckt buf2 A Y VPWR VGND vsubs
M1 n A VGND vsubs nfet W=1U L=0.4U
M2 Y n VGND vsubs nfet W=1U L=0.4U
M3 n A VPWR nw1 pfet W=1U L=0.4U
M4 Y n VPWR nw2 pfet W=1U L=0.4U
.ends
"""

#: The same buffer with the inverter kept as its own ``.SUBCKT``, for
#: ``options.flatten_reference``.
BUF2_HIER_REFERENCE = """
.subckt inv A Y VPWR VGND vsubs NW
M1 Y A VGND vsubs nfet W=1U L=0.4U
M2 Y A VPWR NW pfet W=1U L=0.4U
.ends
.subckt buf2 A Y VPWR VGND vsubs
X1 A n VPWR VGND vsubs nw1 inv
X2 n Y VPWR VGND vsubs nw2 inv
.ends
"""


def _draw_inverter(layout: kdb.Layout, inv: kdb.Cell) -> None:
    """One NMOS and one PMOS sharing a poly gate bar, contacted up to li1,
    with the drains tied on li1 and an n-well tie -- the sky130 inverter
    ``tests/test_extract.py``'s ``_make_inverter_layout`` draws."""
    boxes = (
        (65, 20, kdb.Box(0, 0, 2000, 1000)),  # diff (nmos active)
        (65, 20, kdb.Box(0, 2000, 2000, 3000)),  # diff (pmos active)
        (64, 20, kdb.Box(-500, 1500, 2500, 3500)),  # nwell
        (66, 20, kdb.Box(800, -200, 1200, 3200)),  # poly (shared gate bar)
        (67, 20, kdb.Box(1700, 200, 1900, 2800)),  # li1 tying both drains
        (66, 44, kdb.Box(900, 1400, 1100, 1600)),  # gate licon
        (67, 20, kdb.Box(850, 1350, 1150, 1650)),  # gate li1
        (65, 44, kdb.Box(-400, 2400, -200, 2600)),  # tap (nwell tie)
        (66, 44, kdb.Box(-380, 2450, -220, 2550)),  # licon over the tie
        (67, 20, kdb.Box(-450, 2400, -150, 2600)),  # li1 over the tie
    )
    for y0 in (0, 2000):  # nmos source/drain, then pmos source/drain
        boxes += (
            (66, 44, kdb.Box(100, y0 + 300, 300, y0 + 700)),  # licon (S)
            (66, 44, kdb.Box(1700, y0 + 300, 1900, y0 + 700)),  # licon (D)
            (67, 20, kdb.Box(0, y0 + 200, 400, y0 + 800)),  # li1 (S)
            (67, 20, kdb.Box(1600, y0 + 200, 2000, y0 + 800)),  # li1 (D)
        )
    for layer, datatype, box in boxes:
        inv.shapes(layout.layer(layer, datatype)).insert(box)


def _draw_inverter_labels(
    layout: kdb.Layout,
    inv: kdb.Cell,
    layers: tuple[tuple[int, int], ...],
    extra: tuple[tuple[str, int, int], ...],
) -> None:
    """The inverter's own pin labels on every li1 purpose in ``layers`` (the
    five ports, plus ``extra``), and ``VPB`` on the well."""
    for layer in layers:
        for text, x, y in (*_CHILD_LABELS, *extra):
            inv.shapes(layout.layer(*layer)).insert(kdb.Text(text, kdb.Trans(x, y)))
    inv.shapes(layout.layer(*NWELL_TEXT)).insert(kdb.Text("VPB", kdb.Trans(-300, 2500)))


def _draw_buffer(layout: kdb.Layout, buf: kdb.Cell) -> kdb.Cell:
    """Two inverter instances under ``buf``, ``inv1.Y`` wired to ``inv2.A``,
    and both supply pads strapped to a rail; returns the inverter cell."""
    inv = layout.create_cell("INV")
    for x in _INV_X:
        buf.insert(kdb.CellInstArray(inv.cell_index(), kdb.Trans(x, 0)))
    for box in (
        kdb.Box(1700, 1400, 6900, 1600),  # inv1.Y -> inv2.A
        kdb.Box(100, -600, 300, 200),  # VGND drop, inv1
        kdb.Box(6100, -600, 6300, 200),  # VGND drop, inv2
        kdb.Box(100, -600, 6300, -400),  # VGND rail
        kdb.Box(100, 2800, 300, 4000),  # VPWR rise, inv1
        kdb.Box(6100, 2800, 6300, 4000),  # VPWR rise, inv2
        kdb.Box(100, 3800, 6300, 4000),  # VPWR rail
    ):
        buf.shapes(layout.layer(67, 20)).insert(box)
    return inv


def make_buf_layout(
    *,
    child_labels: bool = True,
    top_labels: bool = True,
    extra_child_labels: tuple[tuple[str, int, int], ...] = (),
    extra_top_labels: tuple[tuple[str, int, int], ...] = (),
    top_label_layer: tuple[int, int] = LI1_PIN,
    child_label_layers: tuple[tuple[int, int], ...] = (LI1_PIN,),
    chip_cell: bool = False,
) -> kdb.Layout:
    """The buffer described in the module docstring.

    ``child_labels=False`` is the child-text-stripped control; the two
    ``extra_*_labels`` tuples add ``(text, x, y)`` li1 labels to the inverter
    cell / the top cell. ``top_label_layer``/``child_label_layers`` move the
    li1 pin labels to other GDS purposes (the well label stays on
    ``nwell.text``). ``chip_cell=True`` wraps ``BUF`` in a ``CHIP`` cell that
    draws one more label on the ``A`` net.
    """
    layout = kdb.Layout()
    buf = layout.create_cell("BUF")
    inv = _draw_buffer(layout, buf)
    _draw_inverter(layout, inv)
    if child_labels:
        _draw_inverter_labels(layout, inv, child_label_layers, extra_child_labels)
    if top_labels:
        for text, x, y in (*_TOP_LABELS, *extra_top_labels):
            buf.shapes(layout.layer(*top_label_layer)).insert(
                kdb.Text(text, kdb.Trans(x, y))
            )

    if chip_cell:
        chip = layout.create_cell("CHIP")
        chip.insert(kdb.CellInstArray(buf.cell_index(), kdb.Trans()))
        # On inv1's gate li1 pad (x 850..1150, y 1350..1650), which also
        # carries BUF's own `A` label and the child's `A` label.
        chip.shapes(layout.layer(*top_label_layer)).insert(
            kdb.Text("CHIPA", kdb.Trans(1100, 1550))
        )
    return layout


def write_buf_gds(path: Path, **kwargs) -> str:
    """``make_buf_layout(**kwargs)`` written to ``path``; returns the path."""
    make_buf_layout(**kwargs).write(str(path))
    return str(path)


def buf_pin_names(report: dict) -> list[str]:
    """``nets[]`` names of the report's promoted pins, sorted."""
    return sorted(net["name"] for net in report["nets"] if net["pin"])
