"""``klt sim --resume --refresh-instance-time``: read the fleet's completion
records again for every job of a completed ``batch`` corner run (issue #12613).

The fleet closes a launch after its job ends, so the report written at
collection often finds it open. A plain ``--resume`` replays the completion
record without a fleet call, a completed split run has no shard map left to
``--attach``, and attaching its jobs one by one misses one that was replaced.
With this flag the same replay also reads the ledger of each job the run
recorded (:mod:`klayout_tools.sim_batch_instance_time`), replaced ones
included, and saves what it read in the completion record, where the next
plain ``--resume`` finds it.

Nothing else changes. The corners and verdicts are the record's, nothing is
launched, collected or polled, and a run that is not complete is refused before
any of that could happen. A reading that fails keeps the one the run had.
"""

from __future__ import annotations

import copy
import json
import os
from typing import TYPE_CHECKING, Any

from . import sim_batch_run_jobs
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_instance_records import (
    COMPLETE,
    FIELD,
    better_reading,
    reading_of,
)
from .sim_batch_instance_time import (
    _job_id,
    _job_states,
    _Jobs,
    _named,
    _read_ledgers,
    _resolver,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch_history import RunHistory

FLAG = "--refresh-instance-time"
#: Marks a completion record's stored history whose replay reads the ledgers.
REFRESH = "refresh_instance_time"
#: ``error.code`` of a refresh of a run that is not complete.
INCOMPLETE_RUN_CODE = "batch_refresh_incomplete_run"

#: Why a ledger that exists may have gone unread.
_NOT_READ = frozenset(
    {"ledger_unreadable", "ledger_read_skipped", "ledger_not_located"}
)


# --- admission ---


def refuse_misuse(
    requested: bool,
    resolved: Any,
    attach_job_id: str | None,
    submit_only: bool,
    dry_run: bool,
    retry_errored: bool,
) -> None:
    """Refuse the flag where it has no completed run to read for, by name and
    before the output directory is touched."""
    if not requested:
        return
    if not resolved.resume:
        raise SimError(f"{FLAG} only applies with --resume")
    if resolved.backend != "batch":
        raise SimError(
            f"{FLAG} applies only to the batch backend (got {resolved.backend!r})"
        )
    for flag, given in (
        ("--attach", attach_job_id is not None),
        ("--submit-only", submit_only),
        ("--dry-run", dry_run),
        ("--retry-errored", retry_errored),
    ):
        if given:
            raise SimError(f"{FLAG} does not apply with {flag}")
    from .sim_batch_complete import record_path  # deferred: it imports the caller

    if not os.path.isfile(record_path(resolved.artifacts_dir)):
        refuse_incomplete(True, resolved.artifacts_dir)


def refuse_list_request(requested: bool) -> None:
    """Refuse the flag on a deck or command list, which keeps no such record."""
    if requested:
        raise SimError(
            f"{FLAG} only applies to corner requests (the jobs of a deck list are "
            "read again with --attach)"
        )


def refuse_incomplete(requested: bool, artifacts_dir: str) -> None:
    """Called once the completion record is known not to settle every unit:
    what a resume does next is harvest and launch, which a refresh never does."""
    if not requested:
        return
    raise SimError(
        f"{FLAG}: {artifacts_dir} holds no completed run (batch-complete.json is "
        "missing or leaves units outstanding), so no record was read and nothing "
        "was launched. Finish the run with --resume first, or read the jobs of a "
        "single-job run or a retained batch-shards.json with --attach.",
        code=INCOMPLETE_RUN_CODE,
        carried=(artifacts_dir,),
    )


# --- reading ---


def _last_state(row: dict[str, Any]) -> Any:
    """A listed job's state for its ledger. Any terminal state a round saw
    counts, also when the job's own record predates it or there is none."""
    state = row.get("state")
    if state in BATCH_TERMINAL_STATES:
        return state
    return next(iter(row["terminal_states"]), state)


def read_again(
    history: RunHistory, remote: dict[str, Any], corners: list[dict[str, Any]]
) -> _Jobs | None:
    """Read the ledger of every job of the run once, and put each job's reading
    on its block in ``remote`` and on its history row. Returns the jobs
    ``remote`` names, in order, for the run's sum; ``None`` for a run that
    recorded no job."""
    split, positions, blocks = _named(remote)
    # A complete total counted every job there was, so none can be missing now.
    saved = remote.get(FIELD)
    history.counted = isinstance(saved, dict) and saved.get("status") == COMPLETE
    states = _job_states(positions, blocks)
    kept = {
        job_id: reading_of(block)
        for job_id, block in zip(map(_job_id, positions), blocks, strict=True)
        if job_id is not None
    }
    rows, _ = sim_batch_run_jobs.listing(history.jobs, corners)
    for row in rows:
        job_id, state = row["job_id"], _last_state(row)
        states[job_id] = state if state is not None else states.get(job_id)
        kept[job_id] = better_reading(reading_of(row), kept.get(job_id))
    if not states:
        return None
    read = _read_ledgers(states, _resolver(history.request), None)
    readings = {
        job_id: better_reading(new, kept.get(job_id)) or new
        for job_id, new in read.items()
    }
    for block in blocks:
        if (job_id := _job_id(block)) is not None:
            block[FIELD] = copy.deepcopy(readings[job_id])
    for row in rows:
        job_id = row["job_id"]
        sim_batch_run_jobs.keep_reading(
            history.jobs.setdefault(job_id, {"job_id": job_id}), readings[job_id]
        )
    history.unread = sum(r["reason"] in _NOT_READ for r in read.values())
    return [
        None if job_id is None else (job_id, readings[job_id])
        for job_id in map(_job_id, positions)
        if split or job_id is not None  # an unsplit block may name no job
    ]


# --- saving ---


def save(history: RunHistory, remote: dict[str, Any] | None) -> None:
    """Put the refreshed readings in the completion record, so that a plain
    ``--resume`` replays them, and say on stderr what was read. A record that
    cannot be written stays as it was; the report has the readings anyway."""
    from .sim_batch_complete import _write, record_path  # deferred, as above

    path = record_path(str(history.root))
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    document["remote"] = remote
    if (carried := history.carried()) is not None:
        document["history"] = carried
    _write(path, document)
    total = (remote or {}).get(FIELD)
    if not isinstance(total, dict):
        print_diagnostic(
            f"klt sim: {FLAG}: this run recorded no job, so there is no instance "
            "time to read"
        )
        return
    count = total.get("job_count", 1)
    note = f"klt sim: {FLAG}: instance time of {count} job(s) is {total['status']}"
    if history.unread:
        note += (
            f"; the records of {history.unread} could not be read, and what was "
            "known of them is kept"
        )
    print_diagnostic(note)
