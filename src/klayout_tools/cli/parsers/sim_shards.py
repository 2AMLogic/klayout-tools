"""Register the arguments for ``klt sim-merge``, ``sim-plan``, ``sim-replay``
and ``sim-reassess``."""

from __future__ import annotations

import argparse
from collections.abc import Callable

from .. import sim_merge_cmd, sim_plan_cmd, sim_reassess_cmd, sim_replay_cmd


def add_sim_report_parsers(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    """Register the verbs that work on ``klt sim`` requests and reports."""
    add_sim_merge_parser(subparsers, _add_format_arg)
    add_sim_plan_parser(subparsers, _add_format_arg)
    add_sim_replay_parser(subparsers, _add_format_arg)
    add_sim_reassess_parser(subparsers, _add_format_arg)


def add_sim_merge_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    """Register the ``sim-merge`` verb (issue #3045).

    Recombines the per-request reports of one corner grid that had to be
    split across several ``klt sim`` requests. A separate verb rather than
    ``klt sim merge``: ``klt sim`` takes a positional request path, so a
    ``merge`` subcommand would collide with a request file of that name. See
    docs/cli/sim.md "Merging per-request reports".
    """
    merge_parser = subparsers.add_parser(
        "sim-merge",
        help="merge per-request klt sim reports of one split corner grid",
        description=(
            "Merge the reports of N per-request `klt sim` runs (one corner grid "
            "split across requests) into the report a single request over the "
            "whole grid would have produced. Rollups, coverage and counters are "
            "recomputed over the union; a missing, duplicate, unexpected or "
            "mismatching report is refused with a distinct exit code. See "
            "docs/cli/sim.md 'Merging per-request reports'. With --slices, "
            "merge the `klt sim --shard`/`--units` slices of one request "
            "instead: docs/cli/sim.md 'Running one slice per job'."
        ),
    )
    merge_parser.add_argument(
        "manifest",
        help=(
            "shard manifest JSON (planned requests and expected corners); with "
            "--slices, the one request every slice was cut from"
        ),
    )
    merge_parser.add_argument(
        "reports", nargs="+", metavar="report", help="per-request klt sim report JSON"
    )
    merge_parser.add_argument(
        "--slices",
        action="store_true",
        help=(
            "the reports are unit slices of one request (`klt sim --shard` or "
            "`--units` runs, issue #12425), in any order, and the first "
            "positional is that request instead of a manifest. Nothing is "
            "simulated: the request is expanded as a run expands it, every "
            "slice is checked against that expansion (request identity, unit "
            "digest, each row's corner id, sample index and seeds), and the "
            "rollups, Monte Carlo statistics included, are recomputed over "
            "the union. A missing, repeated, overlapping or foreign slice is "
            "refused."
        ),
    )
    merge_parser.add_argument(
        "--pdk-root",
        dest="pdk_root",
        default=None,
        help=(
            "with --slices: the `klt sim --pdk-root` the slices ran with, so "
            "the request expands the same way here"
        ),
    )
    _add_format_arg(merge_parser)
    merge_parser.set_defaults(func=sim_merge_cmd.run)


def add_sim_plan_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    """Register the ``sim-plan`` verb (issue #3423).

    The producer side of ``sim-merge``: splits one request by process corner
    into shard requests plus the manifest ``sim-merge`` consumes. See
    docs/cli/sim.md "Planning shards".
    """
    plan_parser = subparsers.add_parser(
        "sim-plan",
        help="split a klt sim request into per-process shards and a sim-merge manifest",
        description=(
            "Write one request per corners.process entry plus the shard "
            "manifest for `klt sim-merge`, next to the source request. The "
            "manifest's corner ids come from the same expansion `klt sim` "
            "runs. Monte Carlo and deck-list requests are refused. See "
            "docs/cli/sim.md 'Planning shards'."
        ),
    )
    plan_parser.add_argument("request", help="klt sim request JSON to split")
    plan_parser.add_argument(
        "--axis",
        choices=["process"],
        default="process",
        help="axis to shard by (default: process)",
    )
    _add_format_arg(plan_parser)
    plan_parser.set_defaults(func=sim_plan_cmd.run)


def add_sim_replay_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    """Register the ``sim-replay`` verb (issue #11154).

    A separate verb, like ``sim-merge``: it reads two saved reports and grades
    them, where ``klt sim`` takes a request and simulates. See
    docs/cli/sim-replay.md.
    """
    replay_parser = subparsers.add_parser(
        "sim-replay",
        help="check that two Monte Carlo klt sim reports replay sample by sample",
        description=(
            "Compare two saved `klt sim --format json` Monte Carlo reports "
            "sample by sample. Samples are paired by corner and sample index "
            "and their seeds must be equal; each measurement must then agree "
            "within a declared absolute tolerance. Runs no simulation. Exit 0 "
            "pass, 3 fail, 4 inconclusive, 1 could not compare. See "
            "docs/cli/sim-replay.md."
        ),
    )
    replay_parser.add_argument(
        "report_a", help="first klt sim report JSON (plain or gzipped)"
    )
    replay_parser.add_argument(
        "report_b", help="second klt sim report JSON (plain or gzipped)"
    )
    replay_parser.add_argument(
        "--tolerance",
        type=float,
        metavar="X",
        help="absolute tolerance for every measurement; 0 means exact equality",
    )
    replay_parser.add_argument(
        "--measurement-tolerance",
        action="append",
        metavar="NAME=X",
        help="absolute tolerance of one measurement (repeatable); overrides "
        "--tolerance",
    )
    replay_parser.add_argument(
        "--measurement",
        action="append",
        metavar="NAME",
        help="measurement to compare (repeatable; default: every one either "
        "report samples)",
    )
    _add_format_arg(replay_parser)
    replay_parser.set_defaults(func=sim_replay_cmd.run)


def add_sim_reassess_parser(
    subparsers: argparse._SubParsersAction,
    _add_format_arg: Callable[[argparse.ArgumentParser], None],
) -> None:
    """Register the ``sim-reassess`` verb (issue #11395).

    A separate verb, like ``sim-merge``: it reads a saved report and the
    request that produced it, and re-grades the archived corners offline
    under a changed ``.meas`` ``on_unreached`` policy. See
    docs/cli/sim-reassess.md.
    """
    reassess_parser = subparsers.add_parser(
        "sim-reassess",
        help="re-grade an archived klt sim report after a .meas on_unreached "
        "policy change, offline",
        description=(
            "Re-grade the archived corners of a `klt sim --format json` report "
            'under on_unreached "null" for the named top-level .meas cards, '
            "reading each corner's retained ngspice log as evidence. Runs no "
            "simulation and never writes the inputs; the output is a derived "
            "report whose additive `reassess` block names the source. Exit 0 "
            "pass, 3 fail, 4 errored/inconclusive, 1 could not reassess. See "
            "docs/cli/sim-reassess.md."
        ),
    )
    reassess_parser.add_argument(
        "request", help="klt sim request JSON that produced the report"
    )
    reassess_parser.add_argument(
        "report", help="archived klt sim report JSON (plain or gzipped)"
    )
    reassess_parser.add_argument(
        "--on-unreached-null",
        action="append",
        required=True,
        dest="on_unreached_null",
        metavar="NAME",
        help=(
            'top-level spice measurement to grade on_unreached "null" '
            "(repeatable); a confirmed miss becomes status not_reached"
        ),
    )
    reassess_parser.add_argument(
        "--report-out",
        dest="report_out",
        default=None,
        metavar="PATH",
        help=(
            "also write the derived report to PATH, byte-identical to "
            "`--format json` stdout; gzip-compressed when PATH ends `.gz`. "
            "PATH must not already exist"
        ),
    )
    _add_format_arg(reassess_parser)
    reassess_parser.set_defaults(func=sim_reassess_cmd.run)
