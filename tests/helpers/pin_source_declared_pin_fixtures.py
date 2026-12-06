"""Synthetic layouts for declared-pin identity under ``pin_source_cells``
(issue #8807).

Two disconnected sky130 NMOS gates, each in its own device cell (``sub_a`` at
x=0, ``sub_b`` at x=5000), with every drawn label placed explicitly so a test
controls *which cell* each label lives in:

- **internal** labels sit inside the device cell itself -- the stand-in for a
  non-abstracted child block's own pin label, which is never a top-level pin
  source;
- **boundary** labels sit in separate label-only cells (``boundary`` by
  default), instanced at the origin over the gate pads -- the cells a caller
  names in ``pin_source_cells``.

The geometry mirrors ``_make_nmos_device_cell`` in ``tests/test_extract.py``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import klayout.db as kdb

#: ``li1.pin`` -- the label layer the sky130 deck reads net names from.
_LABEL_LAYER = (67, 5)

#: Where each gate's li1 pad sits (x offset of its device cell).
_GATE_X0 = {"a": 0, "b": 5000}

#: ``(cell, text, gate)`` -- the issue's scenario: ``VDD`` at gate A and
#: ``VDD_SUB_B`` at gate B, both drawn in the ``boundary`` cell.
DEFAULT_BOUNDARY_LABELS: tuple[tuple[str, str, str], ...] = (
    ("boundary", "VDD", "a"),
    ("boundary", "VDD_SUB_B", "b"),
)

#: Both device cells label their own gate ``VDD`` internally.
DEFAULT_INTERNAL_LABELS: Mapping[str, Sequence[str]] = {"a": ("VDD",), "b": ("VDD",)}


def _draw_nmos(cell: kdb.Cell, layout: kdb.Layout, x0: int) -> None:
    def draw(layer: int, datatype: int, box: kdb.Box) -> None:
        cell.shapes(layout.layer(layer, datatype)).insert(box)

    draw(65, 20, kdb.Box(x0, 0, x0 + 2000, 1000))  # diff.drawing (nmos active)
    draw(66, 20, kdb.Box(x0 + 800, -200, x0 + 1200, 1200))  # poly.drawing (gate)
    draw(66, 44, kdb.Box(x0 + 100, 300, x0 + 300, 700))  # licon1 (S)
    draw(66, 44, kdb.Box(x0 + 1700, 300, x0 + 1900, 700))  # licon1 (D)
    draw(67, 20, kdb.Box(x0 + 0, 200, x0 + 400, 800))  # li1 (S)
    draw(67, 20, kdb.Box(x0 + 1600, 200, x0 + 2000, 800))  # li1 (D)
    draw(66, 44, kdb.Box(x0 + 900, 900, x0 + 1100, 1100))  # licon1 (gate contact)
    draw(67, 20, kdb.Box(x0 + 850, 850, x0 + 1150, 1150))  # li1 (gate pad)


def make_pin_source_declared_pin_layout(
    boundary_labels: Sequence[tuple[str, str, str]] = DEFAULT_BOUNDARY_LABELS,
    internal_labels: Mapping[str, Sequence[str]] = DEFAULT_INTERNAL_LABELS,
) -> kdb.Layout:
    """The two-gate layout described in this module's docstring.

    ``boundary_labels`` is ``(cell_name, text, gate)`` triples (``gate`` is
    ``"a"`` or ``"b"``); ``internal_labels`` maps each gate to the texts drawn
    inside its device cell. Labels on one gate are nudged 10 dbu apart along
    the pad so none share a position.
    """
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    label_layer = layout.layer(*_LABEL_LAYER)

    for gate, name in (("a", "sub_a"), ("b", "sub_b")):
        x0 = _GATE_X0[gate]
        device = layout.create_cell(name)
        _draw_nmos(device, layout, x0)
        for nudge, text in enumerate(internal_labels.get(gate, ())):
            device.shapes(label_layer).insert(
                kdb.Text(text, kdb.Trans(x0 + 1000 + 10 * nudge, 1000))
            )
        top.insert(kdb.CellInstArray(device.cell_index(), kdb.Trans(0, 0)))

    placed: dict[str, kdb.Cell] = {}
    drawn_on_gate: dict[tuple[str, str], int] = {}
    for cell_name, text, gate in boundary_labels:
        if cell_name not in placed:
            placed[cell_name] = layout.create_cell(cell_name)
            top.insert(
                kdb.CellInstArray(placed[cell_name].cell_index(), kdb.Trans(0, 0))
            )
        slot = drawn_on_gate.get((cell_name, gate), 0)
        drawn_on_gate[(cell_name, gate)] = slot + 1
        # Offset past the internal labels so no two texts share a position.
        x = _GATE_X0[gate] + 1000 + 100 + 10 * slot
        placed[cell_name].shapes(label_layer).insert(kdb.Text(text, kdb.Trans(x, 1000)))
    return layout
