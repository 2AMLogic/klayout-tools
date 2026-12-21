"""Fixtures for the `klt lvs --backend batch` tests (issue #10076).

The issue's shape in miniature: a sky130 layout of three abstracted
``mylib__pad`` black boxes, extracted inline and compared against a
``gate-level-verilog`` reference whose pin order comes from a library
tracked beside the design (``reference.pin_order_files``, so no PDK is
involved), with a LEF beside it supplying a LEF-only pin (issue #3749). The
layout is modelled on ``tests/test_lvs_power_domains_extract.py``'s pads.

Three streams share one reference: ``pads`` compares clean, ``pads-swap-y``
has two top-level pin labels exchanged (``status: "mismatch"``, exit 3) and
``pads-cut-vpb2`` has the third pad's body strap cut (``status: "match"``
with ``power_connectivity.status: "mismatch"`` -- a power finding).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import klayout.db as kdb

LEF = """VERSION 5.8 ;
MACRO mylib__pad
  ORIGIN 0.000 0.000 ;
  SIZE 10.000 BY 5.000 ;
  PIN A
    DIRECTION INPUT ;
    PORT
      LAYER li1 ;
        RECT 0.000 0.000 2.000 1.000 ;
    END
  END A
  PIN Y
    DIRECTION OUTPUT ;
    PORT
      LAYER li1 ;
        RECT 0.000 4.000 2.000 5.000 ;
    END
  END Y
  PIN VPWR
    DIRECTION INOUT ;
    PORT
      LAYER li1 ;
        RECT 4.000 0.000 6.000 1.000 ;
    END
  END VPWR
  PIN VPB
    DIRECTION INOUT ;
    PORT
      LAYER li1 ;
        RECT 4.000 4.000 6.000 5.000 ;
    END
  END VPB
  PIN VGND
    DIRECTION INOUT ;
    PORT
      LAYER li1 ;
        RECT 8.000 0.000 10.000 1.000 ;
    END
  END VGND
  PIN B
    DIRECTION INOUT ;
    USE GROUND ;
    PORT
      LAYER nwell ;
        RECT 2.200 2.000 2.800 3.000 ;
    END
  END B
END mylib__pad
END LIBRARY
"""

#: The pin-order library, tracked beside the design.
LIBRARY = ".subckt mylib__pad A Y VPWR VPB VGND\n.ends\n"

REFERENCE = """module top(a0, y0, a1, y1, a2, y2);
  input a0, a1, a2;
  output y0, y1, y2;
  mylib__pad u0 (.A(a0), .Y(y0));
  mylib__pad u1 (.A(a1), .Y(y1));
  mylib__pad u2 (.A(a2), .Y(y2));
endmodule
"""

#: ``(stream, expected exit code)`` of the three streams.
STREAMS = (("pads", 0), ("pads-swap-y", 3), ("pads-cut-vpb2", 0))


def pad_layout(*, swap_y: bool = False, cut_vpb2: bool = False) -> kdb.Layout:
    """The three pads on one ground rail and one ``VPWR`` rail. ``swap_y``
    exchanges the ``y0``/``y1`` top-level labels (a signal mismatch);
    ``cut_vpb2`` removes the third pad's body strap (a power finding)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("mylib__pad")
    top = layout.create_cell("top")
    metal, labels = layout.layer(67, 20), layout.layer(67, 5)
    pads = {
        "A": (0, 0, 2000, 1000),
        "Y": (0, 4000, 2000, 5000),
        "VPWR": (4000, 0, 6000, 1000),
        "VPB": (4000, 4000, 6000, 5000),
        "VGND": (8000, 0, 10000, 1000),
    }
    for pin, (x0, y0, x1, y1) in pads.items():
        cell.shapes(metal).insert(kdb.Box(x0, y0, x1, y1))
        cell.shapes(labels).insert(
            kdb.Text(pin, kdb.Trans((x0 + x1) // 2, (y0 + y1) // 2))
        )
    for x in (0, 20000, 40000):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
    top.shapes(metal).insert(kdb.Box(8500, -1500, 49500, -1300))
    top.shapes(labels).insert(kdb.Text("VGND", kdb.Trans(30000, -1400)))
    top.shapes(metal).insert(kdb.Box(4500, 6000, 45500, 6200))
    top.shapes(labels).insert(kdb.Text("VPWR", kdb.Trans(15000, 6100)))
    for index in range(3):
        x = index * 20000
        top.shapes(metal).insert(kdb.Box(x + 4900, 400, x + 5100, 4600))
        top.shapes(metal).insert(kdb.Box(x + 8900, -1500, x + 9100, 100))
        if not (cut_vpb2 and index == 2):
            top.shapes(metal).insert(kdb.Box(x + 4900, 4900, x + 5100, 6200))
        for pin, y in (("a", 500), ("y", 4500)):
            label = f"{pin}{index}"
            if swap_y and pin == "y" and index < 2:
                label = f"y{1 - index}"
            top.shapes(labels).insert(kdb.Text(label, kdb.Trans(x + 1000, y)))
    return layout


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def request(stream: str = "pads", **extra) -> dict:
    """The request document for ``stream``, relative to the repo root."""
    return {
        "layout": {
            "file": f"layout/{stream}.gds",
            "deck": "sky130",
            "top": "top",
            "abstract_cells": ["mylib__pad*"],
            "abstract_cell_lef": "mylib.lef",
        },
        "reference": {
            "netlist": "ref.v",
            "top": "top",
            "form": "gate-level-verilog",
            "pin_order_files": ["mylib.spice"],
        },
        **extra,
    }


def build_repo(root: Path) -> Path:
    """A committed checkout holding the three streams and their inputs, plus
    one untracked layout (which must stay home)."""
    (root / "layout").mkdir(parents=True)
    for stream, _ in STREAMS:
        pad_layout(
            swap_y=stream == "pads-swap-y", cut_vpb2=stream == "pads-cut-vpb2"
        ).write(str(root / "layout" / f"{stream}.gds"))
    (root / "ref.v").write_text(REFERENCE)
    (root / "mylib.spice").write_text(LIBRARY)
    (root / "mylib.lef").write_text(LEF)
    for stream, _ in STREAMS:
        (root / f"lvs-{stream}.json").write_text(json.dumps(request(stream)))
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "pads")
    (root / "layout" / "scratch.gds").write_bytes(b"untracked")
    (root / "untracked.spice").write_text(LIBRARY)
    return root
