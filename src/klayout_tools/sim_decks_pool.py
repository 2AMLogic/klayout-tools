"""Diagnostics attached to a collected batch deck report: the worker-pool
skew, requested vs. observed ``max_workers`` (issue #8243), and the fleet
runner's request-feature findings (issue #9032).

A fleet runner image whose ``klt`` predates the client ignores the forwarded
``options.max_workers`` and runs the list on its own default pool -- silently.
The job is launched, billed against the whole-job ceiling, and nothing in the
deck report says the pool differed from what the request asked for, so a
caller who sized the list for a concurrent pool learns nothing until the
fleet kills an over-long job. The worker's report does carry the pool it
actually used (``environment.max_workers``), so the client compares it with
the staged request's ``options.max_workers`` once the report is collected:
too late to prevent the skew, in time to tell the caller why the units ran
fewer at a time.

The diagnostic carries ``code`` :data:`BATCH_MAX_WORKERS_MISMATCH_CODE`,
``severity: "warning"``, a ``message``, and the two counts as ``requested``
/ ``observed``. A deck unit's own ``diagnostics[]`` describe that unit, and
the report-level ``diagnostics[]`` (:func:`hoist_batch_diagnostics`) is the
batch runner's, so the pool skew is reported under ``environment.remote`` at
:data:`POOL_DIAGNOSTIC_KEY` -- additive, beside ``job_ceiling`` -- rather than
as a per-unit entry.

Lives apart from :mod:`~klayout_tools.sim_decks` so the per-file size ratchet
(``scripts/README.md``) is not asked to grow it beyond the call sites.
"""

from __future__ import annotations

from typing import Any

from . import _warn
from . import sim_deck_init_provenance as deck_init_gap
from ._jsonnum import is_int
from .sim_batch_features import pop_remote_diagnostics

BATCH_MAX_WORKERS_MISMATCH_CODE = "batch_max_workers_mismatch"
POOL_DIAGNOSTIC_KEY = "pool_diagnostic"


def pool_mismatch_diagnostic(
    worker_request: dict[str, Any], report: dict[str, Any]
) -> dict[str, Any] | None:
    """The warning diagnostic when the staged request's ``options.max_workers``
    differs from the pool the worker reports (``environment.max_workers``);
    ``None`` when they agree, when none was requested, when the report
    carries no pool (a synthesized failure report, a runner that predates the
    field), or when the worker's own ``environment.memory_cap`` set the pool
    (issue #8373): ``options.mem_per_worker_mb`` bounds ``max_workers`` by
    design, so that narrower pool is the one the request asked for, and the
    report already says so under ``environment.memory_cap``."""
    requested = (worker_request.get("options") or {}).get("max_workers")
    if not is_int(requested):
        return None
    environment = report.get("environment")
    if not isinstance(environment, dict):
        return None
    observed = environment.get("max_workers")
    if not is_int(observed) or observed == requested:
        return None
    memory_cap = environment.get("memory_cap")
    if isinstance(memory_cap, dict) and memory_cap.get("workers") == observed:
        return None
    return {
        "code": BATCH_MAX_WORKERS_MISMATCH_CODE,
        "severity": "warning",
        "message": (
            f"options.max_workers asked for {requested} workers but the fleet "
            f"worker ran the deck list on a pool of {observed} "
            "(environment.max_workers): the runner either predates the forwarded "
            "option and resolved its own default, or clamped it to its host's "
            "KLT_SIM_MAX_WORKERS cap. The units ran "
            f"{observed} at a time, so the job ran for longer than the requested "
            "pool would have; environment.remote.job_ceiling is unaffected (it "
            "bounds the job by the serial worst case regardless of the pool)"
        ),
        "requested": requested,
        "observed": observed,
    }


def annotate_pool(
    report: dict[str, Any], worker_request: dict[str, Any]
) -> dict[str, Any] | None:
    """Attach :func:`pool_mismatch_diagnostic`'s result to a collected deck
    report's ``environment.remote`` and print the stderr line (deferred under
    ``--format json``, like every batch warning). Returns the diagnostic, or
    ``None`` with the report untouched when the pools agree."""
    diagnostic = pool_mismatch_diagnostic(worker_request, report)
    if diagnostic is not None:
        remote = report.setdefault("environment", {}).setdefault("remote", {})
        remote[POOL_DIAGNOSTIC_KEY] = diagnostic
        _warn.warn(f"klt sim: warning: {diagnostic['message']}")
    return diagnostic


def split_pool_diagnostic(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """``{POOL_DIAGNOSTIC_KEY: diagnostic}`` for a merged split report: the
    first slice's diagnostic, when any slice reported one. The merge builds
    ``environment.remote`` from the shard summary, so without this the
    per-slice finding would be dropped from the report the caller reads."""
    for report in reports:
        remote = report.get("environment", {}).get("remote")
        if isinstance(remote, dict) and remote.get(POOL_DIAGNOSTIC_KEY):
            return {POOL_DIAGNOSTIC_KEY: remote[POOL_DIAGNOSTIC_KEY]}
    return {}


def hoist_batch_diagnostics(
    report: dict[str, Any],
    prelaunch_diagnostic: dict[str, Any] | None = None,
    prelaunch_init: dict[str, Any] | None = None,
    request: dict[str, Any] | None = None,
    *,
    prelaunch_minimum: dict[str, Any] | None = None,
) -> None:
    """Lift the batch runner's request-feature diagnostics out of a collected
    deck report's ``environment.remote`` into a top-level ``diagnostics[]``,
    as ``run_sim`` does for a corner report (issue #9032): the post-run entry
    :func:`sim_batch._read_job_identity` records when the runner's own
    identity predates a request feature, and ``prelaunch_diagnostic`` -- a
    submit path's config's pre-launch ``warn`` result; ``--attach`` has none
    -- which replaces it, as ``sim_batch._feature_diagnostic_field`` does for
    corners. ``prelaunch_minimum`` is the pre-launch minimum-pin warning
    (issue #11264), lifted the same way. The deck-list init-recording gap
    (issue #11353) is judged here, from the collected block:
    :func:`klayout_tools.sim_deck_init_provenance.collected` over the job's
    ``request`` -- the staged layout the collector grades -- and the submit's
    manifest finding ``prelaunch_init``. Additive: ``diagnostics`` appears
    only when an entry was lifted."""
    environment = report.setdefault("environment", {})
    remote = environment.setdefault("remote", {})
    if prelaunch_diagnostic is not None:
        remote["request_feature_diagnostic"] = prelaunch_diagnostic
    if prelaunch_minimum is not None:
        remote["engine_minimum_diagnostic"] = prelaunch_minimum
    diagnostics = pop_remote_diagnostics(remote)
    if diagnostic := deck_init_gap.collected(request, environment, prelaunch_init):
        diagnostics.append(diagnostic)
    if diagnostics:
        report["diagnostics"] = diagnostics
