#!/usr/bin/env python3
"""Time Icarus Verilog's ``$sdf_annotate`` against the size of one scope (issue #12559).

PDK-free. For each N it writes a flat module of N buffers in a chain (the form
of a routed netlist: every cell an instance of the one top scope, with escaped
names), an SDF with one ``INTERCONNECT`` entry per net, and a bench that only
calls ``$sdf_annotate`` and ``$finish``. It compiles the bench with and without
the call (``iverilog -gspecify -ginterconnect``) and reports the difference in
``vvp`` CPU time: that is the annotation, since nothing is simulated.

``comparisons`` is klt's own estimate for the same files
(``klayout_tools.functional_verification_sdf_annotation_cost``), so
``ns_per_comparison`` is the rate behind the seconds in klt's slow-annotation
warning. Recorded results: docs/cli/functional-verification.md, "Runtime of a
large annotated run".

Usage::

    uv run python scripts/measure_sdf_annotate_scaling.py 5000 10000 20000
    uv run python scripts/measure_sdf_annotate_scaling.py 5000 \
        --extra instances-before 20000

``--extra KIND COUNT`` adds objects that no SDF entry names: instances whose
names sort before or after the chain's (``instances-before``,
``instances-after``), instances inside one child module
(``child-instances``), nets driven by an ``assign`` whose names sort before or
after it (``nets-before``, ``nets-after``), or wires that nothing drives
(``undriven-nets``). ``--entries K`` keeps K evenly spaced entries of the
chain's N - 1. ``--iopath-cells`` replaces the ``INTERCONNECT`` entries with
one ``CELL`` per instance holding one ``IOPATH``, which klt's estimate does
not count. Each size runs one ``vvp`` process at a time; files go to a
temporary directory unless ``--keep DIR`` names one.
"""

from __future__ import annotations

import argparse
import resource
import subprocess
import sys
import tempfile
from pathlib import Path

from klayout_tools.functional_verification_sdf_annotation_cost import (
    estimate_annotation_cost,
)

_CELLS = """`timescale 1ns/1ps
module repro_buf (output Y, input A);
  buf (Y, A);
  specify (A => Y) = (0.0, 0.0); endspecify
endmodule
"""
_EXTRAS = (
    "instances-before",
    "instances-after",
    "child-instances",
    "nets-before",
    "nets-after",
    "undriven-nets",
)
_DELAY = "(0.001:0.001:0.001) (0.001:0.001:0.001)"


def _extra_verilog(kind: str | None, count: int) -> tuple[str, str]:
    """``(statements for the top module, further modules)`` for ``--extra``."""
    if kind is None:
        return "", ""
    prefix = "z" if kind in ("instances-after", "nets-after") else "a"
    if kind.endswith("nets"):
        return "".join(f" wire \\{prefix}/x{k} ;\n" for k in range(count)), ""
    if kind.startswith("nets"):
        wires = "".join(f" wire \\{prefix}/x{k} ;\n" for k in range(count))
        drivers = "".join(f" assign \\{prefix}/x{k}  = a;\n" for k in range(count))
        return wires + drivers, ""
    cells = "".join(f" repro_buf \\{prefix}/x{k}  (.A(a));\n" for k in range(count))
    if kind == "child-instances":
        child = f"module repro_child (a);\n input a;\n{cells}endmodule\n"
        return " repro_child zz_child (.a(a));\n", child
    return cells, ""


def _net(k: int, n: int) -> str:
    """The net between buffer ``k - 1`` and buffer ``k`` of a chain of ``n``."""
    if k == 0:
        return "a"
    return "y" if k == n else f"\\u/n{k} "


def write_case(
    n: int,
    root: Path,
    extra: str | None = None,
    count: int = 0,
    entries: int = 0,
    iopath_cells: bool = False,
) -> None:
    """Write the netlist, its SDF and both benches under ``root``."""
    root.mkdir(parents=True, exist_ok=True)
    wires = "".join(f" wire \\u/n{k} ;\n" for k in range(1, n))
    cells = "".join(
        f" repro_buf \\u/_{k}_  (.A({_net(k, n)}),\n    .Y({_net(k + 1, n)}));\n"
        for k in range(n)
    )
    statements, modules = _extra_verilog(extra, count)
    (root / "flat.v").write_text(
        f"{modules}module top (a,\n    y);\n input a;\n output y;\n\n"
        f"{wires}\n{cells}{statements}endmodule\n"
    )
    kept = set(range(n - 1))
    if entries:
        kept = {round(i * (n - 2) / max(entries - 1, 1)) for i in range(entries)}
    arcs = "".join(
        f"    (INTERCONNECT u\\/_{k}_.Y u\\/_{k + 1}_.A {_DELAY})\n"
        for k in sorted(kept)
    )
    body = (
        ' (CELL\n  (CELLTYPE "top")\n  (INSTANCE)\n  (DELAY\n   (ABSOLUTE\n'
        f"{arcs}   )\n  )\n )\n"
    )
    if iopath_cells:
        body = "".join(
            f' (CELL\n  (CELLTYPE "repro_buf")\n  (INSTANCE u\\/_{k}_)\n'
            f"  (DELAY\n   (ABSOLUTE\n    (IOPATH A Y {_DELAY})\n   )\n  )\n )\n"
            for k in range(n)
        )
    (root / "flat.sdf").write_text(
        f'(DELAYFILE\n (SDFVERSION "3.0")\n (DIVIDER .)\n (TIMESCALE 1ns)\n{body})\n'
    )
    (root / "cells.v").write_text(_CELLS)
    for name, call in (("annotated", '$sdf_annotate("flat.sdf", dut);'), ("plain", "")):
        (root / f"{name}.v").write_text(
            "`timescale 1ns/1ps\nmodule tb;\n  reg a = 0;\n  wire y;\n"
            "  top dut (.a(a), .y(y));\n"
            f"  initial begin {call} $finish; end\nendmodule\n"
        )


def _vvp_cpu_seconds(name: str, root: Path) -> float:
    subprocess.run(
        ["iverilog", "-g2012", "-gspecify", "-ginterconnect", "-s", "tb", "-o",
         f"{name}.vvp", f"{name}.v", "flat.v", "cells.v"],
        cwd=root,
        check=True,
    )  # fmt: skip
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    run = subprocess.run(
        ["vvp", "-n", f"{name}.vvp"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    output = run.stdout + run.stderr
    if "ERROR" in output or "VPI error" in output:
        sys.exit(f"annotation diagnostics in {root}:\n{output[:400]}")
    return after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime


def measure(n: int, root: Path, args: argparse.Namespace) -> str:
    """One table row for a chain of ``n`` instances."""
    extra, count = args.extra or (None, 0)
    write_case(n, root, extra, int(count), args.entries, args.iopath_cells)
    cost = estimate_annotation_cost(
        [str(root / "flat.sdf")], [str(root / "flat.v")], "top"
    )
    assert cost is not None
    annotation = _vvp_cpu_seconds("annotated", root) - _vvp_cpu_seconds("plain", root)
    # Nothing to divide by when the SDF holds only IOPATH cells.
    per_entry = per_comparison = "-"
    if cost.comparisons:
        per_entry = f"{1000 * annotation / cost.interconnect_entries:.3f}"
        per_comparison = f"{1e9 * annotation / cost.comparisons:.1f}"
    return (
        f"{n:9d}  {cost.interconnect_entries:20d}  {cost.comparisons:11.3e}  "
        f"{annotation:16.2f}  {per_entry:>12}  {per_comparison:>17}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("sizes", nargs="+", type=int, metavar="N")
    parser.add_argument("--extra", nargs=2, metavar=("KIND", "COUNT"))
    parser.add_argument("--entries", type=int, default=0, metavar="K")
    parser.add_argument("--iopath-cells", action="store_true")
    parser.add_argument("--keep", type=Path, metavar="DIR")
    args = parser.parse_args(argv)
    if args.extra is not None and args.extra[0] not in _EXTRAS:
        parser.error(f"--extra KIND must be one of {', '.join(_EXTRAS)}")
    print(
        "instances  interconnect_entries  comparisons  annotation_cpu_s  "
        "ms_per_entry  ns_per_comparison"
    )
    with tempfile.TemporaryDirectory() as scratch:
        base = args.keep or Path(scratch)
        for n in args.sizes:
            print(measure(n, base / f"n{n}", args), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
