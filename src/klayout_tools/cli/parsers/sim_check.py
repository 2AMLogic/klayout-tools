"""Register the netlist checks and offline report comparisons for ``klt sim``."""

from __future__ import annotations

import argparse


def add_sim_check_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--compare-decks",
        nargs=2,
        metavar=("LEFT_REPORT", "RIGHT_REPORT"),
        help=(
            "compare one kept batch corner across two report files, allowing "
            "for the collecting checkout's netlist path. Requires --corner ID. "
            "Checks recorded input digests offline. Exit 0 match, 3 different, "
            "1 unusable evidence. See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--check-models",
        dest="check_models",
        metavar="NETLIST",
        default=None,
        help=(
            "instead of simulating, check a SPICE netlist's device models "
            "against the PDK variant's own LVS option selection (issue "
            "#10314): warn for every model the netlist instantiates that the "
            "resolved variant does not build -- read from the variant's LVS "
            "runner bindings and its option-controlled extraction "
            "declarations, never from a table in klt (e.g. gf180mcuD selects "
            "poly_res=1k, so a 2k poly resistor simulates and cannot be "
            "built). Needs --pdk or $PDK (and optionally --pdk-root); no "
            "request, no engine, no backend. Emits mode 'check_models' with status "
            "'clean', 'findings' (exit 0) or 'not_checked' (exit 4: the "
            "variant's runset cannot be read, so nothing was judged), one "
            "model_option_excluded warning per excluded model, and the "
            "capability evidence. --fail-on-diagnostic model_option_excluded "
            "promotes an emitted warning to exit 1. See docs/cli/sim.md "
            "'Checking a netlist without a request'."
        ),
    )
    sim_parser.add_argument(
        "--pdk",
        default=None,
        help=(
            "with --check-models: the PDK variant whose LVS option selection "
            "the netlist is checked against (e.g. gf180mcuD); overrides $PDK"
        ),
    )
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
