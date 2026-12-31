"""The width of a deck-list worker pool: what the worker records, what the
client assumes before upload, and what a split merge may claim (issue #10710).

A batch deck-list job that omits ``options.max_workers`` ran on
``local-parallel``'s own default -- ``os.cpu_count() // 8``, about two decks
at a time on a 16-vCPU instance -- where ``sim.md`` promised the corner
job's one-worker-per-physical-core pool. The deck job command now asks for
the same ``--max-workers "$EDA_PHYSICAL_CORES"``
(:func:`sim_batch_contract_jobspec.physical_cores_worker_flag`), and the
pool no longer has to be inferred from unit durations:

- **Recorded.** Before its first unit starts, the ``local-parallel`` runner
  of a batch deck job writes ``pool.json`` -- the pool block its report
  would carry -- into the directory :data:`POOL_RECORD_DIR_ENV` names, the
  job's own ``$EDA_OUTPUT_DIR``. Never into ``--outdir``: every name there
  may be a unit's directory or the caller's own file. The harness uploads it
  with the rest of the job's output, so a job killed before ``klt sim``
  publishes its report still says how wide its pool was, and
  :func:`read_pool_record` gives a collected-but-unreported job that block
  back (:func:`sim_decks_collect.recover_failed`). The same record carries
  the launch configuration -- ``threads_per_worker`` and ``ngspice_init``
  (:mod:`sim_decks_launch`, issue #11552) -- under :data:`LAUNCH_RECORD_KEY`,
  and :func:`read_launch_record` gives that back the same way.
- **Assumed.** The client cannot see the job instance's pool. Before any
  upload, :func:`deck_pool_width_warning` estimates the list's wall time on
  an assumed width and warns when the per-deck ``timeout_s`` budgets can
  outlast a stated ``batch.job_timeout_s``. Advisory only: the ceiling
  assessment stays serial and independent of it.
- **Summarised.** A split report keeps each shard's observed width
  (``environment.remote.shards[].max_workers``) and claims a run-level
  ``environment.max_workers`` only when every shard observed the same one
  (:func:`common_pool_width`).

Imports nothing from the deck runner itself: :mod:`sim_decks`,
:mod:`sim_decks_batch`, :mod:`sim_decks_collect`, :mod:`sim_decks_split` and
:mod:`sim_batch_plan` import this module at load time.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from . import _warn
from ._jsonnum import is_finite_number, is_int
from .sim_batch_contract_worker import bounded_ngspice_init, bounded_threads_per_worker
from .sim_decks_timeout import unit_budget_s

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: Run-level pool record: the ``local-parallel`` runner writes it before its
#: first unit starts, so a job killed before ``klt sim`` publishes its report
#: still says how wide its pool was (issue #10710).
POOL_RECORD_FILENAME = "pool.json"

#: The record's key for the launch configuration (issue #11552): the
#: ``threads_per_worker`` / ``ngspice_init`` a report carries under
#: ``environment``, in the same shapes, so a killed job also says how it
#: pinned its units.
LAUNCH_RECORD_KEY = "launch"

#: The directory the record goes to, set by the batch deck job command
#: (:func:`sim_decks_batch._deck_batch_command`) to the job's own output root.
#: Unset -- any run a caller starts directly -- means no record.
POOL_RECORD_DIR_ENV = "KLT_SIM_POOL_RECORD_DIR"

#: Bumped only when the record's shape changes incompatibly; a record
#: carrying any other value is not read.
POOL_RECORD_VERSION = 1

#: Exported by 2am's harness on a job instance (from lscpu) and consumed by
#: the generated worker command
#: (:func:`sim_batch_contract_jobspec.physical_cores_worker_flag`). Read on
#: the *submitting* host only to estimate the pool before upload.
PHYSICAL_CORES_ENV = "EDA_PHYSICAL_CORES"

#: The pool assumed for a deck list that omits ``options.max_workers`` when
#: the submitting environment does not name :data:`PHYSICAL_CORES_ENV`: the
#: ``os.cpu_count() // 8`` fallback on a 16-vCPU instance, the one
#: ``docs/cli/sim.md`` states the batch defaults for (eight there when the
#: harness exports the variable, two when an older runner image has none).
REFERENCE_FALLBACK_WIDTH = 2

#: The pool-block keys a record may carry beside the unit ids, in report
#: order. ``max_workers`` is required; the other two are the memory cap's
#: (issue #8348) and present only when the request declared it.
_POOL_KEYS = ("max_workers", "mem_per_worker_mb", "memory_cap")


def _unit_ids(units: Sequence[dict[str, Any]]) -> list[str]:
    return [unit["id"] for unit in units]


def write_pool_record(
    record_dir: str,
    *,
    units: Sequence[dict[str, Any]],
    fields: dict[str, Any],
    launch: dict[str, Any] | None = None,
) -> bool:
    """Write ``<record_dir>/pool.json`` atomically (temp file + ``os.replace``,
    the discipline ``unit.json`` uses), so an interrupted run leaves either
    no record or a whole one. ``fields`` is the pool block the run's report
    carries under ``environment``; ``launch`` (issue #11552) the
    ``threads_per_worker`` / ``ngspice_init`` it carries there
    (:attr:`sim_decks_launch.Launch.environment`), omitted when the run has
    none; ``units`` (worker form) name the units the pool runs, in request
    order, so a record is never read as another run's.
    Returns whether a record is on disk. Never raises: a write failure costs
    only the width a lost report could have recovered."""
    record: dict[str, Any] = {
        "record_version": POOL_RECORD_VERSION,
        "unit_ids": _unit_ids(units),
        **fields,
    }
    if launch is not None:
        record[LAUNCH_RECORD_KEY] = launch
    final = os.path.join(record_dir, POOL_RECORD_FILENAME)
    temp = f"{final}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)
    except (OSError, TypeError, ValueError):
        try:
            os.remove(temp)
        except OSError:
            pass
        return False
    return True


def record_pool(
    backend: str,
    *,
    units: Sequence[dict[str, Any]],
    fields: dict[str, Any],
    launch: dict[str, Any] | None = None,
) -> None:
    """Write the record of the pool about to run ``units`` into the directory
    :data:`POOL_RECORD_DIR_ENV` names, for a ``local-parallel`` run inside a
    batch job -- the worker every off-host job re-invokes -- whose report a
    kill can take away, so the width survives a lost report (issue #10710)
    and so does the ``launch`` configuration riding the record (issue
    #11552). A run without the variable writes none: its report reaches its
    caller directly, so there is nothing to recover; nor does a serial
    ``local`` run or one with nothing to run."""
    record_dir = os.environ.get(POOL_RECORD_DIR_ENV)
    if backend != "local-parallel" or not units or not record_dir:
        return
    write_pool_record(record_dir, units=units, fields=fields, launch=launch)


def _valid_pool(record: dict[str, Any]) -> bool:
    """Whether a record's pool block is shaped like a report's: a positive
    integer ``max_workers``, and when present a positive finite
    ``mem_per_worker_mb`` and a ``memory_cap`` of integer ``workers`` /
    ``available_bytes``."""
    width = record.get("max_workers")
    if not (is_int(width) and width >= 1):
        return False
    per_worker = record.get("mem_per_worker_mb")
    if per_worker is not None and not (is_finite_number(per_worker) and per_worker > 0):
        return False
    cap = record.get("memory_cap")
    if cap is None:
        return True
    return (
        isinstance(cap, dict)
        and is_int(cap.get("workers"))
        and cap["workers"] >= 1
        and is_int(cap.get("available_bytes"))
    )


def _this_runs_record(
    job_output_root: str, units: Sequence[dict[str, Any]]
) -> dict[str, Any] | None:
    """The record in ``<job_output_root>/pool.json`` when it is this run's --
    it parses, is this record version and names exactly the ids of ``units``
    (worker form) in order -- so that neither block it carries can be read as
    another run's. ``None`` otherwise: no record (a runner image predating
    it, an uncollected job), another run's, or a malformed one."""
    try:
        with open(
            os.path.join(job_output_root, POOL_RECORD_FILENAME), encoding="utf-8"
        ) as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    version = record.get("record_version")
    if (
        not is_int(version)
        or version != POOL_RECORD_VERSION
        or record.get("unit_ids") != _unit_ids(units)
    ):
        return None
    return record


def read_pool_record(
    job_output_root: str, units: Sequence[dict[str, Any]]
) -> dict[str, Any] | None:
    """The pool block in ``<job_output_root>/pool.json`` when the record is
    this run's (:func:`_this_runs_record`) and :func:`_valid_pool` accepts its
    block, as the fields to spread under a report's ``environment``.
    ``None`` otherwise: no record, another run's, or a malformed one. The
    width is then unknown, never guessed from the request."""
    record = _this_runs_record(job_output_root, units)
    if record is None or not _valid_pool(record):
        return None
    return {key: record[key] for key in _POOL_KEYS if key in record}


def read_launch_record(
    job_output_root: str, units: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """The launch configuration in ``<job_output_root>/pool.json`` (issue
    #11552) as a report's ``remote.worker_environment`` carries it:
    ``{"threads_per_worker": <int | None>, "ngspice_init": <block | None>}``,
    the value a published report from the same run would carry -- an explicit
    pin and the automatic multi-unit pin alike. Read only from a record that
    is this run's (:func:`_this_runs_record`), each value through the bounded
    reader a collected report's goes by, so a malformed one is ``None``,
    never passed on. Both are ``None`` without a usable record or without a
    launch block in it -- a runner image predating it, outputs not collected:
    the pin is then unknown, never taken from the request."""
    record = _this_runs_record(job_output_root, units)
    launch = record.get(LAUNCH_RECORD_KEY) if record is not None else None
    if not isinstance(launch, dict):
        launch = {}
    return {
        "threads_per_worker": bounded_threads_per_worker(launch),
        "ngspice_init": bounded_ngspice_init(launch),
    }


def common_pool_width(shards: Sequence[dict[str, Any]]) -> int | None:
    """The ``environment.max_workers`` a merged split report may claim: the
    one width every shard observed (``shards[].max_workers``), or ``None``
    when they differ, when any is unknown, or when there is no shard -- so
    the first slice's width never passes for the whole run's."""
    widths = [shard.get("max_workers") for shard in shards]
    first = widths[0] if widths else None
    return (
        first
        if is_int(first) and all(is_int(w) and w == first for w in widths)
        else None
    )


def assumed_pool_width() -> tuple[int, str]:
    """The pool a deck-list worker is assumed to run when the request omits
    ``options.max_workers``, with the basis the advisory names: a positive
    integer :data:`PHYSICAL_CORES_ENV` in the submitting environment -- the
    variable the job command hands the worker, so a client running where the
    harness exports it (or mirroring it) estimates the pool it asks for --
    else :data:`REFERENCE_FALLBACK_WIDTH`, the fallback an image without the
    variable applies on the instance the docs state the default for."""
    raw = os.environ.get(PHYSICAL_CORES_ENV)
    if raw is not None and raw.strip():
        try:
            width = int(raw.strip(), 10)
        except ValueError:
            width = 0
        if width >= 1:
            return width, f"{PHYSICAL_CORES_ENV}={width} in the submitting environment"
    return REFERENCE_FALLBACK_WIDTH, (
        "the os.cpu_count() // 8 fallback on a 16-vCPU instance, which a runner "
        f"image without {PHYSICAL_CORES_ENV} applies"
    )


def budget_makespan_s(budgets: Sequence[float], width: int) -> float:
    """Seconds a pool of ``width`` workers needs when every deck uses its
    whole ``timeout_s`` budget: decks in request order on the least-loaded
    worker, the order the worker pool itself picks units in."""
    loads = [0.0] * max(1, width)
    for budget in budgets:
        index = min(range(len(loads)), key=loads.__getitem__)
        loads[index] += budget
    return max(loads, default=0.0)


def _explicit_width(request: dict[str, Any]) -> bool:
    return bool((request.get("options") or {}).get("max_workers"))


def _limit_description(bound_s: float, config: BatchConfig) -> str:
    if bound_s <= config.max_job_seconds:
        return f"the stated batch.job_timeout_s of {bound_s:g}s"
    return (
        f"the fleet's max_job_seconds of {config.max_job_seconds:g}s, which "
        f"caps the stated batch.job_timeout_s of {bound_s:g}s"
    )


def _remedy(
    budgets: Sequence[float], limit_s: float, bound_s: float, ceiling_s: float
) -> str:
    """The fixes, comma-joined: pin the narrowest pool whose estimate fits,
    raise the bound (only while the ceiling leaves room), or split."""
    # No pool narrower than the total budget over the limit can fit.
    needed = next(
        width
        for width in range(max(1, int(sum(budgets) // limit_s)), len(budgets) + 1)
        if budget_makespan_s(budgets, width) <= limit_s
    )
    fixes = [
        f"Set options.max_workers to at least {needed} (the narrowest pool "
        "whose estimate fits)"
    ]
    if bound_s <= ceiling_s:
        fixes.append(
            "raise batch.job_timeout_s (never above the fleet's max_job_seconds)"
        )
    fixes.append("split the list with batch.max_units_per_job")
    return ", ".join([*fixes[:-1], f"or {fixes[-1]}"])


def deck_pool_width_warning(
    units: list[dict[str, Any]],
    config: BatchConfig,
    request: dict[str, Any] | None = None,
) -> str | None:
    """The advisory for a deck list that omits ``options.max_workers`` under
    a stated ``batch.job_timeout_s`` (issue #10710), or ``None`` when there
    is nothing to say.

    The pool is then the job instance's to resolve, so the list's wall time
    is *estimated*: the decks' own ``timeout_s`` budgets spread over the
    assumed pool (:func:`assumed_pool_width`,
    :func:`budget_makespan_s`). When that estimate outlasts the bound the
    job is killed at -- the stated bound, or the fleet's ceiling when that
    is lower -- the warning names the assumed width and its basis, the
    limit, and the remedy. The estimate is conditional by construction: a
    deck usually finishes before its budget, so it is a bound, never a
    prediction.

    Advisory under every ``job_ceiling_check`` mode: it never refuses and
    never reaches the ``job_ceiling`` assessment, whose serial bound does not
    depend on it. Nothing is said when no bound is stated (the serial bound
    is then the limit and no pool width can outlast it), when ``request``
    states ``options.max_workers`` (the pool is the caller's, and
    ``pool_diagnostic`` reports a skew) or is unknown, or when a single deck's
    budget is over the limit (a job killed under that deck loses it at any
    width: the per-unit advisory of issue #8987 owns that case)."""
    bound_s = config.job_timeout_s
    if bound_s is None or request is None or _explicit_width(request):
        return None
    budgets = [unit_budget_s(unit) for unit in units]
    limit_s = min(bound_s, config.max_job_seconds)
    if not budgets or max(budgets) > limit_s:
        return None
    width, basis = assumed_pool_width()
    makespan_s = budget_makespan_s(budgets, width)
    if makespan_s <= limit_s:
        return None
    return (
        f"options.max_workers is unset for a deck list of {len(budgets)} "
        "unit(s), so the worker's pool is whatever the job instance resolves: "
        f"assuming {width} deck(s) at a time ({basis}), the decks' timeout_s "
        f"budgets can keep that pool busy for {math.ceil(len(budgets) / width)} "
        f"wave(s), about {makespan_s:g}s -- over "
        f"{_limit_description(bound_s, config)}, where a job still running is "
        "killed and every unit it holds is reported batch_job_timeout. The "
        "estimate holds only if every deck uses its whole budget: a deck "
        "usually finishes sooner, so it is a bound, not a prediction. "
        + _remedy(budgets, limit_s, bound_s, config.max_job_seconds)
    )


def announce_pool_width_warnings(
    slices: Sequence[list[dict[str, Any]]],
    config: BatchConfig,
    request: dict[str, Any] | None = None,
) -> None:
    """Print :func:`deck_pool_width_warning` to stderr for each planned job in
    ``slices`` that has one (deferred under ``--format json``, like every batch
    warning). Jobs that would say the same thing say it once."""
    warnings = (deck_pool_width_warning(units, config, request) for units in slices)
    for warning in dict.fromkeys(w for w in warnings if w is not None):
        _warn.warn(f"klt sim: warning: {warning}")
