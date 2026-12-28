"""Register ``klt sim``'s netlist-evidence options: the report verification
ones for ``--check``, and the writer's ``--closure-ignored-paths`` opt-in
(issue #10246) they read back. Kept out of :mod:`.sim`, which is at its size
ceiling."""

from __future__ import annotations

import argparse


def add_sim_check_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--closure-ignored-paths",
        dest="closure_ignored_paths",
        action="store_true",
        help=(
            "record the repo-relative path of a Git-ignored netlist or "
            "include in environment.netlist_closure[], as scope "
            "'repo-ignored', instead of the default {path: null, scope: "
            "'external'} (issue #10246). Off by default: the path of an "
            "ignored file is disclosed only on request, and from a sandbox "
            "copy of a checkout it carries the sandbox prefix. The entry is "
            "never scope 'repo' -- a clone of the committed checkout may not "
            "have the file. Order, every sha256 and files outside the "
            "checkout are unchanged. Corner requests only; not with "
            "--batch-set. See docs/cli/sim.md."
        ),
    )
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
        help=(
            "with --check: directory to anchor scope=repo (and repo-ignored) "
            "closure entries to"
        ),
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
