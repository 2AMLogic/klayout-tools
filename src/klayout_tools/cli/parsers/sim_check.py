"""Register the report verification options for ``klt sim --check``."""

from __future__ import annotations

import argparse


def add_sim_check_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--check",
        dest="check",
        metavar="REPORT",
        default=None,
        help=(
            "instead of simulating, re-verify a finished klt sim report's "
            "environment.netlist_closure/netlist_identity against the working "
            "tree (no engine, network or PDK). Exit 0 match, 3 drifted, 1 "
            "unreadable report. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--root",
        dest="root",
        default=None,
        help="with --check: directory to anchor scope=repo closure entries to",
    )
    sim_parser.add_argument(
        "--netlist-at",
        dest="netlist_at",
        action="append",
        metavar="INDEX=PATH",
        default=None,
        help=(
            "with --check: hash closure entry INDEX at PATH instead of its "
            "recorded path (issue #8865) -- the committed snapshot of a "
            "netlist the report recorded under a build location a clean "
            "checkout does not keep. INDEX is the zero-based "
            "environment.netlist_closure index checks[].field prints (the "
            "top deck is 0); PATH resolves from the working directory. The "
            "recorded sha256 is still the only thing compared against, for "
            "both the row and netlist_identity, so a file that hashes "
            "differently is drifted, never a pass; it is checked even when "
            "the recorded path exists. Repeatable; closure order comes from "
            "the report. Entries not named resolve as before, --root "
            "included. See docs/cli/sim.md."
        ),
    )
