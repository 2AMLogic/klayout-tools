"""``klt sim --retry-errored`` (issue #11689): the flag, kept out of
:mod:`.parsers.sim` and :mod:`.sim_cmd`, which are at their size ceilings.
Its misuse is refused by :func:`klayout_tools.sim.run_sim` rather than here,
because ``--resume`` may come from the request's own ``options.resume``.
"""

from __future__ import annotations

import argparse


def add_retry_errored_arg(sim_parser: argparse.ArgumentParser) -> None:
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
