"""``klt extract``'s ``--on-resistance-*`` flags (issue #12011).

Registered from
:func:`klayout_tools.cli.parsers.extract_args_part2.add_extract_args_part2`.
"""

from __future__ import annotations

import argparse


def add_on_resistance_args(extract_parser: argparse.ArgumentParser) -> None:
    """Add the port-to-port switch on-resistance flags."""
    extract_parser.add_argument(
        "--on-resistance-port",
        dest="on_resistance_ports",
        action="append",
        default=None,
        metavar="name=ID,net=NET,layer=ROLE,box=X0:Y0:X1:Y1|edge=SIDE",
        help=(
            "a port of the switch on-resistance measurement (issue #12011); "
            "give exactly two, on distinct nets: the first is the source of "
            "the port current, the second its sink. Spelled as "
            "--resistance-port without terminals=; the box or edge must reach "
            "exactly one conductor polygon. Requires --parasitics, "
            "--on-resistance-channel and --on-resistance-current. See "
            "docs/cli/extract.md's '--on-resistance-port' section."
        ),
    )
    extract_parser.add_argument(
        "--on-resistance-channel",
        dest="on_resistance_channels",
        action="append",
        default=None,
        metavar="class=CLASS,ohm_um=VALUE[,contact_ohm=VALUE]",
        help=(
            "conduct every MOS device of CLASS (as in devices[].class; a "
            "voltage or threshold flavour is its own class, e.g. nfet_lvt, "
            "nfet_hvi) as a resistor of ohm_um / W_um ohm between source and "
            "drain; repeatable, one per class. Other classes stay open. contact_ohm "
            "is the resistance of one source/drain diffusion contact cut, "
            "required where the deck has none (0 declares it ideal)."
        ),
    )
    extract_parser.add_argument(
        "--on-resistance-current",
        dest="on_resistance_current",
        type=float,
        default=None,
        metavar="AMPS",
        help=(
            "port current in amperes (positive) at which the on-resistance "
            "measurement states its peak cut, conductor and channel loads."
        ),
    )
    extract_parser.add_argument(
        "--on-resistance-max-nodes",
        dest="on_resistance_max_nodes",
        type=int,
        default=None,
        metavar="N",
        help=(
            "node cap of the on-resistance network (positive integer, default "
            "500000); mesh cells per polygon share it and edges get four "
            "times it. Over a cap the result is `graph_too_large`."
        ),
    )
