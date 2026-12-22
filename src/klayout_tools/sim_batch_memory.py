"""Pre-submit instance-memory assessment for ``backend: batch`` (issue #8457).

A batch request whose peak memory no fleet instance can hold used to be
discovered only after upload and launch, as an ``engine_killed``. Before
any S3 write, this module asks the fleet which instance types a launch
would be admitted to request -- 2am's read-only
``batch-fleet-provision.sh admission`` (2am#9011), one JSON document on
stdout whatever its exit status -- looks each admitted type's installed
memory up with one ``aws ec2 describe-instance-types`` call, and compares
both with the request's declared footprint.

**The demand** is ``pool x options.mem_per_worker_mb``, and the pool klt
can know is ``options.max_workers``: on ``batch`` the worker resolves the
pool on the instance (``$EDA_PHYSICAL_CORES``, then #8348's memory cap), so
an over-wide pool is a slowdown, not a kill -- only a footprint no instance
holds at *any* width is doomed. Unset, one worker is assessed and
``pool_basis`` says so. Without ``options.mem_per_worker_mb`` nothing here
runs and nothing is asked of the fleet: klt invents no default footprint
(#8348).

**"Fits"** (``basis: installed_memory``) means the type's installed memory
does not rule the demand out -- no 2 GiB headroom, no post-boot measurement
(that is the worker's own cap, #8348) -- and no message promises the job
will run.

**The policy** is the time ceiling's, ``request.batch.job_ceiling_check``:
``enforce`` refuses a demand no admitted type holds
(:data:`BATCH_INSTANCE_MEMORY_CODE`); ``warn`` and ``split`` -- splitting
units cannot change an instance's memory -- submit with a warning. A demand
that fits some types but not others is a warning in every mode: the fleet
may hand the job an undersized instance.

The refusal is made at the **declared** width, and its message says which
case it is: when even one worker exceeds every type, the kill is certain at
any width; when one worker fits but the declared pool does not, the message
names that requested pool and says the instance may run a narrower one --
it never calls a narrower job doomed.

**Every read fails open.** A capacity-refused preview (``launch`` says so
itself), an unreadable inventory, a document that is not the contract, or
a failed EC2 lookup records ``assessed: false`` with a short ``reason`` and
the submit proceeds on one stderr notice. The document describes the
inventory at query time and reserves nothing; ``launch`` re-runs the same
admission against a fresh read.

No static instance-memory table exists anywhere on this path: the memory
comes only from the EC2 lookup, so a type the fleet retires or re-sizes
cannot go stale silently here.

The two options are read from the request here, not carried on
:class:`~klayout_tools.sim_batch.BatchConfig`: that module and the contract
constants module are at their file-size ratchet, so this module owns the
refusal code and the basis token as well.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

from . import _warn, remote_transport, sim_batch
from ._jsonnum import is_int
from .sim_errors import SimError
from .sim_memory_cap import validate_mem_per_worker_mb

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: Machine-readable ``error.code`` of the ``"enforce"`` refusal of a batch
#: request whose declared memory demand exceeds every admitted instance
#: type's installed memory -- the memory counterpart of
#: :data:`~klayout_tools.sim_batch_contract.BATCH_JOB_CEILING_CODE`.
BATCH_INSTANCE_MEMORY_CODE = "batch_instance_memory_exceeded"

#: ``environment.remote.job_ceiling.instance_memory.basis``: the assessment
#: compares the demand with each admitted type's *installed* memory, the
#: figure EC2 publishes -- no headroom, no post-boot measurement.
INSTANCE_MEMORY_BASIS = "installed_memory"

#: Read-only fleet commands get the same bound as ``status --json``
#: (:func:`sim_batch_fleet_status.list_fleet_jobs`); one EC2 describe is
#: far quicker.
_ADMISSION_TIMEOUT_S = 90.0
_MEMORY_LOOKUP_TIMEOUT_S = 60.0

#: ``admission``'s exit code -> the ``status`` its document must carry
#: (``infra/aws/batch-fleet.md``). Any other exit is the script's own
#: ``fail``: an ``error:`` line on stderr and nothing on stdout.
_ADMISSION_STATUS = {0: "admitted", 75: "capacity_refused", 1: "inventory_unavailable"}

#: The ``--query`` that reduces ``describe-instance-types`` to the two
#: fields the assessment needs, for every admitted type in one call.
_MEMORY_QUERY = "InstanceTypes[].{Type:InstanceType,Memory:MemoryInfo.SizeInMiB}"

#: ``job_ceiling.instance_memory.fits``: the demand fits every admitted
#: type, some of them, or none.
FITS_ALL, FITS_SOME, FITS_NONE = "all", "some", "none"

#: Successful reads, keyed by :func:`_cache_key`: a ``--batch-set`` whose
#: members share a fleet configuration makes one admission + EC2 read per
#: process, not one per :func:`~klayout_tools.sim_batch_plan.plan_batch_job`
#: call (preflight *and* submit, per member). A failed read is never cached,
#: so one transient failure does not silence the check for the rest of the
#: process. A cached ``observed_at`` is the original read's, so no report
#: implies a fresher read than it got. An entry holds immutable
#: ``(type, memory_mib)`` pairs, never dicts: every assessment, on any
#: ``--batch-set`` worker thread, builds its own candidate dicts from them, so
#: one member's ``fits`` can never overwrite another's.
_AdmittedMemory = tuple[tuple[str, int], ...]
_ADMISSION_CACHE: dict[tuple[str, ...], tuple[_AdmittedMemory, str]] = {}


class _Unavailable(Exception):
    """The read could not be made: ``reason`` is the short token the
    assessment records, ``detail`` the failed command's own one-line
    explanation for the stderr notice (already redacted and bounded)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _cache_key(config: BatchConfig) -> tuple[str, ...]:
    return (
        config.provision_script,
        config.aws_binary,
        config.profile,
        config.region or "",
        config.image_profile or "sim",
        # The capacity is an admission input (below): a Spot assessment must
        # never answer for an on-demand request, nor the reverse (issue #10198).
        config.capacity or "spot",
    )


def _admission_argv(config: BatchConfig) -> list[str]:
    """``batch-fleet-provision.sh admission`` for the job ``launch`` would
    submit: the resolved image profile (``launch`` derives one from the
    staged ``job.json``, which a preview has none of), one instance, and
    the ``--profile``/``--region`` ``launch`` gets. An on-demand job asks
    for ``--capacity on-demand``, so the preview skips the Spot vCPU bounds
    as its ``launch`` does (2am#6382; the instance cap and the daily budget
    still apply). A Spot job passes no ``--capacity`` -- klt stages none,
    so the preview takes the script's ``spot`` default as that ``launch``
    does."""
    on_demand = (
        ["--capacity", config.capacity] if config.capacity == "on-demand" else []
    )
    argv = [
        config.provision_script,
        "admission",
        "--image-profile",
        config.image_profile or "sim",
        "--instances",
        "1",
        *on_demand,
        "--profile",
        config.profile,
    ]
    if config.region:
        argv += ["--region", config.region]
    return argv


def _memory_argv(config: BatchConfig, types: list[str]) -> list[str]:
    return sim_batch._aws_argv(
        config,
        "ec2",
        "describe-instance-types",
        "--instance-types",
        *types,
        "--query",
        _MEMORY_QUERY,
        "--output",
        "json",
    )


def _detail(text: str, config: BatchConfig) -> str:
    """The failed command's first non-empty line, the bucket redacted (a
    notice can be pasted into a report, #3890) and bounded. Applied to the
    admission document's ``reason`` too: the fleet's own sentence can name
    the bucket."""
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line.replace(config.bucket, "<bucket>")[:200]
    return ""


def _admission(
    config: BatchConfig, run: remote_transport.CommandRunner
) -> tuple[list[str], str]:
    """Run ``admission``: the admitted types in the fleet's table order and
    the document's ``observed_at``. The document is parsed on every
    contracted exit status, because the refusal statuses carry their
    ``reason`` in it."""
    try:
        result = run(_admission_argv(config), _ADMISSION_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError, UnicodeError) as exc:
        raise _Unavailable("admission_failed", _detail(str(exc), config)) from exc
    stderr_detail = _detail(result.stderr or "", config)
    expected = _ADMISSION_STATUS.get(result.returncode)
    if expected is None:
        raise _Unavailable("admission_failed", stderr_detail)
    try:
        document = json.loads(result.stdout or "")
    except ValueError as exc:
        raise _Unavailable("admission_invalid", stderr_detail) from exc
    if not isinstance(document, dict) or document.get("status") != expected:
        raise _Unavailable("admission_invalid", stderr_detail)
    if expected != "admitted":
        reason = document.get("reason")
        raise _Unavailable(
            expected,
            _detail(reason, config)
            if isinstance(reason, str) and reason.strip()
            else stderr_detail,
        )
    rows = document.get("instance_types")
    observed_at = document.get("observed_at")
    if (
        not isinstance(rows, list)
        or not rows
        or not isinstance(observed_at, str)
        or not observed_at
    ):
        raise _Unavailable("admission_invalid", stderr_detail)
    types: list[str] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("type"), str)
            or not row["type"]
        ):
            raise _Unavailable("admission_invalid", stderr_detail)
        types.append(row["type"])
    return list(dict.fromkeys(types)), observed_at


def _memory_lookup(
    config: BatchConfig, run: remote_transport.CommandRunner, types: list[str]
) -> _AdmittedMemory:
    """One ``describe-instance-types`` for every admitted type:
    ``((type, memory_mib), ...)`` in ``types`` order. A type the lookup does
    not answer for fails the whole read rather than shrinking the candidate
    set, which could turn a fitting demand into a refusal."""
    invalid = "invalid ec2 describe-instance-types output"
    try:
        result = run(_memory_argv(config, types), _MEMORY_LOOKUP_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError, UnicodeError) as exc:
        raise _Unavailable("memory_lookup_failed", _detail(str(exc), config)) from exc
    if result.returncode != 0:
        raise _Unavailable("memory_lookup_failed", _detail(result.stderr or "", config))
    try:
        rows = json.loads(result.stdout or "")
    except ValueError as exc:
        raise _Unavailable("memory_lookup_failed", invalid) from exc
    if not isinstance(rows, list):
        raise _Unavailable("memory_lookup_failed", invalid)
    memory: dict[str, int] = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("Type"), str)
            or not is_int(row.get("Memory"))
            or row["Memory"] <= 0
        ):
            raise _Unavailable("memory_lookup_failed", invalid)
        memory[row["Type"]] = row["Memory"]
    if any(entry not in memory for entry in types):
        raise _Unavailable(
            "memory_lookup_failed",
            "ec2 describe-instance-types omitted an admitted type",
        )
    return tuple((entry, memory[entry]) for entry in types)


def _admitted_memory(
    config: BatchConfig, run: remote_transport.CommandRunner
) -> tuple[_AdmittedMemory, str]:
    key = _cache_key(config)
    cached = _ADMISSION_CACHE.get(key)
    if cached is not None:
        return cached
    types, observed_at = _admission(config, run)
    read = (_memory_lookup(config, run, types), observed_at)
    _ADMISSION_CACHE[key] = read
    return read


def _warning(assessment: dict[str, Any]) -> str:
    """The message for a demand not every admitted type holds: the declared
    figure, the pool and where it came from, and the admitted range with its
    largest type -- never a promise that a fitting job will run."""
    candidates = assessment["candidates"]
    count = len(candidates)
    fitting = sum(candidate["fits"] for candidate in candidates)
    low = min(candidate["memory_mib"] for candidate in candidates)
    top = max(candidates, key=lambda candidate: candidate["memory_mib"])
    demand = (
        f"{assessment['required_mib']:g} MiB (options.mem_per_worker_mb "
        f"{assessment['mem_per_worker_mb']:g} MiB x {assessment['pool']} "
        "worker(s), "
    )
    demand += (
        "from options.max_workers)"
        if assessment["pool_basis"] == "options.max_workers"
        else "options.max_workers unset: one worker, the lower bound)"
    )
    admitted = (
        f"{count} instance types the fleet admits for this job "
        f"({low:g} to {top['memory_mib']:g} MiB installed, largest "
        f"{top['type']} at {top['memory_mib']:g} MiB)"
    )
    if not fitting:
        exceeds = (
            f"batch memory demand {demand} exceeds the installed memory of "
            f"every one of the {admitted}"
        )
        if assessment["mem_per_worker_mb"] > top["memory_mib"]:
            # One worker alone does not fit, so no pool width can: the only
            # case the assessment can call a certain kill.
            return (
                f"{exceeds}; even one worker "
                f"({assessment['mem_per_worker_mb']:g} MiB) exceeds the "
                "largest, so the job would be OOM-killed after launch at any "
                "pool width -- lower options.mem_per_worker_mb or ask for a "
                "memory-rich instance pool"
            )
        # One worker fits but the requested width does not. The pool the
        # instance runs is its own to size (the memory cap lowers it to what
        # the instance holds), so this is a statement about the *requested*
        # width, never a promise that a narrower job is killed.
        return (
            f"{exceeds}; the requested pool of {assessment['pool']} workers "
            "fits none of them, though one worker does and the instance may "
            "run a narrower pool than requested -- lower options.max_workers "
            "or options.mem_per_worker_mb so the requested width fits, or "
            "ask for a memory-rich instance pool"
        )
    return (
        f"batch memory demand {demand} exceeds the installed memory of "
        f"{count - fitting} of the {admitted}: the job may receive an "
        "undersized instance that the requested pool does not fit -- lower "
        "options.mem_per_worker_mb or options.max_workers to fit every type; "
        "the admitted set is the one at query time, not a reservation"
    )


def assess_instance_memory(
    config: BatchConfig,
    request: dict[str, Any] | None,
    *,
    runner: remote_transport.CommandRunner | None = None,
    quiet: bool = False,
) -> dict[str, Any] | None:
    """The ``environment.remote.job_ceiling.instance_memory`` assessment
    (issue #8457), or ``None`` when there is no request to read
    ``options.mem_per_worker_mb`` from, or the request declares none -- in
    which case nothing is asked of the fleet. An unavailable read is
    announced here, once, as a stderr notice unless ``quiet``;
    :func:`enforce_instance_memory` acts on the result.

    ``request`` is the request the fleet admission describes: its
    ``options`` carry the declared demand (``max_workers`` already holding a
    ``--max-workers`` override, #8348). Both commands go through ``runner``
    (``sim_batch._run_subprocess`` by default), so no test ever reaches the
    real ``aws`` CLI or fleet script.
    """
    options = (request or {}).get("options") or {}
    mem_per_worker_mb = validate_mem_per_worker_mb(options.get("mem_per_worker_mb"))
    if mem_per_worker_mb is None:
        return None
    max_workers = options.get("max_workers")
    if max_workers is not None and not (is_int(max_workers) and max_workers > 0):
        raise SimError("options.max_workers must be a positive integer")
    pool = max_workers if max_workers is not None else 1
    assessment: dict[str, Any] = {
        "assessed": False,
        "basis": INSTANCE_MEMORY_BASIS,
        "check": config.job_ceiling_check,
        "mem_per_worker_mb": mem_per_worker_mb,
        "pool": pool,
        "pool_basis": "options.max_workers"
        if max_workers is not None
        else "default_one",
        "required_mib": pool * mem_per_worker_mb,
    }
    run = runner if runner is not None else sim_batch._run_subprocess
    try:
        admitted, observed_at = _admitted_memory(config, run)
    except _Unavailable as exc:
        assessment["reason"] = exc.reason
        if not quiet:
            detail = f": {exc.detail}" if exc.detail else ""
            _warn.warn(
                f"klt sim: notice: options.mem_per_worker_mb="
                f"{mem_per_worker_mb:g} was not assessed against the fleet's "
                f"instances ({exc.reason}{detail}); submitting without the "
                "instance-memory check"
            )
        return assessment
    # Fresh dicts per call: the cached pairs are shared across calls and
    # threads, and a candidate's ``fits`` is this assessment's own verdict.
    candidates = [
        {
            "type": entry_type,
            "memory_mib": memory_mib,
            "fits": assessment["required_mib"] <= memory_mib,
        }
        for entry_type, memory_mib in admitted
    ]
    fitting = sum(candidate["fits"] for candidate in candidates)
    assessment.update(assessed=True, candidates=candidates, observed_at=observed_at)
    if fitting == len(candidates):
        assessment["fits"] = FITS_ALL
    else:
        assessment["fits"] = FITS_SOME if fitting else FITS_NONE
        assessment["warning"] = _warning(assessment)
    return assessment


def enforce_instance_memory(assessment: dict[str, Any], *, quiet: bool = False) -> None:
    """Act on :func:`assess_instance_memory`'s result before any S3 write,
    as ``sim_batch._enforce_job_ceiling`` acts on the time ceiling: a demand
    no admitted type holds raises :data:`BATCH_INSTANCE_MEMORY_CODE` under
    ``enforce``, and warns under ``warn`` and ``split`` alike (splitting
    units cannot change an instance's memory); a demand that fits only some
    types warns in every mode. A read that could not be made never refuses.

    ``quiet`` skips the warning itself, not just the print: a ``--format
    json`` warning deferred by :mod:`klayout_tools._warn` bypasses
    ``sys.stderr``, so ``plan_batch_job``'s stderr capture alone would let
    a ``--batch-set`` preflight announce what its submit announces again.
    """
    if not assessment["assessed"] or "warning" not in assessment:
        return
    warning = assessment["warning"]
    if assessment["fits"] == FITS_NONE and assessment["check"] == "enforce":
        raise SimError(
            f"backend 'batch' refused before submission: {warning} (or set "
            'request.batch.job_ceiling_check to "warn" to submit anyway)',
            code=BATCH_INSTANCE_MEMORY_CODE,
        )
    if not quiet:
        _warn.warn(f"klt sim: warning: {warning}")
