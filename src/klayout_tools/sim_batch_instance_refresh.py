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
import hashlib
import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import sim_batch_run_jobs
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_instance_records import (
    COMPLETE,
    FIELD,
    better_reading,
    reading_of,
    summed_readings,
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
#: ``error.code`` of a refresh of a run that is not complete.
INCOMPLETE_RUN_CODE = "batch_refresh_incomplete_run"

#: Stands for the terminal state of a job whose saved reading alone says that
#: it ended. Only its being terminal matters to a reading; it is not reported.
_ENDED = "done"

#: Why a ledger that exists may have gone unread.
_NOT_READ = frozenset(
    {"ledger_unreadable", "ledger_read_skipped", "ledger_not_located"}
)


# --- admission ---


@dataclass
class Refresh:
    """One admitted refresh, and which completion record it replays."""

    artifacts_dir: str
    path: str
    #: SHA-256 of the record's bytes, taken before the replay loads it.
    digest: str | None = None

    def require_replay(self, replaying: bool) -> None:
        """Called before any recovery file is read or removed: refuse an
        invocation that would do anything but replay the record, and note the
        content of the record it is about to load."""
        if not replaying:
            refuse_incomplete(True, self.artifacts_dir)
        try:
            self.digest = _sha256(_read(self.path))
        except OSError:
            self.digest = None  # the load names what is wrong with it

    def reread(self) -> tuple[dict[str, Any], str | None]:
        """``(record, None)`` while the file is still the one that was replayed,
        else ``({}, why it must not be written)``. Another host can replace it
        while the ledgers are read: the output lock holds on this host only."""
        try:
            content = _read(self.path)
            if _sha256(content) != self.digest:
                return {}, "it changed while the ledgers were read"
            return dict(json.loads(content)), None
        except (OSError, ValueError, TypeError) as exc:
            return {}, f"it can no longer be read ({exc})"


def _read(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def admit(
    requested: bool,
    resolved: Any,
    attach_job_id: str | None,
    submit_only: bool,
    dry_run: bool,
    retry_errored: bool,
    collect_partial: bool,
    adopt_legacy_fingerprint: bool,
) -> Refresh | None:
    """The refresh the caller asked for, ``None`` without the flag. Refuses it
    where it has no completed run to read for, by name and before the output
    directory is touched."""
    if not requested:
        return None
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
        ("--collect-partial", collect_partial),
        ("--adopt-legacy-fingerprint", adopt_legacy_fingerprint),
    ):
        if given:
            raise SimError(f"{FLAG} does not apply with {flag}")
    from .sim_batch_complete import record_path  # deferred: it imports the caller

    path = record_path(resolved.artifacts_dir)
    if not os.path.isfile(path):
        refuse_incomplete(True, resolved.artifacts_dir)
    return Refresh(resolved.artifacts_dir, path)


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


def _reconcile(
    history: RunHistory, remote: dict[str, Any]
) -> dict[str, dict[str, Any] | None]:
    """Put each job the saved report lists, and the run's history lost, back on
    the history, and return the readings the saved sum names, by job id.

    The report names the run's jobs in ``run.jobs[]`` and in its sum, so a job
    missing from the history alone is still known (the replaced job of a
    completed run is in no ``fleet[]`` and named by no unit)."""
    run = remote.get("run")
    listed = run.get("jobs") if isinstance(run, dict) else None
    history.observe_prior(
        [
            sim_batch_run_jobs.restored(row)
            for row in (listed if isinstance(listed, list) else [])
            if (job_id := _job_id(row)) is not None and job_id not in history.jobs
        ]
    )
    summed = summed_readings(remote.get(FIELD))
    for job_id in summed:
        # The report named it, so it is one of the run's jobs.
        history.observe(job_id, None, launched=job_id not in history.jobs)
    return summed


def _names_fewer(remote: dict[str, Any], known: int) -> bool:
    """Whether the saved report counted more jobs than it, the history and the
    units name together: one is lost, and no sum of the others is a total."""
    saved, run = remote.get(FIELD), remote.get("run")
    saved = saved if isinstance(saved, dict) else {}
    jobs, count = saved.get("jobs"), saved.get("job_count")
    if type(count) is int and count > (len(jobs) if isinstance(jobs, list) else 0):
        return True
    launched = run.get("observed_launched_jobs") if isinstance(run, dict) else None
    return type(launched) is int and launched > known


def read_again(
    history: RunHistory, remote: dict[str, Any], corners: list[dict[str, Any]]
) -> _Jobs | None:
    """Read the ledger of every job of the run once, and put each job's reading
    on its block in ``remote`` and on its history row. Returns the jobs
    ``remote`` names, in order, for the run's sum; ``None`` for a run that
    recorded no job."""
    split, positions, blocks = _named(remote)
    states = _job_states(positions, blocks)
    kept = _reconcile(history, remote)
    for job_id, block in zip(map(_job_id, positions), blocks, strict=True):
        if job_id is not None:
            kept[job_id] = better_reading(reading_of(block), kept.get(job_id))
    rows, _ = sim_batch_run_jobs.listing(history.jobs, corners)
    for row in rows:
        job_id, state = row["job_id"], _last_state(row)
        states[job_id] = state if state is not None else states.get(job_id)
        kept[job_id] = better_reading(reading_of(row), kept.get(job_id))
    for job_id, reading in kept.items():
        if states.get(job_id) is None and (reading or {}).get("status") == COMPLETE:
            # Only a job seen to end ever had a complete reading.
            states[job_id] = _ENDED
    history.lost = _names_fewer(remote, len(states))
    # A complete total counted every job there was, and all of them are here.
    saved = remote.get(FIELD)
    history.counted = (
        isinstance(saved, dict) and saved.get("status") == COMPLETE and not history.lost
    )
    if not states and not history.lost:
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
    cannot be written, is no longer the one that was replayed, or is the only
    evidence of a job nothing names stays as it is; the report has the readings
    anyway."""
    from .sim_batch_complete import _write  # deferred, as above

    assert history.refresh is not None
    document, kept_because = history.refresh.reread()
    if history.lost:
        kept_because = "it counts more jobs than it names, so there is no total"
    if kept_because is None:
        document["remote"] = remote
        if (carried := history.carried()) is not None:
            document["history"] = carried
        _write(history.refresh.path, document)
    else:
        print_diagnostic(
            f"klt sim: warning: {FLAG}: {history.refresh.path} was left as it is: "
            f"{kept_because}. The readings are in this report only"
        )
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
