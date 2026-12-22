"""The launch-configuration fields a batch report echoes (issue #10198).

:meth:`klayout_tools.sim_batch.BatchConfig.launch_environment` builds the
``environment.remote`` keys that describe how a job was *selected* to run,
as against what the fleet's ``status.json`` *observed* (instance type,
lifecycle, state): the purchase model, the image profile, the launch limit
and the concurrency cap. Hosted here so ``sim_batch`` stays within its
file-size ratchet, beside ``_batch_common.set_shared_launch_limit``, whose
rule the capacity shares.

**The capacity** is ``request.batch.capacity`` resolved: ``"spot"`` or
``"on-demand"``. Unlike the launch limit it is always reported for a verb
that selects one -- an evidence record can state which capacity a job was
selected for, and Spot is a statement too. A job collected by ``--attach``
carries the capacity of its own persisted ``job.json``
(:func:`klayout_tools.sim_batch._submitted_job_config`), never the local
request's, so changing ``batch.capacity`` cannot describe that job falsely.

**Under sharding** (``shards`` given: a corner resume or a ``--attach
<map>``), the local request says nothing about the jobs already submitted,
so the fleet-level capacity is set only when every shard confirms the same
one from its own job (:func:`set_shared_selection`). A shard with none (lost,
held back, unfinished) or a disagreement leaves the fleet level to each
``fleet[]`` / ``shards[]`` member, which keeps its own.

**Selection against observation** (issue #10282). ``capacity`` is what was
asked for; ``lifecycle`` and ``spot`` are what ``status.json`` saw. The two
can disagree: the fleet launcher reads ``capacity`` from ``job.json`` and
falls back to Spot when the read fails, and a fleet older than the key
ignores it. A job selected for ``"on-demand"`` that was observed on Spot
was exposed to the reclamation the request asked to avoid, so every report
path compares the two once the job is collected: a corner report through
:func:`remote_diagnostics` (one job, or each ``fleet[]`` member), a single
deck job through :func:`annotate`, and the slices of a split deck list
through :func:`shard_capacity_diagnostic`, each shard against its own report
before the merge discards it. The result is one ``severity: "warning"``
entry under :data:`BATCH_CAPACITY_NOT_HONOURED_CODE` naming every affected
job, and one ``klt sim: warning:`` line; it never changes a status, an exit
code or ``schema_version``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from . import _warn
from ._batch_common import set_shared_launch_limit
from .sim_batch_features import pop_remote_diagnostics

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: Diagnostic code of a job selected for ``"on-demand"`` capacity that
#: ``status.json`` observed on Spot (issue #10282).
BATCH_CAPACITY_NOT_HONOURED_CODE = "batch_capacity_not_honoured"

_ON_DEMAND = "on-demand"
_SPOT = "spot"


def set_shared_selection(
    environment: dict[str, Any], shards: Sequence[dict[str, Any] | None]
) -> None:
    """Keep the fleet-level ``capacity`` and ``max_launch_attempts`` only when
    every one of ``shards`` -- the run's per-job environments or summaries --
    confirms the same value; drop the key otherwise."""
    chosen = {(entry or {}).get("capacity") for entry in shards}
    capacity = chosen.pop() if len(chosen) == 1 else None
    if capacity is None:
        environment.pop("capacity", None)
    else:
        environment["capacity"] = capacity
    set_shared_launch_limit(environment, shards)


def launch_fields(
    config: BatchConfig,
    include_concurrency: bool = False,
    shards: Sequence[dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """The fields one job's ``environment.remote`` shares with every other
    job launched from ``config``.

    ``image_profile`` when one is named; ``capacity`` (for a verb that selects
    one) and ``max_launch_attempts`` as configured without ``shards``, else
    only as :func:`set_shared_selection` confirms them;
    ``max_concurrent_jobs`` only when ``include_concurrency`` and set.
    ``shards`` is the run's per-job environments or shard summaries.
    """
    fields: dict[str, Any] = {}
    if shards is None and config.capacity is not None:
        fields["capacity"] = config.capacity
    if config.image_profile is not None:
        fields["image_profile"] = config.image_profile
    if shards is not None:
        set_shared_selection(fields, shards)
    elif config.max_launch_attempts is not None:
        fields["max_launch_attempts"] = config.max_launch_attempts
    if include_concurrency and config.max_concurrent_jobs is not None:
        fields["max_concurrent_jobs"] = config.max_concurrent_jobs
    return fields


def _ran_on_spot(remote: Any) -> bool:
    """Whether one job's ``environment.remote`` block -- its ``capacity``
    selection beside what ``status.json`` observed -- says a job selected for
    on-demand capacity ran on Spot. Either observed field alone is enough:
    the harness writes both from one reading, but a status document may
    carry either; neither (an older runner, a job never observed) is no
    finding."""
    if not isinstance(remote, dict) or remote.get("capacity") != _ON_DEMAND:
        return False
    return remote.get("spot") is True or remote.get("lifecycle") == _SPOT


#: Why a selection goes unhonoured, and what it cost; ``{}`` is the subject.
_WHY = (
    "the fleet launcher did not honour the selection -- it could not read "
    "`capacity` from job.json, or the fleet predates the key, and fell back to "
    "Spot -- so {} exposed to Spot reclamation"
)


def _not_honoured(members: Sequence[Any], array: str | None) -> dict[str, Any] | None:
    """The diagnostic for the ``members`` -- one job's block, or the members
    of a report's ``array`` (``"fleet"`` or ``"shards"``) -- that ran on Spot
    against their selection; ``None`` when none did."""

    def named(job: dict[str, Any]) -> str:
        name = f"batch job {job['job_id']}"
        return f"{name} ({array}[{job['index']}])" if array else name

    jobs = [
        {
            "job_id": remote.get("job_id"),
            "index": index if array else None,
            "capacity": _ON_DEMAND,
            "lifecycle": remote.get("lifecycle"),
            "spot": remote.get("spot"),
        }
        for index, remote in enumerate(members)
        if _ran_on_spot(remote)
    ]
    if not jobs:
        return None
    observed = ", ".join(
        text
        for text, seen in (
            (f'lifecycle "{_SPOT}"', any(j["lifecycle"] == _SPOT for j in jobs)),
            ("spot true", any(j["spot"] is True for j in jobs)),
        )
        if seen
    )
    if len(jobs) == 1:
        message = (
            f"{named(jobs[0])} selected on-demand capacity (batch.capacity) but "
            f"status.json observed it on Spot ({observed}): "
            + _WHY.format("the job ran")
        )
    else:
        why = _WHY.format("they ran")
        message = (
            f"{len(jobs)} of {len(members)} batch jobs selected on-demand capacity "
            f"(batch.capacity) but status.json observed them on Spot ({observed}): "
            + ", ".join(named(job) for job in jobs)
            + f". {why[0].upper()}{why[1:]}"
        )
    return {
        "code": BATCH_CAPACITY_NOT_HONOURED_CODE,
        "severity": "warning",
        "message": message,
        "jobs": jobs,
    }


def _remote_of(report: dict[str, Any]) -> Any:
    environment = report.get("environment")
    return environment.get("remote") if isinstance(environment, dict) else None


def capacity_diagnostic(remote: Any) -> dict[str, Any] | None:
    """The warning for a report's ``environment.remote``: the single job's
    block, or each ``fleet[]`` member of a sharded corner run. ``None``
    without a block, or when every job ran as it was selected to."""
    if not isinstance(remote, dict):
        return None
    fleet = remote.get("fleet")
    if isinstance(fleet, list):
        return _not_honoured(fleet, "fleet")
    return _not_honoured([remote], None)


def remote_diagnostics(remote: Any) -> list[dict[str, Any]]:
    """What a corner report lifts out of its finished ``environment.remote``:
    :func:`klayout_tools.sim_batch_features.pop_remote_diagnostics`' runner
    findings, then :func:`capacity_diagnostic` with its stderr line printed.
    One call, so ``run_sim`` collects the block's diagnostics in one place."""
    lifted = pop_remote_diagnostics(remote)
    if diagnostic := capacity_diagnostic(remote):
        announce(diagnostic)
        lifted.append(diagnostic)
    return lifted


def shard_capacity_diagnostic(
    reports: Sequence[dict[str, Any]],
) -> dict[str, Any] | None:
    """The warning for the slices of a split deck list, each read from its own
    collected report's ``environment.remote``: the merged report keeps only
    the first slice's ``diagnostics[]``, so a Spot run on a later slice is
    found here, before the merge discards that report. ``None`` when every
    shard ran as it was selected to."""
    return _not_honoured([_remote_of(report) for report in reports], "shards")


def announce(diagnostic: dict[str, Any] | None) -> None:
    """Print the ``klt sim: warning:`` line of ``diagnostic`` -- deferred
    under ``--format json``, like every batch warning; nothing for ``None``."""
    if diagnostic is not None:
        _warn.warn(f"klt sim: warning: {diagnostic['message']}")


def annotate(report: dict[str, Any], *, shard: bool = False) -> dict[str, Any] | None:
    """Attach :func:`capacity_diagnostic` of ``report``'s own
    ``environment.remote`` to its top-level ``diagnostics[]`` and print the
    stderr line; ``None``, the report untouched, when the job ran as selected.
    A collected slice of a split deck list passes ``shard=True``: its line
    waits for :func:`merged_diagnostics`, which names every affected shard of
    the run once."""
    diagnostic = capacity_diagnostic(_remote_of(report))
    if diagnostic is not None:
        report.setdefault("diagnostics", []).append(diagnostic)
        if not shard:
            announce(diagnostic)
    return diagnostic


def merged_diagnostics(reports: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The top-level ``diagnostics[]`` of a merged split deck report: the
    first slice's non-empty set, with the slices' own capacity entries -- one
    per affected shard, from :func:`annotate` -- replaced by
    :func:`shard_capacity_diagnostic`'s single entry for the whole run, whose
    stderr line is printed here."""
    diagnostics = [
        entry
        for entry in next(
            (r["diagnostics"] for r in reports if r.get("diagnostics")), []
        )
        if entry.get("code") != BATCH_CAPACITY_NOT_HONOURED_CODE
    ]
    if diagnostic := shard_capacity_diagnostic(reports):
        announce(diagnostic)
        diagnostics.append(diagnostic)
    return diagnostics
