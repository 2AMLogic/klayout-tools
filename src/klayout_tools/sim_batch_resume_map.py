"""What a fleet run and ``--resume`` record on, and read back from, the retained
shard map (``batch-shards.json``, issues #3896 and #10613). Split out of
:mod:`sim_batch`, :mod:`sim_batch_resume` and :mod:`sim_batch_shard_map`, which
import these under the same names, to keep those modules under their file-size
ceilings. How a resumed dispatch groups and sizes its jobs is in
:mod:`sim_batch_resume_plan`."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from . import sim_batch_owner, sim_batch_pdk
from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_contract_jobspec import job_timeout_seconds
from .sim_batch_fleet_rollups import job_records
from .sim_batch_launch_fields import set_shared_selection
from .sim_batch_launch_seen import publish_shard_map
from .sim_batch_resume_plan import _replacement_groups, kept_groups
from .sim_errors import SimError
from .sim_remote import _lost_shard_corner

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig, BatchError, _BatchFleetRun, _ShardManifest
    from .sim_batch_shard_fingerprint import RunFingerprint
    from .sim_batch_shards import ShardFingerprint

_ShardResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


def observe_resume_state(
    entry: dict[str, Any],
    state: str,
    probed: dict[str, str | None],
    publish_map: Callable[[str], None],
) -> None:
    from .sim_batch_shard_map import observed_launch

    job_id = str(entry["job_id"])
    probed[job_id] = state or None
    if state and (launched := observed_launch(entry, state)):
        # A lookup, collection or later shard probe may abort.
        entry.update(launched)
        publish_map(job_id)


def dispatch_admission(
    fleet: _BatchFleetRun, job_id: str, shard_points: list[Any], resumed: bool
) -> Callable[..., None]:
    """The check made before a fleet job is dispatched. A job ``resumed`` from
    an earlier run must also fit the bound this run gives ``shard_points``."""
    admit = fleet.recovery.admit if fleet.recovery else fleet.version_refusal.admit
    if not resumed:
        return admit

    def admit_staged(*confirm_unstarted: Callable[[], None]) -> None:
        from .sim_batch_submit_contract import check_staged_bound

        bound_s = job_timeout_seconds(
            fleet.config.job_timeout_s, len(shard_points), fleet.timeout_s
        )
        check_staged_bound(fleet.config, job_id, bound_s)
        admit(*confirm_unstarted)

    return admit_staged


def _entry_index(entry: dict[str, Any]) -> int:
    """A shard map entry's index (``0`` when absent or malformed)."""
    return int(entry.get("index") or 0)


def _own_run(shard_fingerprint: Any) -> RunFingerprint | None:
    """The run's own :class:`RunFingerprint` behind a shard fingerprint that
    is one, else ``None`` (a digest alone says nothing about its inputs)."""
    from .sim_batch_shard_fingerprint import RunFingerprint

    return shard_fingerprint if isinstance(shard_fingerprint, RunFingerprint) else None


def _mark_collected(
    manifest: _ShardManifest | None, index: int, result: _ShardResult
) -> None:
    """Record a shard whose outputs were actually collected (issue #3896);
    a failed or timed-out job returns unrun corners and stays ``launched``."""
    environment = result[2]
    if manifest is not None and environment and environment.get("client_collected_at"):
        manifest.mark(index, "collected")


def _mark_map_collected(
    path: str, document: dict[str, Any], indexes: list[int]
) -> None:
    """Stamp ``collected`` on the harvested map entries, exactly as the
    fleet's own collect path would (issue #5775), so the map a resumed run
    leaves behind does not list as outstanding a shard whose outputs this
    run already took."""
    wanted = set(indexes)
    for entry in document.get("shards") or ():
        if _entry_index(entry) not in wanted:
            continue
        if entry.get("state") == "collected":
            continue
        entry["state"] = "collected"
        if not entry.get("collected_at"):
            entry["collected_at"] = datetime.now(UTC).isoformat()
    publish_shard_map(path, document)


def _mark_resumed(result: _ShardResult, resumed: bool) -> _ShardResult:
    """Stamp the additive ``resumed`` flag on a shard's ``fleet[]`` entry."""
    corners, engine_version, environment = result
    if environment is not None:
        environment = {**environment, "resumed": resumed}
    return corners, engine_version, environment


def reused_unnamed_job(artifacts_dir: str, environment: dict[str, Any] | None) -> bool:
    """Whether ``environment`` reports results of an earlier job from a
    retained shard map with no ``request_sha256`` (issue #11034): a ``fleet[]``
    entry the harvest or the dispatch took up (``resumed``) and saw reach a
    terminal state. A job this run launched, or one whose poll gave up, gives
    nothing of an earlier run's. Only ``--submit-only`` maps record that digest;
    with no map, a resumed job is one its submit receipt matched to the
    request."""
    # Deferred: both modules import sim_batch, which imports this one.
    from .sim_batch import BATCH_SHARDS_FILENAME
    from .sim_batch_shards import map_records_request

    if not any(
        row and row.get("resumed") and row.get("state") in BATCH_TERMINAL_STATES
        for row in (environment or {}).get("fleet") or ()
    ):
        return False
    path = os.path.join(artifacts_dir, BATCH_SHARDS_FILENAME)
    return os.path.isfile(path) and not map_records_request(artifacts_dir)


def admit_shard_replacement(
    manifest: _ShardManifest,
    entry: dict[str, Any],
    unit_count: int,
    grace_expired: bool,
) -> None:
    """Retain proof of an expired grace when the replacement needs regrouping."""
    from .sim_batch_contract import BatchError
    from .sim_batch_shard_map import INTERRUPTED_GRACE_EXPIRED, stamp_entry

    try:
        manifest.late.admit(entry["job_id"], unit_count)
    except BatchError:
        if grace_expired:
            stamp_entry(manifest, _entry_index(entry), INTERRUPTED_GRACE_EXPIRED)
        raise


def reattach_entry(
    manifest: _ShardManifest | None, index: int, points: list[Any]
) -> dict[str, Any] | None:
    """The matching prior job, unless the harvest cleared it for replacement."""
    from .sim_batch import _units_digest

    if manifest is None:
        return None
    entry = manifest.prior.get(str(index))
    if entry is None or entry["job_id"] in manifest.replacement_jobs:
        return None
    return entry if entry["units_sha256"] == _units_digest(points) else None


def fleet_launch_environment(
    config: BatchConfig,
    environment: dict[str, Any] | None,
    *,
    shard_count: int,
    resume: bool,
    attach_only: bool,
    interrupted: bool,
) -> dict[str, Any] | None:
    if resume and not attach_only:
        environment = {"fleet": [None] * shard_count, **(environment or {})}
    if interrupted:
        environment = {**(environment or {}), "interrupted": True}
    if environment is None and config.max_launch_attempts is None:
        return None
    report = environment or {}
    return {
        **report,
        **config.launch_environment(
            include_concurrency=True, shards=report.get("fleet", []) if resume else None
        ),
    }


def held_corners(
    points: list[Any], measurements_spec: list[dict[str, Any]], exc: BatchError
) -> dict[str, dict[str, Any]]:
    """The reports of units a failed job lookup holds back, by corner id, under
    the code dispatch gives the same failure: ``batch_launch_credentials``
    for missing or expired credentials, else ``lost_shard``."""
    from . import sim_batch

    if exc.code == sim_batch.BATCH_LAUNCH_CREDENTIALS_CODE:
        reports = sim_batch._credential_corners(points, measurements_spec, str(exc))
    else:
        reports = [
            _lost_shard_corner(point, measurements_spec, f"shard lost: {exc}")
            for point in points
        ]
    return {
        point.corner_id: report for point, report in zip(points, reports, strict=True)
    }


def resumes_a_recorded_shard(
    artifacts_dir: str,
    shard_fingerprint: ShardFingerprint | None,
    checkpoint: Any,
    corner_points: list[Any],
) -> bool:
    """Use fleet dispatch for a recorded group even when one host suffices.
    Keep running jobs, replace missing groups, and reuse a staged contract
    when it covers the entire remaining job."""
    from . import sim_batch, sim_batch_shard_map
    from .sim_batch_shards import resolve_fingerprint

    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    if checkpoint is None or not os.path.isfile(path):
        return False
    fingerprint = resolve_fingerprint(shard_fingerprint) or checkpoint.fingerprint
    manifest = sim_batch._ShardManifest.open(artifacts_dir, fingerprint, 1, resume=True)
    kept, rest = kept_groups(
        manifest.prior, manifest.probed, corner_points, manifest.replacement_jobs
    )
    if kept or _replacement_groups(manifest, rest)[0]:
        return True
    units = [point.corner_id for point in corner_points]
    digest = sim_batch._ids_digest(units)
    return any(
        entry.get("state") == "submitted"
        and not entry.get(sim_batch_shard_map.SUPERSEDED_FIELD)
        and sim_batch_shard_map.records_units(entry, units, digest)
        for entry in manifest.prior.values()
    )


def read_shard_map(
    path: str,
    fingerprint: str,
    *,
    attach: bool,
    submit_only: bool,
    request: dict[str, Any] | None,
) -> tuple[dict[str, Any], int, dict[str, dict[str, Any]]]:
    """The retained map at ``path``, its host count and its active entries by
    shard index, admitted for the run keyed by ``fingerprint``. An unreadable
    map (a duplicate slot or job ID included), or one written for a different
    request, raises :class:`SimError` -- never a silent restart that would
    re-bill every shard (the shard count is not compared, issue #4821: resume
    re-splits under the new count). Attach refusals keep the map (#10900)."""
    # Deferred: both modules import sim_batch, which imports this one.
    from . import sim_batch_shard_fingerprint, sim_batch_shard_map
    from .sim_batch import BATCH_SHARD_MANIFEST_CODE

    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        stored_hosts = int(data["hosts"])
        entries = sim_batch_shard_map.active_entries(data, stored_hosts)
        shards = {str(int(entry["index"])): entry for entry in entries}
        sim_batch_shard_map.replacement_job_ids(data)  # refuse a malformed list
        stored_fingerprint = data["fingerprint"]
        if data.get("schema_version") != 1:
            raise ValueError("unsupported schema_version")
        for entry in shards.values():
            str(entry["units_sha256"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            sim_batch_shard_fingerprint.unreadable_message(path, exc, attach=attach),
            code=BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    # Issue #4821: ``hosts`` is not identity; resume re-splits remaining units.
    if stored_fingerprint != fingerprint:
        raise sim_batch_shard_fingerprint.mismatch_error(
            path, data, fingerprint, submit_only, attach=attach
        )
    if submit_only and request is not None:
        sim_batch_shard_fingerprint.check_submit_request(path, data, request)
    return data, stored_hosts, shards


def open_shard_manifest(
    artifacts_dir: str,
    shard_fingerprint: ShardFingerprint | None,
    hosts: int,
    *,
    resume: bool,
    config: BatchConfig,
    request: dict[str, Any],
    submit_only: bool = False,
    attach: bool = False,
    host_budget: int | None = None,
    runner: remote_transport.CommandRunner | None = None,
) -> _ShardManifest | None:
    """Open the run's shard map, recording where the jobs live (issue #3896);
    ``None`` when the run has no fingerprint to key it by. A gated, unpinned
    run that submits jobs also records the PDK requirement its fingerprint was
    keyed with (issue #10900), and a deck with worker-resolved includes the
    include-closure key it was keyed with (issue #11581). On a resumed map the
    recorded jobs are verified against ``request`` and the resolved location
    before any reuse. ``host_budget`` is ``remote.hosts`` before a resume
    capped ``hosts`` to the units outstanding."""
    # Deferred: these modules import sim_batch, which imports this one.
    from . import (
        sim_batch_shard_map,
        sim_batch_shard_nonce,
        sim_batch_shards,
        sim_batch_submit_plan,
    )
    from .sim_batch import _ShardManifest

    fingerprint = sim_batch_shards.resolve_fingerprint(shard_fingerprint)
    if fingerprint is None:
        return None
    identity = (
        sim_batch_shards.shard_map_request_fields(request)
        if submit_only
        else {
            sim_batch_shard_map.DISPATCH_DIGEST_FIELD: (
                sim_batch_shards.dispatched_request_sha256(request)
            )
        }
    )
    location = {**sim_batch_submit_plan.job_location(config), **identity}
    from_host = not attach and sim_batch_pdk.requirement_read_from_host(request)
    run = _own_run(shard_fingerprint)
    if from_host and run is not None:
        location["pdk_requirement"] = run.requirement
    if run is not None and sim_batch_shard_nonce.host_resolved(run.closure):
        # The map keeps the key its fingerprint was keyed with, so a later
        # attach can re-key itself under the same nonces (issue #11581).
        location[sim_batch_shard_map.CLOSURE_KEY] = list(run.closure or ())
    if run is not None and run.worker_libraries:
        key = sim_batch_shard_nonce.WORKER_LIBRARIES_KEY
        location[key] = list(run.worker_libraries)
    manifest = _ShardManifest.open(
        artifacts_dir,
        fingerprint,
        hosts,
        resume=resume,
        location=location,
        submit_only=submit_only,
        attach=attach,
        request=request,
    )
    manifest.pinned_launches = not attach and not from_host
    manifest.late.host_budget = host_budget
    if resume:
        sim_batch_submit_plan.verify_recorded_jobs(
            manifest,
            request,
            config,
            identity,
            submit_only=submit_only,
            attach=attach,
            runner=runner,
        )
    # Only a resumed map has another submitter to look for (issue #12049).
    operation = "--attach" if attach else "--submit-only" if submit_only else "--resume"
    if token := sim_batch_owner.admit(
        manifest.path,
        manifest._location,
        config,
        operation if manifest.prior else "run",
    ):
        manifest._location[sim_batch_owner.RECORD_KEY] = token
    return manifest


def merge_resume_environment(
    harvested: dict[str, Any] | None,
    dispatched: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Combine provenance for harvested and dispatched shards (issue #6423),
    adding the ``submitter`` this run found in its shard map (issue #12049).

    Keep harvested map order, then dispatch order, preserving unknown shard
    entries and dispatch-level signals. A job observed in both phases uses
    the newer dispatch observation once. A single-job completion record or
    dispatch contributes one job to ``fleet[]``. Neither input is mutated.

    ``dispatched`` also names the jobs this invocation followed, which are
    the ones whose instance time it reads (issue #12524).
    """
    from .sim_batch_instance_time import note_followed

    note_followed(dispatched)
    merged = _merged_jobs(harvested, dispatched)
    submitter = sim_batch_owner.report_fields()
    return {**(merged or {}), **submitter} if submitter else merged


def _merged_jobs(
    harvested: dict[str, Any] | None,
    dispatched: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if harvested is None:
        return dispatched
    if dispatched is None:
        return harvested
    from . import sim_batch_init_lines  # deferred: it imports sim_batch

    block = sim_batch_init_lines.merged_block(harvested, dispatched)
    if not job_records(harvested):  # an adoption's provenance alone (#11555)
        return {**dispatched, **block}
    if isinstance(dispatched.get("fleet"), list):
        result = dict(dispatched)
        dispatched_fleet = dispatched["fleet"]
    else:
        result = {}
        dispatched_fleet = [dispatched]
    dispatched_jobs = {
        entry["job_id"]
        for entry in dispatched_fleet
        if isinstance(entry, dict) and entry.get("job_id") is not None
    }
    result["fleet"] = [
        entry
        for entry in job_records(harvested)
        if not (isinstance(entry, dict) and entry.get("job_id") in dispatched_jobs)
    ] + dispatched_fleet
    result.update(block)
    set_shared_selection(result, result["fleet"])
    return result
