"""Register ``klt pex``'s report-verification option (issue #10806).

Kept out of :mod:`.pex`, which is at its size ceiling -- the same split
:mod:`.sim_check` made for ``klt sim``'s ``--check``.
"""

from __future__ import annotations

import argparse


def add_pex_check_args(pex_parser: argparse.ArgumentParser) -> None:
    pex_parser.add_argument(
        "--check",
        dest="check",
        metavar="REPORT",
        default=None,
        help=(
            "instead of extracting and simulating, re-verify a finished klt "
            "pex report's recorded input digests (the layout, each "
            "testbench's request, netlist and schematic netlist, the "
            "reference netlist, and any --parasitics-file) against the "
            "working tree -- no engine, PDK or network. Takes the report "
            "as its own argument: no layout, testbench or --deck. Exit 0 "
            "match, 3 drifted, 1 unreadable report. See docs/cli/pex.md."
        ),
    )
