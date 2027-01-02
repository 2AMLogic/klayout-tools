"""The reduced SG13G2 fixture of issue #12590: one abstract buffer between an
input ``in`` and an output whose DEF record is ``- out + NET u.out``.

The DEF->GDS merge draws the record name ``out`` on the port's pad, while the
declared set is keyed by the NET name ``u.out``. The gate-level reference
assigns ``out`` from the buffer's net ``u.out``, as synthesis writes it.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

METAL1 = (8, 0)
METAL1_TEXT = (8, 25)
#: KLayout's LEF/DEF reader writes a routed shape's DEF net name here.
NET_NAME_PROPERTY = 1

IN_RECORD = "- in + NET in + DIRECTION INPUT + USE SIGNAL ;"
OUT_RECORD = "- out + NET u.out + DIRECTION OUTPUT + USE SIGNAL ;"
SAME_NAME_OUT_RECORD = "- out + NET out + DIRECTION OUTPUT + USE SIGNAL ;"
EXTRA_RECORD = "- extra + NET u.extra + DIRECTION INPUT + USE SIGNAL ;"

_LIBRARY = ".subckt BUF A Y\n.ends BUF\n"
_REFERENCE = r"""module top(in, out);
  input in;
  output out;
  wire \u.out ;
  BUF b (.A(in), .Y(\u.out ));
  assign out = \u.out ;
endmodule
"""


def write_layout(
    path: Path,
    *,
    out_labels: tuple[str, ...] = ("out",),
    out_property: str | None = None,
    stray_pads: dict[str, int] | None = None,
) -> str:
    """One ``BUF`` in ``top``: ``A`` under the pad labelled ``in`` (which
    carries its DEF net name as a shape property, like a routed net) and
    ``Y`` under the output pad, labelled ``out_labels`` and optionally given
    ``out_property``. ``stray_pads`` adds labelled top-cell pads (label ->
    x in dbu) that touch nothing else."""
    layout = kdb.Layout()
    top, buf = layout.create_cell("top"), layout.create_cell("BUF")
    top.insert(kdb.CellInstArray(buf.cell_index(), kdb.Trans()))
    metal, text = layout.layer(*METAL1), layout.layer(*METAL1_TEXT)

    def pad(cell: kdb.Cell, x: int, labels: tuple[str, ...]) -> kdb.Shape:
        for label in labels:
            cell.shapes(text).insert(kdb.Text(label, kdb.Trans(x, 0)))
        return cell.shapes(metal).insert(kdb.Box(x - 200, -200, x + 200, 200))

    pad(buf, 0, ("A",))
    pad(buf, 2000, ("Y",))
    pad(top, 0, ("in",)).set_property(NET_NAME_PROPERTY, "in")
    out_pad = pad(top, 2000, out_labels)
    if out_property is not None:
        out_pad.set_property(NET_NAME_PROPERTY, out_property)
    for label, x in (stray_pads or {}).items():
        pad(top, x, (label,))
    layout.write(str(path))
    return str(path)


def write_def(path: Path, *records: str) -> str:
    """A DEF holding just a ``PINS`` section of ``records``."""
    body = "\n".join(records)
    path.write_text(
        f"VERSION 5.8 ;\nDESIGN top ;\nPINS {len(records)} ;\n{body}\n"
        "END PINS\nEND DESIGN\n"
    )
    return str(path)


def write_lvs_request(directory: Path, def_name: str = "top.def") -> str:
    """The inline-extraction gate-level request of the issue, beside
    ``top.gds`` and ``def_name`` in ``directory``; anchoring is left at the
    gate-level default."""
    (directory / "lib.spice").write_text(_LIBRARY)
    (directory / "ref.v").write_text(_REFERENCE)
    request = {
        "layout": {
            "file": "top.gds",
            "deck": "sg13g2",
            "top": "top",
            "abstract_cells": ["BUF"],
            "def_net_names": True,
            "def_pins": def_name,
        },
        "reference": {
            "netlist": "ref.v",
            "form": "gate-level-verilog",
            "top": "top",
            "pin_order_files": ["lib.spice"],
        },
    }
    path = directory / "request.json"
    path.write_text(json.dumps(request))
    return str(path)
