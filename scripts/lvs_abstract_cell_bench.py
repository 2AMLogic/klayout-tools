#!/usr/bin/env python3
"""Time KLayout's NetlistComparer on an abstracted-cell block (issue #11647).

Builds a flat top circuit of N pin-only stub instances drawn from five cell
types, wired like a standard-cell block: every cell's inputs are driven by an
earlier instance's output or a top-level pin, and every cell sits on
``VPWR``/``VGND``. The layout side carries anonymous internal nets (``$n<i>``,
as extraction produces them), the reference side names them -- the shape
``klt lvs`` hands the comparer after ``layout.abstract_cells`` against a
``gate-level-verilog`` reference. One ``NetlistComparer.compare()`` call, the
same one ``klt lvs --engine klayout`` makes.

The call holds the interpreter lock for its whole run, so a size is bounded
from outside::

    timeout 900 python scripts/lvs_abstract_cell_bench.py --size 512000 \
        || echo "not finished within the cap"

The measured table is in docs/cli/lvs.md, "Abstracted-cell compares at
scale".
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
import time

import klayout.db as kdb

# (cell, pins) -- pin 0 is the output, the rest are inputs.
LIBRARY = [
    ("inv", ["o", "a"]),
    ("nand2", ["o", "a", "b"]),
    ("nor2", ["o", "a", "b"]),
    ("dff", ["q", "d", "clk"]),
    ("xor2", ["o", "a", "b"]),
]
TOP_PINS = ["clk", "rst", "in0", "in1", "in2", "in3"]


def build(n: int, *, named: bool, seed: int = 1) -> str:
    rng = random.Random(seed)
    out = [".subckt TOP " + " ".join(TOP_PINS)]
    nets: list[str] = list(TOP_PINS)
    counter = 0

    def fresh() -> str:
        nonlocal counter
        counter += 1
        return f"n{counter}" if named else f"$n{counter}"

    for i in range(n):
        cell, pins = LIBRARY[rng.randrange(len(LIBRARY))]
        conns = [fresh()]
        for _ in pins[1:]:
            conns.append(rng.choice(nets))
        out.append(f"X{i} " + " ".join(conns) + f" VPWR VGND {cell}")
        nets.append(conns[0])
        if len(nets) > 96:
            # Keep the fan-in pool bounded so the netlist looks like a
            # placed block rather than one giant cloud.
            del nets[len(TOP_PINS) : len(nets) - 64]
    out.append(".ends")
    for cell, pins in LIBRARY:
        out.append(f".subckt {cell} " + " ".join(pins) + " VPWR VGND")
        out.append(".ends")
    out.append(".end")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", type=int, required=True)
    parser.add_argument(
        "--directory", default=None, help="where to keep the two SPICE files"
    )
    args = parser.parse_args()

    os.makedirs(args.directory or ".", exist_ok=True)
    paths = []
    for side, named in (("a", False), ("b", True)):
        path = os.path.join(
            args.directory or tempfile.gettempdir(), f"top_{args.size}_{side}.spice"
        )
        if not os.path.exists(path):
            with open(path, "w") as handle:
                handle.write(build(args.size, named=named))
        paths.append(path)
    nl_a, nl_b = kdb.Netlist(), kdb.Netlist()
    nl_a.read(paths[0], kdb.NetlistSpiceReader())
    nl_b.read(paths[1], kdb.NetlistSpiceReader())
    comparer = kdb.NetlistComparer()
    started = time.monotonic()
    result = comparer.compare(nl_a, nl_b)
    print(
        json.dumps(
            {
                "instances": args.size,
                "seconds": round(time.monotonic() - started, 2),
                "match": bool(result),
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
