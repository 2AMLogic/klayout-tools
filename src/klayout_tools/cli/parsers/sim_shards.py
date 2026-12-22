"""Register the arguments for ``klt sim-merge`` and ``klt sim-plan``."""

from __future__ import annotations

import argparse
from collections.abc import Callable

from .. import sim_merge_cmd, sim_plan_cmd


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
            "docs/cli/sim.md 'Merging per-request reports'."
        ),
    )
    merge_parser.add_argument(
        "manifest", help="shard manifest JSON (planned requests and expected corners)"
    )
    merge_parser.add_argument(
        "reports", nargs="+", metavar="report", help="per-request klt sim report JSON"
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
