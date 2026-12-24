"""The ``klt pex --digital-in-place`` options (issue #10244), in their own
module so :func:`add_pex_parser` stays under the file-size ratchet.
"""

from __future__ import annotations

import argparse


class _SingleCell(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise argparse.ArgumentError(self, "specify exactly one digital cell")
        setattr(namespace, self.dest, values)


def add_pex_digital_in_place_args(pex_parser: argparse.ArgumentParser) -> None:
    """Register the coupled-run declaration: the placed digital cell and the
    testbench sources that switch it. See ``docs/cli/pex.md``'s "A switching
    digital block beside the analog cell (`--digital-in-place`)" section."""
    pex_parser.add_argument(
        "--digital-in-place",
        dest="digital_in_place_cell",
        action=_SingleCell,
        default=None,
        metavar="CELL",
        help=(
            "declare the coupled post-layout run a mixed-signal block's T1 "
            "item 7 analog claim needs (issue #10244): CELL is the routed "
            "digital cell placed beside the analog block under the single "
            "--top this run extracts. The cell must be instantiated under "
            "that top, and the report gains a `digital_in_place` block naming "
            "it, its instance count, the switching cards, the legs they ran "
            "on, and a modelled / not-modelled entry per boundary path "
            "(inter-block coupling, shared supply and ground, substrate). "
            "Requires --digital-switch-source; refused with two or more "
            "--top, --measure-command, --extract-only, and --engine "
            "klayout-runset without --deck (the merged route, --deck "
            "<curated>, carries it; a merged leg that attaches no parasitic "
            "card is refused after extraction). Absent, `digital_in_place` "
            "is null and the report is byte-identical to before this option "
            "existed."
        ),
    )
    pex_parser.add_argument(
        "--digital-switch-source",
        dest="digital_switch_sources",
        action="append",
        default=None,
        metavar="SOURCE",
        help=(
            "a testbench V-source that switches the --digital-in-place cell "
            "(issue #10244), e.g. --digital-switch-source Vclk. Repeatable, "
            "once per source. Every testbench must drive every named source "
            "with a PULSE or PWL card; a source that is missing from a "
            "testbench, or carried there as DC/AC/SIN, is refused before "
            "anything simulates. So is a card that provably never switches "
            "during the run (issue #10301): equal PULSE levels, all-equal "
            "PWL values, or a first edge at or past the request's transient "
            "stop time. A level or time written as an expression is not "
            "evaluated. Every testbench's request must also be a scalar "
            "tran analysis with a readable stop time (issue #10445): an ac, "
            "dc or op bench, or a step sequence, is refused -- run it in a "
            "separate klt pex without the declaration. The same testbench "
            "runs on both legs, so "
            "the digital inputs switch on the schematic leg too -- the "
            "report's `digital_in_place.stimulus.legs` says so. This is a "
            "static check of the source cards, not a measurement that the "
            "logic toggled, and it does not read the nodes a source drives."
        ),
    )
