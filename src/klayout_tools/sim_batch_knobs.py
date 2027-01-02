"""The ``request.batch`` knob resolvers, moved out of
:mod:`klayout_tools.sim_batch` (issue #6437), plus the request-only knob
validator the batch dry run runs before its host-dependent configuration
resolution.

Split out of :mod:`klayout_tools.sim_batch` to keep that module under its
per-file size ratchet (same shape as :mod:`klayout_tools.sim_batch_warn`
and :mod:`klayout_tools.sim_batch_job_timeout`, issue #5544's precedent
for a behaviour-preserving move). The bodies are unchanged except for two
changes to ``sim_batch`` that landed after this move was branched and are
carried forward here: the three finiteness guards (``max_job_seconds``,
``capacity_wait_s``, ``interrupted_grace_s``) go through
:func:`~klayout_tools._jsonnum.is_finite_number` (issue #6115), and
:class:`~klayout_tools.sim_errors.SimError` is imported once at module level
rather than inside each function.

Every resolver here reads only ``request.batch`` (plus, for
:func:`_resolve_max_job_seconds`, the ``$KLT_BATCH_MAX_JOB_SECONDS``
environment variable and the ``batch-fleet.env`` beside the provision
script, and for :func:`_resolve_capacity_wait_env`, the
``$KLT_BATCH_CAPACITY_WAIT_S`` environment variable, which are host config)
and raises :class:`~klayout_tools.sim.SimError` before any S3 write, never
warns, never touches the network -- which is what makes
:func:`_validate_batch_request_knobs` safe to call twice: once on the dry
run, before the host-dependent resolution, and again inside
:mod:`klayout_tools.sim_batch.resolve_batch_config`.
:func:`dry_run_batch_fields` echoes what the dry run resolved -- the
purchase model (:func:`_resolve_capacity`, issue #10198) and an explicit
launch limit -- as a report's ``batch`` object.

This module does not import :mod:`klayout_tools.sim_batch` at runtime
(only for typing), so :mod:`klayout_tools.sim_batch` can import it freely.
"""

from __future__ import annotations

import os
from typing import Any

from ._jsonnum import is_finite_number, is_int
from .sim_batch_contract import (
    BATCH_IMAGE_PROFILE_CODE,
    BATCH_MAX_CONCURRENT_CODE,
    DEFAULT_BATCH_MAX_JOB_SECONDS,
    DEFAULT_INTERRUPTED_GRACE_S,
    FLEET_CONFIG_FILENAME,
    FLEET_MAX_JOB_SECONDS_KEY,
    MAX_JOB_SECONDS_ENV,
    RUNNER_VERSION_CHECK_MODES,
    SIM_IMAGE_PROFILES,
)
from .sim_batch_image import _resolve_image_pointer_timeout_s
from .sim_batch_job_timeout import (
    _resolve_job_ceiling_check,
    _resolve_max_units_per_job,
    resolve_job_timeout_s,
    resolve_launch_timeout_s,
)
from .sim_errors import SimError


def _read_fleet_config(provision_script: str) -> dict[str, str]:
    """Best-effort read of 2am's ``batch-fleet.env`` sitting beside the
    resolved provision script.

    Deliberately *not* a shell evaluation: only literal ``KEY=value`` /
    ``KEY="value"`` lines are honored, anything interpolated (``$``/backtick)
    or malformed is skipped, and an unreadable/absent file yields ``{}``.
    This is a convenience source for non-secret fleet identifiers
    (bucket, jobs prefix, region, submit profile), never a credential path.
    """
    path = os.path.join(
        os.path.dirname(os.path.abspath(provision_script)), FLEET_CONFIG_FILENAME
    )
    values: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key.startswith("BATCH_") or "$" in value or "`" in value:
            continue
        values[key] = value
    return values


def _resolve_image_profile(
    batch_spec: dict[str, Any], profiles: tuple[str, ...] | None = SIM_IMAGE_PROFILES
) -> str | None:
    """An omitted selector takes ``profiles[0]`` -- for ``klt sim`` the
    fleet's default PDK-based image selection. ``profiles`` is the calling
    verb's vocabulary (issue #9421); anything outside it, ``sim``/``simlong``
    included, is refused before any S3 write. ``None`` is a verb whose
    ``job.json`` names no profile: nothing to resolve."""
    if not profiles:
        return None
    value = batch_spec.get("image_profile", profiles[0])
    if not isinstance(value, str) or value not in profiles:
        raise SimError(
            "request.batch.image_profile must be one of "
            f"{', '.join(profiles)} (got {value!r})",
            code=BATCH_IMAGE_PROFILE_CODE,
        )
    return value


#: The profiles whose whole-job ceiling is the fleet's shared
#: ``BATCH_MAX_JOB_SECONDS``. Every other profile reads its own
#: ``BATCH_<NAME>_MAX_JOB_SECONDS`` and requires it, so a newly accepted name
#: is refused rather than planned under the shared 3600 s (issue #10889).
_SHARED_CEILING_PROFILES = ("sim", "heavy")


def _positive_job_seconds(raw: Any) -> float | None:
    if isinstance(raw, str):
        try:
            raw = float(raw)
        except ValueError:
            return None
    return float(raw) if is_finite_number(raw) and raw > 0 else None


def _refuse_budget_above_profile_ceiling(
    source: str,
    label: str,
    budget_s: float,
    ceiling_s: float | None,
    fleet_key: str,
    image_profile: str | None,
) -> None:
    """Refuse a caller's budget above the selected image
    profile's configured ceiling, before any S3 write: a
    ``request.batch.max_job_seconds`` (issue #10328) or the
    ``$KLT_BATCH_MAX_JOB_SECONDS`` fallback (issue #10357) -- ``source`` is
    ``"request"`` or ``"env"`` and ``label`` names it in the error.

    Either is only the client's pre-submit budget: the fleet's harness kills
    the job at the profile's ``MaxJobSeconds``, which 2am's ``launch`` writes
    from ``fleet_key``, so a budget above it never raises the kill and only
    hides that the job cannot finish. The error names the source and its
    value, the profile and its configured limit, and carries
    :data:`BATCH_IMAGE_PROFILE_CODE` so a fleet-backed dry run re-raises it
    as the submit path's own refusal.

    Nothing is compared, and nothing is guessed, unless the fleet config
    states the limit for a sim or heavylong profile.
    """
    if image_profile not in SIM_IMAGE_PROFILES and image_profile != "heavylong":
        return
    if ceiling_s is None or budget_s <= ceiling_s:
        return
    budget_text = str(budget_s).removesuffix(".0")
    ceiling_text = str(ceiling_s).removesuffix(".0")
    noun = "field" if source == "request" else "variable"
    raise SimError(
        f"{label} {budget_text}s is above the "
        f"{image_profile!r} image profile's whole-job ceiling of {ceiling_text}s "
        f"({fleet_key} in {FLEET_CONFIG_FILENAME} beside the provision script): "
        f"the fleet kills the job at that ceiling whatever this {noun} says, so "
        f"it cannot raise it -- use at most {ceiling_text}s",
        code=BATCH_IMAGE_PROFILE_CODE,
    )


def _resolve_max_job_seconds(
    batch_spec: dict[str, Any],
    fleet: dict[str, str],
    image_profile: str | None = None,
    *,
    check_ceiling: bool = True,
) -> tuple[float, str]:
    """The fleet's whole-job ceiling and its provenance (issue #2833).

    Resolution order: ``request.batch.max_job_seconds`` (``"request"``),
    ``$KLT_BATCH_MAX_JOB_SECONDS`` (``"env"``), the selected profile’s ceiling in
    the ``batch-fleet.env`` beside the provision script (``"fleet_config"``,
    the value 2am's ``launch`` tags the instance with), else
    :data:`DEFAULT_BATCH_MAX_JOB_SECONDS` (``"default"``, the harness's own
    fallback). A present but not positive-finite number is a SimError
    naming its source, raised before any S3 write, never a silent fall
    through to a less specific source. A profile outside
    :data:`_SHARED_CEILING_PROFILES` requires its own fleet key, whatever
    budget the caller states: for ``simxlong`` and ``heavylong`` a positive
    finite number, for ``simlong`` a nonblank value.

    A request or environment value above the selected profile's configured
    ceiling is refused by :func:`_refuse_budget_above_profile_ceiling`
    (issues #10328, #10357); an equal or lower one is the pre-submit budget
    as before, and a request value wins before the environment is read.
    ``check_ceiling=False`` skips that one refusal, for a caller that only
    reads or cancels jobs already submitted.

    Moved from :mod:`klayout_tools.sim_batch` (issue #6437) so its size
    ratchet stays green; re-imported there under the same name. Unchanged
    by the move apart from the module-level ``SimError`` import and the
    finiteness guard, which is
    :func:`~klayout_tools._jsonnum.is_finite_number` (issue #6115) rather
    than the pre-#6115 four-clause ``math.isfinite`` test.
    """
    fleet_key = FLEET_MAX_JOB_SECONDS_KEY
    if image_profile is not None and image_profile not in _SHARED_CEILING_PROFILES:
        fleet_key = f"BATCH_{image_profile.upper()}_MAX_JOB_SECONDS"
    raw_ceiling = fleet.get(fleet_key, "").strip()
    fleet_ceiling = _positive_job_seconds(raw_ceiling)
    # `simlong` keeps its first rule: only an absent or blank key refuses it.
    unusable = not raw_ceiling if image_profile == "simlong" else fleet_ceiling is None
    if fleet_key != FLEET_MAX_JOB_SECONDS_KEY and unusable:
        raise SimError(
            f"request.batch.image_profile {image_profile!r} requires {fleet_key} "
            f"in {FLEET_CONFIG_FILENAME} beside the provision script "
            "to be a positive number of seconds",
            code=BATCH_IMAGE_PROFILE_CODE,
        )
    candidates: tuple[tuple[str, str, Any], ...] = (
        ("request", "request.batch.max_job_seconds", batch_spec.get("max_job_seconds")),
        ("env", f"${MAX_JOB_SECONDS_ENV}", os.environ.get(MAX_JOB_SECONDS_ENV)),
        (
            "fleet_config",
            f"{fleet_key} in {FLEET_CONFIG_FILENAME}",
            raw_ceiling,
        ),
    )
    for source, label, raw in candidates:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        value = _positive_job_seconds(raw)
        if value is None:
            raise SimError(
                f"{label} must be a positive number of seconds (got {raw!r})",
                code=BATCH_IMAGE_PROFILE_CODE
                if source == "fleet_config" and fleet_key != FLEET_MAX_JOB_SECONDS_KEY
                else None,
            )
        if check_ceiling and source != "fleet_config":
            _refuse_budget_above_profile_ceiling(
                source, label, value, fleet_ceiling, fleet_key, image_profile
            )
        return value, source
    return DEFAULT_BATCH_MAX_JOB_SECONDS, "default"


def _resolve_max_launch_attempts(batch_spec: dict[str, Any]) -> int | None:
    """The fleet accepts one to nine decimal digits for a paid-launch limit."""
    if "max_launch_attempts" not in batch_spec:
        return None
    value = batch_spec["max_launch_attempts"]
    if not is_int(value) or not 1 <= value <= 999_999_999:
        raise SimError(
            "request.batch.max_launch_attempts must be an integer from 1 through "
            f"999,999,999 (got {value!r})",
            code="batch_launch_attempts_invalid",
        )
    return value


#: The fleet's two purchase models (``job.json``'s ``capacity``, 2am#7149):
#: ``spot`` is the default -- cheap, and reclaimable -- and ``on-demand`` runs
#: the same profile on capacity Spot cannot reclaim, priced from
#: ``BATCH_ONDEMAND_RATES`` and outside the Spot vCPU budget (issue #10198).
BATCH_CAPACITIES = ("spot", "on-demand")
DEFAULT_BATCH_CAPACITY = "spot"

#: Machine-readable ``error.code`` of a ``request.batch.capacity`` that is
#: not one of :data:`BATCH_CAPACITIES`.
BATCH_CAPACITY_CODE = "batch_capacity_invalid"


def _resolve_capacity(batch_spec: dict[str, Any]) -> str:
    """``request.batch.capacity`` (issue #10198): ``"spot"`` (the default) or
    ``"on-demand"``, else :class:`~klayout_tools.sim.SimError` before any S3
    write. An omitted key is Spot; a present key must be one of the two exact
    strings, so ``None``, a number, a bool or a container is refused rather
    than read as the default."""
    value = batch_spec.get("capacity", DEFAULT_BATCH_CAPACITY)
    if not isinstance(value, str) or value not in BATCH_CAPACITIES:
        raise SimError(
            "request.batch.capacity must be one of "
            f"{', '.join(BATCH_CAPACITIES)} (got {value!r})",
            code=BATCH_CAPACITY_CODE,
        )
    return value


def dry_run_batch_fields(batch_spec: dict[str, Any]) -> dict[str, Any]:
    """The ``batch`` object of a ``klt sim --dry-run`` report: the resolved
    capacity (issue #10198) and an explicit launch limit, resolved from the
    request alone so a host without fleet configuration reports what the
    submit would stage. The knobs were validated already, by
    :func:`_validate_batch_request_knobs` or ``resolve_batch_config``."""
    fields: dict[str, Any] = {"capacity": _resolve_capacity(batch_spec)}
    limit = _resolve_max_launch_attempts(batch_spec)
    if limit is not None:
        fields["max_launch_attempts"] = limit
    return fields


def _resolve_max_concurrent_jobs(batch_spec: dict[str, Any]) -> int | None:
    """``request.batch.max_concurrent_jobs`` (issue #3914): a positive integer
    bound on the shard jobs in flight at once, else
    :class:`~klayout_tools.sim.SimError` before any S3 write.

    Moved from :mod:`klayout_tools.sim_batch` (issue #6437) so its size
    ratchet stays green; re-imported there under the same name. Unchanged
    by the move apart from the module-level ``SimError`` import."""
    value = batch_spec.get("max_concurrent_jobs")
    if value is None:
        return None
    if not is_int(value) or value < 1:
        raise SimError(
            "request.batch.max_concurrent_jobs must be a positive integer "
            f"(got {value!r})",
            code=BATCH_MAX_CONCURRENT_CODE,
        )
    return value


def _resolve_runner_version_check(batch_spec: dict[str, Any]) -> str:
    """``request.batch.runner_version_check``: ``"enforce"`` (default) or
    ``"warn"``, else :class:`~klayout_tools.sim.SimError` before any S3 write.

    Moved from :mod:`klayout_tools.sim_batch` (issue #6437) so its size
    ratchet stays green; re-imported there under the same name. Unchanged
    by the move apart from the module-level ``SimError`` import."""
    value = batch_spec.get("runner_version_check", "enforce")
    if value not in RUNNER_VERSION_CHECK_MODES:
        raise SimError(
            "request.batch.runner_version_check must be one of "
            f"{', '.join(repr(m) for m in RUNNER_VERSION_CHECK_MODES)} "
            f"(got {value!r})"
        )
    return value


def resolve_capacity_wait_s(batch_spec: dict[str, Any]) -> float:
    """``request.batch.capacity_wait_s``: a finite, non-negative number of
    seconds (default ``0``), else :class:`~klayout_tools.sim.SimError` --
    raised from :func:`~klayout_tools.sim_batch.resolve_batch_config`,
    i.e. before any S3 write.

    A ``bool`` is refused even though it is an ``int`` subclass: ``true``
    reading as "wait one second" is never what a request author meant.

    Request only: the environment default below is layered on by
    :meth:`klayout_tools.sim_batch_capacity.CapacityWait.resolve`, and other
    verbs' launches resolve their flag through this function unchanged.

    Moved from :mod:`klayout_tools.sim_batch` (issue #6437) so its size
    ratchet stays green; re-imported there under the same name. Unchanged
    by the move apart from the module-level ``SimError`` import and the
    finiteness guard, which is
    :func:`~klayout_tools._jsonnum.is_finite_number` (issue #6115) rather
    than the pre-#6115 four-clause ``math.isfinite`` test."""
    value = batch_spec.get("capacity_wait_s", 0)
    if not is_finite_number(value) or value < 0:
        raise SimError(
            "request.batch.capacity_wait_s must be a non-negative number of "
            f"seconds (got {value!r})"
        )
    return float(value)


#: Default for ``batch.capacity_wait_s``, for ``klt sim`` launches only
#: (issue #9930): a harness that drives ``klt sim`` from many repositories
#: sets the wait once per environment instead of passing
#: ``--wait-for-capacity`` everywhere. Host config like ``MAX_JOB_SECONDS_ENV``,
#: with no fleet-config counterpart: after it comes the ``0`` default.
CAPACITY_WAIT_ENV = "KLT_BATCH_CAPACITY_WAIT_S"


def _resolve_capacity_wait_env() -> float | None:
    """``$KLT_BATCH_CAPACITY_WAIT_S``: the environment's default capacity-wait
    budget for ``klt sim`` batch launches (issue #9930).

    ``None`` when the variable is unset or blank. A set value must be a
    finite, non-negative number of seconds, else
    :class:`~klayout_tools.sim.SimError` naming the variable, raised before
    any S3 write and never a silent fall-through to ``0``. Only the value
    that gets *selected* is validated: :meth:`CapacityWait.resolve
    <klayout_tools.sim_batch_capacity.CapacityWait.resolve>` reads the
    variable only when neither the flag nor the request field gave a budget,
    as :func:`_resolve_max_job_seconds` skips a lower-priority source. The dry
    run reads it through the same path and, as for any host config, plans on
    past a malformed value."""
    raw = os.environ.get(CAPACITY_WAIT_ENV)
    if raw is None or not raw.strip():
        return None
    value: Any = raw
    try:
        value = float(raw.strip())
    except ValueError:
        pass
    if not is_finite_number(value) or value < 0:
        raise SimError(
            f"${CAPACITY_WAIT_ENV} must be a non-negative number of seconds "
            f"(got {raw!r})"
        )
    return float(value)


#: Default for ``request.batch.capacity_retries`` (issue #9725): the extra
#: passes a sharded run makes over its capacity-refused shards. On unless the
#: request opts out with ``0``: a refusal often comes from the run's own
#: earlier shards holding the shared vCPU budget, which frees as they finish
#: -- the condition a retry pass waits for.
DEFAULT_CAPACITY_RETRIES = 3


def resolve_capacity_retries(batch_spec: dict[str, Any]) -> int:
    """The ``--capacity-retries`` value for a sharded request (issue #5567):
    a non-negative integer (default :data:`DEFAULT_CAPACITY_RETRIES`, on
    since issue #9725; ``0`` is off), else
    :class:`~klayout_tools.sim.SimError`. A ``bool`` is refused.

    Moved from :mod:`klayout_tools.sim_batch` (issue #6437) so its size
    ratchet stays green; re-imported there under the same name. Unchanged
    by the move apart from the module-level ``SimError`` import."""
    value = batch_spec.get("capacity_retries", DEFAULT_CAPACITY_RETRIES)
    if not is_int(value) or value < 0:
        raise SimError(f"--capacity-retries must be >= 0 (got {value!r})")
    return value


def _resolve_interrupted_grace_s(batch_spec: dict[str, Any]) -> float:
    """``request.batch.interrupted_grace_s``: a finite, non-negative number of
    seconds (default :data:`DEFAULT_INTERRUPTED_GRACE_S`; ``0`` disables the
    fail-fast), else :class:`~klayout_tools.sim.SimError` -- raised before any
    S3 write. A ``bool`` is refused, as for ``capacity_wait_s``.

    Moved from :mod:`klayout_tools.sim_batch` (issue #6437) so its size
    ratchet stays green; re-imported there under the same name. Unchanged
    by the move apart from the module-level ``SimError`` import and the
    finiteness guard, which is
    :func:`~klayout_tools._jsonnum.is_finite_number` (issue #6115) rather
    than the pre-#6115 four-clause ``math.isfinite`` test."""
    value = batch_spec.get("interrupted_grace_s", DEFAULT_INTERRUPTED_GRACE_S)
    if not is_finite_number(value) or value < 0:
        raise SimError(
            "request.batch.interrupted_grace_s must be a non-negative number "
            f"of seconds (got {value!r})"
        )
    return float(value)


def _validate_batch_request_knobs(batch_spec: dict[str, Any]) -> None:
    """Run the request-only batch resolvers in submit order (issue #6437).

    These checks can report the same errors as submit preflight even on a
    host without a provision script or bucket. Polling values
    (``poll_interval_s``, ``poll_timeout_s``) are parsed later by
    :func:`~klayout_tools.sim_batch.resolve_batch_config` once both resolve.
    Check ``max_job_seconds`` here only when the request supplies it, since
    its fallback values come from the environment and the fleet file -- and
    against no profile ceiling: with no ``batch-fleet.env`` to read, a value
    above the selected profile's limit is left to the submit path to refuse
    (issue #10328), never compared with a guessed one. The same holds for
    ``image_pointer_timeout_s`` (issue #11336), whose fallback is the
    environment's.
    Keep the resolver calls in the same order as the submit path;
    ``tests/test_sim_dry_run_batch_knobs.py`` fails when a resolver added to
    ``resolve_batch_config`` is neither mirrored here nor allowlisted there
    (issue #6646).
    """
    _resolve_max_launch_attempts(batch_spec)
    _resolve_capacity(batch_spec)
    resolve_capacity_wait_s(batch_spec)
    # sim_batch_capacity imports this module for the wait's environment default
    # (issue #9930), so it is imported here rather than at the top.
    from .sim_batch_capacity import resolve_capacity_backoff_cap_s

    resolve_capacity_backoff_cap_s(batch_spec)
    _resolve_runner_version_check(batch_spec)
    _resolve_image_profile(batch_spec)
    raw_max_job_seconds = batch_spec.get("max_job_seconds")
    if raw_max_job_seconds is not None and not (
        isinstance(raw_max_job_seconds, str) and not raw_max_job_seconds.strip()
    ):
        _resolve_max_job_seconds(batch_spec, {})
    job_ceiling_check = _resolve_job_ceiling_check(batch_spec)
    _resolve_max_units_per_job(batch_spec, job_ceiling_check)
    _resolve_max_concurrent_jobs(batch_spec)
    resolve_job_timeout_s(batch_spec)
    resolve_launch_timeout_s(batch_spec)
    resolve_capacity_retries(batch_spec)
    _resolve_interrupted_grace_s(batch_spec)
    raw_pointer_timeout = batch_spec.get("image_pointer_timeout_s")
    if raw_pointer_timeout is not None and not (
        isinstance(raw_pointer_timeout, str) and not raw_pointer_timeout.strip()
    ):
        _resolve_image_pointer_timeout_s(batch_spec)
