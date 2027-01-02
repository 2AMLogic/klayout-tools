"""Register the ``klt sim`` flags that run part of a sweep: resume, retry and,
through :mod:`klayout_tools.cli.sim_slice_args`, the unit-slice selectors."""

from __future__ import annotations

import argparse

from .sim_slice_args import add_slice_args


def add_resume_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--resume",
        dest="resume",
        action="store_true",
        default=None,
        help=(
            "resume from a matching on-disk checkpoint (--outdir/"
            "checkpoint.json), skipping corners already completed by a "
            "prior interrupted run of this same request; overrides the "
            "request's own `options.resume` when given. For a `decks` "
            "request, skips each unit whose <outdir>/<id>/unit.json "
            "completion record still matches and verifies (local, "
            "local-parallel, batch). On a sharded `batch` run, first "
            "harvests the retained shard map (batch-shards.json): shards "
            "whose jobs already finished are collected, and only the "
            "unlaunched/unfinished/failed ones are submitted again. With "
            "--batch-set, forwarded to every request the same way. Errored "
            "units are reused as they are unless --retry-errored is given. "
            "See docs/cli/sim.md."
        ),
    )
    sim_parser.add_argument(
        "--retry-errored",
        dest="retry_errored",
        action="store_true",
        default=False,
        help=(
            "with --resume on the batch backend, re-run each unit that ran "
            "and ended status error (a timeout included) at most once across "
            "every resume of the sweep, under its own corner id, sample index "
            "and Monte Carlo seeds, and submit only those units plus any that "
            "never ran (issue #11689). Works from a retained shard map and "
            "from a finished run's batch-complete.json. Units that passed or "
            "failed a check are never re-run; without it a plain --resume "
            "reuses errored units as they are. The ledger of attempts is kept "
            "in checkpoint.json and batch-complete.json and echoed as "
            "environment.resume.retry_errored. With --batch-set, forwarded to "
            "every request. See docs/cli/sim.md."
        ),
    )
    add_slice_args(sim_parser)
