"""Register and read the unit-slice flags of ``klt sim`` (issue #12425)."""

from __future__ import annotations

import argparse

from .. import sim_slice

#: A slice needs the whole expansion. These modes either select units
#: themselves or run no sweep of the request's own units.
_OTHER_MODES = (
    ("--corner", "corners"),
    ("--batch-set", "batch_set"),
    ("--regrade", "regrade"),
    ("--check", "check"),
    ("--check-models", "check_models"),
    ("--op-lint", "op_lint"),
    ("--job-status", "job_status"),
    ("--cancel", "cancel"),
    ("--list-jobs", "list_jobs"),
    ("--find-completed", "find_completed"),
    ("--attach", "attach_job_id"),
    ("--submit-only", "submit_only"),
)


def add_slice_args(sim_parser: argparse.ArgumentParser) -> None:
    sim_parser.add_argument(
        "--shard",
        dest="shard",
        metavar="INDEX/COUNT",
        default=None,
        help=(
            "run only shard INDEX (zero-based) of the COUNT-way partition "
            "--hosts COUNT uses, on `local` or `local-parallel`, for a "
            "scheduler that runs one part of the request per job (issue "
            "#12425). Corner ids, sample indices and Monte Carlo seeds are "
            "those of the unsplit request; the report records the slice as "
            "environment.slice and `klt sim-merge --slices` recombines the "
            "saved reports. An empty shard is refused before anything runs. "
            "See docs/cli/sim.md 'Running one slice per job'."
        ),
    )
    sim_parser.add_argument(
        "--units",
        dest="units",
        metavar="START:COUNT",
        default=None,
        help=(
            "run only COUNT units of the expanded corner/Monte-Carlo unit "
            "list, from zero-based unit START: the same slice --shard "
            "selects, by explicit range. A range past the last unit is "
            "refused before anything runs. Not with --shard."
        ),
    )


def selection(args: argparse.Namespace) -> sim_slice.UnitSlice | None:
    """The slice the invocation selects, ``None`` without either flag."""
    return sim_slice.parse(getattr(args, "shard", None), getattr(args, "units", None))


def slice_misuse(args: argparse.Namespace) -> str | None:
    """The usage error of ``--shard``/``--units`` (``None`` = fine): a value
    that is not a selection, both flags, or a mode that sweeps no units."""
    try:
        chosen = selection(args)
    except sim_slice.SliceUsageError as exc:
        return str(exc)
    if chosen is None:
        return None
    for flag, dest in _OTHER_MODES:
        if getattr(args, dest, None) not in (None, False):
            return (
                f"{chosen.spelling()} selects units of one local sweep and "
                f"cannot be combined with {flag}"
            )
    return None


def print_slice(environment: dict) -> None:
    """The text line saying a report covers one slice (nothing when unsliced):
    its counts and verdict are for those units only."""
    block = environment.get(sim_slice.ENVIRONMENT_KEY)
    if block is None:
        return
    last = block["offset"] + block["count"] - 1
    shard = ""
    if "shard_index" in block:
        shard = f" (shard {block['shard_index']}/{block['shard_count']})"
    print(
        f"slice: units {block['offset']}-{last} of {block['total']}{shard}; "
        "merge the slices with `klt sim-merge --slices`"
    )
