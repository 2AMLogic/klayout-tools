"""Estimated instance time and cost on a ``klt sim`` batch report (issue
#12524).

``elapsed_seconds`` is the worker's own clock: it starts when the harness
starts, so it misses the boot the account pays for. The ``client_*``
timestamps include upload, polling and the wait for collection. Neither
bounds what a job occupied an instance for. The fleet's ledger of launch and
completion records does better (:mod:`klayout_tools.sim_batch_instance_records`),
and this module reads it for the jobs an invocation followed and writes the
result as ``instance_time``.

- **An estimate, and labelled as one.** The span is the fleet's, not a
  bill: nothing here is an instance launch time, a termination time or a
  billed second.
- **Read, never accumulated.** A reading is computed from the ledger as it
  stands, so following a job again on ``--attach`` counts no attempt twice
  and reports records written since.
- **Only for the jobs an invocation followed.** A job an earlier invocation
  finished is not touched again, and a run replayed from its completion
  record is re-emitted as recorded, with no fleet access at all --
  unless the caller asks for the run's records again
  (:mod:`klayout_tools.sim_batch_instance_refresh`).
- **A resumed run sums the whole run.** The jobs earlier invocations followed
  count with the reading each of those kept, and one without a reading is
  unknown, so a resume never presents its own jobs as the run's total.
- **Bounded and best effort.** One read per job, no retry, a short timeout,
  one budget for the whole report; a failure changes no verdict and no exit
  code, and leaves the time unknown.
"""

from __future__ import annotations

import copy
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from ._batch_common import is_job_id
from .sim_batch_instance_records import (
    FIELD,
    better_reading,
    ledger_attempts,
    reading_of,
    summarize_job,
    summarize_jobs,
    unknown_job,
)
from .sim_batch_knobs import _read_fleet_config

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig

#: ``batch-fleet.env``'s key for the ledger prefix, and the fleet's default.
FLEET_RECORDS_PREFIX_KEY = "BATCH_RECORDS_PREFIX"
DEFAULT_RECORDS_PREFIX = "_records"

#: One job's ledger read, and every read of one report together.
_READ_TIMEOUT_S = 30.0
_READ_BUDGET_S = 120.0
_READ_WORKERS = 8
#: The read's arguments after source and destination: the launch records and
#: the completion record each one names, and nothing else under the prefix.
_FILTER = (
    "--exclude",
    "*",
    "--include",
    "start-*.json",
    "--include",
    "end-start-*.json",
    "--only-show-errors",
)


#: Why a job named beside a followed one has no reading of its own.
NOT_FOLLOWED = "job_not_followed"

#: The jobs the invocation running on this thread dispatched or attached to.
_invocation = threading.local()


def note_followed(dispatched: Any) -> None:
    """Name the jobs this invocation followed: those of ``dispatched``, the
    ``environment.remote`` its own dispatch returned (none for a replay)."""
    blocks = dispatched.get("fleet") if isinstance(dispatched, dict) else None
    named = blocks if isinstance(blocks, list) else [dispatched]
    _invocation.followed = frozenset(filter(None, map(_job_id, named)))


def _take_followed() -> frozenset[str]:
    followed: frozenset[str] = getattr(_invocation, "followed", frozenset())
    _invocation.followed = frozenset()
    return followed


def records_uri(config: BatchConfig, job_id: str) -> str:
    """Where the fleet keeps ``job_id``'s launch and completion records."""
    fleet = _read_fleet_config(config.provision_script)
    prefix = (fleet.get(FLEET_RECORDS_PREFIX_KEY) or DEFAULT_RECORDS_PREFIX).strip("/")
    return f"s3://{config.bucket}/{prefix}/{job_id}/"


class _Reader:
    """Reads each job's ledger once, inside one budget. A read that times out
    or cannot start stops the rest: the ledger is not available."""

    def __init__(self, run: remote_transport.CommandRunner | None) -> None:
        self.run = run
        self.deadline = time.monotonic() + _READ_BUDGET_S
        self.unavailable = threading.Event()

    def read(self, config: BatchConfig | None, job_id: str, state: Any) -> dict:
        if config is None or not is_job_id(job_id):
            return unknown_job("ledger_not_located")
        left = self.deadline - time.monotonic()
        if self.unavailable.is_set() or left <= 0:
            return unknown_job("ledger_read_skipped")
        try:
            attempts = self._attempts(config, job_id, min(_READ_TIMEOUT_S, left))
        except Exception:  # accounting never decides a run
            attempts = None
        if attempts is None:
            return unknown_job("ledger_unreadable")
        return summarize_job(attempts, state)

    def _attempts(
        self, config: BatchConfig, job_id: str, timeout_s: float
    ) -> list | None:
        from . import sim_batch  # deferred: its own imports reach this module

        run = self.run if self.run is not None else sim_batch._run_subprocess
        with tempfile.TemporaryDirectory(prefix="klt-batch-records-") as directory:
            argv = sim_batch._aws_argv(
                config, "s3", "sync", records_uri(config, job_id), directory, *_FILTER
            )
            try:
                result = run(argv, timeout_s)
            except (subprocess.TimeoutExpired, OSError):
                self.unavailable.set()
                return None
            if result.returncode != 0:
                return None
            return ledger_attempts(job_id, directory)


def _job_id(block: Any) -> str | None:
    job_id = block.get("job_id") if isinstance(block, dict) else None
    return job_id if isinstance(job_id, str) and job_id else None


#: Jobs in report order with their readings; ``None`` where a list has none.
_Jobs = list[tuple[str, dict[str, Any]] | None]


def _named(remote: dict[str, Any]) -> tuple[bool, list[Any], list[Any]]:
    """``(split, positions, blocks)`` of the jobs ``remote`` names: whether
    it lists them, and so has a place for a roll-up beside the list; the job
    each position names (none for a lost one); and the block each job's own
    ``instance_time`` goes on.

    ``run.jobs[]`` is not one: the run's history retains each job's block,
    reading included, and rebuilds that list from it on every report."""
    fleet, shards = remote.get("fleet"), remote.get("shards")
    if isinstance(fleet, list):
        return True, fleet, fleet
    if isinstance(shards, list):
        # A split deck run: the shard summary names the job, and its
        # ``remote`` is that job's block.
        blocks = [s.get("remote") if isinstance(s, dict) else None for s in shards]
        return True, shards, blocks
    return False, [remote], [remote]  # unsplit: the block is the one job's


def _job_states(positions: list[Any], blocks: list[Any]) -> dict[str, Any]:
    """The last observed state of each job ``positions`` name, by job id."""
    states: dict[str, Any] = {}
    for position, block in zip(positions, blocks, strict=True):
        job_id = _job_id(position)
        if job_id is not None:
            # The job's own state: a deck shard's summary has another.
            state = block.get("state") if isinstance(block, dict) else None
            states[job_id] = states.get(job_id) or state
    return states


def attach(
    remote: Any,
    *,
    resolve: Callable[[], BatchConfig] | None = None,
    runner: remote_transport.CommandRunner | None = None,
    only: frozenset[str] | None = None,
) -> _Jobs | None:
    """Write ``instance_time`` onto a batch report's ``environment.remote``,
    in place: on the one job's block, or on every ``fleet[]`` /
    ``shards[].remote`` block with a roll-up beside the list. Each job's
    ledger is read once, where the configuration
    ``resolve`` returns says the fleet keeps it; without one no ledger is
    located. Never raises; a block that names no batch job is left alone.

    ``only`` limits the read to the jobs this invocation followed. A job
    named beside them keeps its block as it is and counts as unknown in the
    roll-up, and when none of the named jobs was followed nothing is read,
    resolved or written: the report stays as the run recorded it. An
    interrupted client reads nothing either.

    Returns the jobs ``remote`` names with their readings, ``None`` when it
    wrote nothing."""
    if not isinstance(remote, dict):
        return None
    split, positions, blocks = _named(remote)
    states = _job_states(positions, blocks)
    wanted = {j: s for j, s in states.items() if only is None or j in only}
    if not wanted:
        return None
    read = _read_ledgers(wanted, resolve, runner, bool(remote.get("interrupted")))
    jobs: _Jobs = []
    for position, block in zip(positions, blocks, strict=True):
        job_id = _job_id(position)
        if job_id is None:
            jobs.append(None)
            continue
        reading = read.get(job_id)
        jobs.append((job_id, reading or unknown_job(NOT_FOLLOWED)))
        if reading is not None and isinstance(block, dict):
            block[FIELD] = copy.deepcopy(reading)
    if split:
        remote[FIELD] = copy.deepcopy(summarize_jobs(jobs))
    return jobs


def with_run_total(
    environment: dict[str, Any] | None,
    current: _Jobs | None,
    run_jobs: list[dict[str, Any]],
    *,
    from_start: bool = True,
    unattributed: int = 0,
    lost: bool = False,
) -> dict[str, Any] | None:
    """A ``--resume`` report's ``environment.remote`` with the sum over the
    whole run at ``instance_time``, not over this invocation's jobs alone.

    ``current`` is what :func:`attach` returned and ``run_jobs`` the run's
    jobs, each with the reading the invocation that followed it kept. The
    jobs the report lists keep their positions and the run's other jobs come
    after them. One with no reading is unknown. ``unattributed`` units ran
    under no named job, a run not observed ``from_start`` may have had more
    jobs, and a ``lost`` one is known to be missing: no such sum is a total.

    One job that is the whole run keeps its own block there. A replay
    (``current`` is ``None``) stays as the run recorded it."""
    remote = environment or {}
    if current is None and FIELD in remote:
        return environment
    split, positions, _ = _named(remote)
    kept = {row["job_id"]: reading_of(row) for row in run_jobs}
    if current is None:
        if not any(kept.values()):
            return environment  # recorded before any reading was
        current = [
            None if job_id is None else (job_id, unknown_job(NOT_FOLLOWED))
            for job_id in map(_job_id, positions)
            if split or job_id is not None  # an unsplit block may name no job
        ]
    named = {job[0] for job in current if job is not None}
    others = [job_id for job_id in kept if job_id not in named]
    if not (split or others or unattributed or lost):
        return environment
    jobs: _Jobs = []
    for job in [*current, *((job_id, unknown_job(NOT_FOLLOWED)) for job_id in others)]:
        if job is None:
            jobs.append(None)
            continue
        job_id, reading = job
        followed = None if reading["reason"] == NOT_FOLLOWED else reading
        jobs.append((job_id, better_reading(followed, kept.get(job_id)) or reading))
    total = summarize_jobs(jobs, covered=from_start and not unattributed and not lost)
    result = {**remote, FIELD: copy.deepcopy(total)}
    if isinstance(remote.get("fleet"), list):
        result["fleet"] = [_own_reading(entry, kept) for entry in remote["fleet"]]
    return result


def _own_reading(entry: Any, kept: dict[str, dict[str, Any] | None]) -> Any:
    """A ``fleet[]`` entry without another report's roll-up: a completed
    single-job report restored as an entry may carry one."""
    if not isinstance(entry, dict) or FIELD not in entry or reading_of(entry):
        return entry
    own = {key: value for key, value in entry.items() if key != FIELD}
    reading = kept.get(entry.get("job_id", ""))
    return own if reading is None else {**own, FIELD: copy.deepcopy(reading)}


def _read_ledgers(
    states: dict[str, Any],
    resolve: Callable[[], BatchConfig] | None,
    runner: remote_transport.CommandRunner | None,
    interrupted: bool = False,
) -> dict[str, dict[str, Any]]:
    """The reading of each job in ``states``, by job id. Never raises."""
    try:
        return _read_all(states, resolve, runner, interrupted)
    except Exception:  # accounting never decides a run
        return {job_id: unknown_job("ledger_unreadable") for job_id in states}


def _read_all(
    states: dict[str, Any],
    resolve: Callable[[], BatchConfig] | None,
    runner: remote_transport.CommandRunner | None,
    interrupted: bool = False,
) -> dict[str, dict[str, Any]]:
    if interrupted:  # a stopped client ends; it does not start new reads
        return {job_id: unknown_job("ledger_read_skipped") for job_id in states}
    config: BatchConfig | None = None
    if resolve is not None:
        try:
            config = resolve()
        except Exception:  # an unresolvable ledger is an unknown time
            config = None
    reader = _Reader(runner)

    def one(job_id: str) -> dict[str, Any]:
        return reader.read(config, job_id, states[job_id])

    ids = list(states)
    if len(ids) <= 1:
        return {job_id: one(job_id) for job_id in ids}
    with ThreadPoolExecutor(max_workers=min(_READ_WORKERS, len(ids))) as pool:
        return dict(zip(ids, pool.map(one, ids), strict=True))


def _resolver(request: dict[str, Any]) -> Callable[[], BatchConfig]:
    def resolve() -> BatchConfig:
        from . import sim_batch  # deferred: its own imports reach this module

        return sim_batch.resolve_batch_config(
            request,
            corner_count=1,
            timeout_s=1.0,
            check_runner=False,
            check_budget_ceiling=False,
        )

    return resolve


def attach_remote(remote: Any, request: dict[str, Any], backend: Any) -> _Jobs | None:
    """:func:`attach` for a corner grid's ``environment.remote``, limited to
    the jobs this invocation followed (:func:`note_followed`). Any backend
    but ``batch`` is left alone. The ledger is read where ``request`` says
    the fleet is: the location those jobs were submitted to and followed at."""
    followed = _take_followed()
    if backend != "batch":
        return None
    return attach(remote, resolve=_resolver(request), only=followed)


def attached(
    report: dict[str, Any],
    request: dict[str, Any],
    backend: Any,
    outdir: str | None = None,
) -> dict[str, Any]:
    """``report`` with ``instance_time`` on its ``environment.remote``, for a
    deck list or a command list: every job such a ``batch`` report names is
    one this invocation followed. A deck list's ``--resume`` also counts the
    jobs recorded under ``outdir`` and the units it restored: no reading of
    those is kept, so the sum says ``partial``."""
    environment = report.get("environment")
    if backend != "batch" or not isinstance(environment, dict):
        return report
    remote = environment.get("remote")
    jobs = attach(remote, resolve=_resolver(request))
    resume = environment.get("resume")
    if jobs is not None and outdir is not None and isinstance(resume, dict):
        environment["remote"] = with_run_total(
            remote,
            jobs,
            [{"job_id": job_id} for job_id in _earlier_deck_jobs(outdir)],
            unattributed=len(_restored_elsewhere(resume, remote)),
        )
    return report


def _earlier_deck_jobs(outdir: str) -> list[str]:
    """The jobs earlier invocations of a deck list launched, those given up on
    included, as its job records name them. One that was only submitted never
    had an instance."""
    from .sim_decks_jobs import _earlier_jobs  # deferred: it imports sim_batch

    try:
        kept, abandoned = _earlier_jobs(outdir)
    except Exception:  # accounting never decides a run
        return []
    ids = [
        job.job_id
        for job in kept
        if job.launched_at or job.entry.get("state") not in ("pending", "submitted")
    ]
    return list(dict.fromkeys([*ids, *abandoned]))


def _restored_elsewhere(resume: dict[str, Any], remote: Any) -> set[str]:
    """The restored units no listed shard ran. A capacity retry restores the
    units of shards its report still lists."""
    shards = remote.get("shards") if isinstance(remote, dict) else None
    listed = {
        unit_id
        for shard in (shards if isinstance(shards, list) else [])
        if isinstance(shard, dict)
        for unit_id in shard.get("unit_ids") or []
    }
    return set(resume.get("resumed_ids") or []) - listed
