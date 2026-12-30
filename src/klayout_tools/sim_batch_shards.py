"""Request identity and shard scoping for ``--submit-only``, ``--attach``
and ``--resume`` (issues #4620, #4878); split out of :mod:`sim_batch_async`."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from . import (
    _batch_common,
    sim_batch,
    sim_batch_init_lines,
    sim_batch_owner,
    sim_batch_shard_fingerprint,
    sim_batch_shard_map,
    sim_batch_shard_nonce,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_attach_scope import map_entry_for, note_shard_scope
from .sim_batch_corner_jobs import AttachEvidence, receipt_scope
from .sim_batch_errored_retry import MAX_ATTEMPTS
from .sim_batch_launch_seen import observed_state, record_observed_launch
from .sim_batch_refusal import refuse_retired_map
from .sim_batch_request_identity import (  # noqa: F401 - partly re-exported
    _canonical_sha256,
    corner_request_sha256,
    differing_request_fields,
    dispatched_request_sha256,
    legacy_request_sha256,
    receipt_request_sha256,
    request_section_digests,
    request_sha256,
    resume_request_sha256,
    shard_map_request_fields,
    without_submission_only,
)
from .sim_batch_shard_fingerprint import RunFingerprint, mismatch_error
from .sim_errors import SimError

#: ``error.code`` of a ``--submit-only`` whose effective concurrency cap is
#: below its shard count: a split deck list (#9978) and a split corner
#: request (#11253) alike.
SUBMIT_ONLY_CONCURRENCY_CAP_CODE = "submit_only_concurrency_cap"
SUBMIT_ONLY_UNSUPPORTED_CODE = "submit_only_unsupported"


ShardFingerprint = str | Callable[[], str]


def resolve_fingerprint(value: ShardFingerprint | None) -> str | None:
    """Read the fingerprint inputs once dispatch has selected a shard map."""
    return value() if callable(value) else value


def map_records_request(artifacts_dir: str) -> bool:
    """Whether the shard map in ``artifacts_dir`` names the request its jobs
    were submitted from. Only ``--submit-only`` records one; corners harvested
    from any other map cannot be tied to a request."""
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get("request_sha256") is not None
    except (OSError, ValueError, AttributeError):
        return False


#: Codes of a corner stopped by its time limit, a kill (often for memory) or the
#: fail-fast probe. ``resume_request_sha256`` ignores the options that set those
#: limits.
_LIMIT_CODES = frozenset({"timeout", "engine_killed", "timeout_budget_unreachable"})


def stopped_by_limit(corner: dict[str, Any]) -> bool:
    return any(d.get("code") in _LIMIT_CODES for d in corner.get("diagnostics") or [])


def prepare_unsharded_checkpoint(
    completed: dict[str, dict[str, Any]], checkpoint: Any, corner_points: list[Any]
) -> None:
    """Keep reusable corners of a partial job. A full checkpoint can survive
    interrupted cleanup and lacks the job's terminal state. In that case
    send the whole grid through ordinary receipt matching and collection.

    A unit whose ``--retry-errored`` attempts are spent (#11689) is never
    dropped: dispatching it again would bill it past the bound."""
    attempts = getattr(checkpoint, "retried_units", None) or {}
    spent = {unit for unit, count in attempts.items() if count >= MAX_ATTEMPTS}
    if completed and all(point.corner_id in completed for point in corner_points):
        if spent:
            return
        completed.clear()
        checkpoint.completed.clear()
        checkpoint.worker_models_lib.clear()
        checkpoint.worker_ngspice_init.clear()
        checkpoint.engine_version = None
        return
    # A partial checkpoint does not record the limits its corners ran under.
    for unit, corner in list(completed.items()):
        if unit not in spent and stopped_by_limit(corner):
            del completed[unit]
            checkpoint.completed.pop(unit, None)
            checkpoint.worker_models_lib.pop(unit, None)
            checkpoint.worker_ngspice_init.pop(unit, None)


def shard_map_mismatch(
    document: dict[str, Any], request: dict[str, Any], *, require_digest: bool = False
) -> str | None:
    """Compare the recorded request settings. Collection accepts legacy maps
    without a digest. A submit-only retry needs a matching request or blocking
    dispatch digest before it can return the jobs in a new receipt."""
    recorded = document.get("request_sha256")
    current = corner_request_sha256(request)
    if recorded is None:
        if require_digest and document.get(
            sim_batch_shard_map.DISPATCH_DIGEST_FIELD
        ) != dispatched_request_sha256(request):
            return "cannot verify that the jobs match (no matching request digest)"
        return None
    if recorded in (current, legacy_request_sha256(request)):
        return None
    previous = without_submission_only(request)
    # Older maps kept "batch": {} when a submit-only flag created the block.
    if "batch" not in previous:
        previous = {**previous, "batch": {}}
    if recorded == _canonical_sha256(previous):
        return None
    sections = document.get("request_sections")
    differing = (
        differing_request_fields(sections, request)
        if isinstance(sections, dict)
        else []
    )
    detail = (
        f"differing request field(s): {', '.join(differing)}"
        if differing
        else "re-run with exactly the request file, overrides (--max-units-per-job, "
        "--budget-s, --max-workers, --pdk-root) and environment used at --submit-only"
    )
    return f"request_sha256: map {str(recorded)[:12]}, request {current[:12]}; {detail}"


def _map_scope(
    artifacts_dir: str, job_id: str, points: list[Any], request: dict[str, Any]
) -> tuple[list[Any], AttachEvidence] | None:
    """The units and evidence of ``job_id``'s shard map row; ``None`` when no
    map fingerprinting this request lists it (issue #11633)."""
    found = map_entry_for(artifacts_dir, job_id, request)
    if found is None:
        return None
    document, entry = found
    if "units" not in entry:
        try:
            hosts = min(int(document["hosts"]), len(points))
        except (KeyError, TypeError, ValueError, OverflowError):
            hosts = 0
        if hosts > 0:
            sim_batch_shard_map.recover_legacy_units([entry], points, hosts)
    by_id = {point.corner_id: point for point in points}
    scoped = sim_batch_shard_map._entry_points(entry, by_id, set())
    if scoped is None:
        path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        raise SimError(
            f"--attach {job_id}: cannot recover the shard's units from {path}",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    launched = entry.get("state") in ("launched", "collected") or (
        entry.get("allocation_confirmed") is True
    )
    return scoped, AttachEvidence(launched=launched)


def shard_attach_scope(
    resolved: Any, attach_job_id: str | None
) -> tuple[list[Any], AttachEvidence]:
    """Points for a bare attach and what can be shown about its job.

    A resumed map may list uneven shards. Use the matched job's validated
    units, reconstructing from the old partition only for a legacy entry.
    Without a map row the job's receipt answers (:func:`receipt_scope`). A
    narrowing is said aloud and recorded for the report (issue #11633).
    """
    points = resolved.corner_points
    scoped, evidence, from_map = points, AttachEvidence(), False
    if (
        resolved.backend == "batch"
        and attach_job_id is not None
        and not attach_job_id.endswith(".json")
        and resolved.artifacts_dir is not None
    ):
        found = _map_scope(
            resolved.artifacts_dir, attach_job_id, points, resolved.request
        )
        from_map = found is not None
        scoped, evidence = found or receipt_scope(
            resolved.artifacts_dir, points, attach_job_id
        )
    note_shard_scope(
        attach_job_id, points, scoped, resolved.artifacts_dir, from_map=from_map
    )
    return scoped, evidence


def unlisted_shard_hint(artifacts_dir: str, job_id: str) -> str | None:
    """What a ``--attach <job id>`` collection says when no shard map in
    ``artifacts_dir`` lists ``job_id`` (issue #11581): nothing narrowed the
    request, and one shard of a split request covers its own units only."""
    name = sim_batch.BATCH_SHARDS_FILENAME
    try:
        with open(os.path.join(artifacts_dir, name), encoding="utf-8") as handle:
            if any(e.get("job_id") == job_id for e in json.load(handle)["shards"]):
                return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return (
        f"; no {name} in {artifacts_dir} lists job {job_id}: if it is one shard of "
        "a split request, pass the -o directory of the submitting run, whose "
        f"shard map names the units that shard ran (or `--attach <that dir>/{name}`)"
    )


def refuse_capped_submit(shard_count: int, cap: int | None, subject: str) -> None:
    """Refuse a ``--submit-only`` whose effective ``batch.max_concurrent_jobs``
    is below the ``shard_count`` jobs it would launch; ``subject`` names what
    is split (``"a request"``, ``"a deck list"``).

    A blocking run starts a queued shard as an earlier one is *collected*, and
    a submit-only client collects nothing: it launches every eligible job
    before it exits, so it could never start the queued ones. An unset cap
    (``None``) never refuses. The cap is compared with the **full** shard
    count, so the same check refuses a re-run over an existing shard map,
    which it leaves untouched; the cap is a submission-only field
    (:mod:`sim_batch_request_identity`), so raising it resumes that map.
    """
    if cap is None or cap >= shard_count:
        return
    raise SimError(
        f"--submit-only cannot submit {subject} split into {shard_count} "
        f"batch jobs under batch.max_concurrent_jobs = {cap}: a submit-only "
        "client launches every job before it exits, so it cannot start the "
        f"other {shard_count - cap} later. Raise the cap to at least "
        f"{shard_count}, unset it, or run without --submit-only",
        code=SUBMIT_ONLY_CONCURRENCY_CAP_CODE,
    )


def check_shard_map_filename(manifest_path: str) -> None:
    """Refuse a shard map whose basename is not the fixed
    :data:`sim_batch.BATCH_SHARDS_FILENAME` (issue #8503). The one definition
    of the check and its message for both ``--attach`` handlers (the corner
    grid's :func:`attach_batch_shards` and the deck list's
    ``_load_shard_map``); it runs before the file is opened, so a caller who
    archived a map under another name is told about the filename rather than
    sent to look at the request digest."""
    basename = os.path.basename(manifest_path)
    if basename != sim_batch.BATCH_SHARDS_FILENAME:
        directory = os.path.dirname(os.path.abspath(manifest_path))
        raise SimError(
            f"--attach {manifest_path}: a shard map must be named exactly "
            f"{sim_batch.BATCH_SHARDS_FILENAME} (got {basename!r}); copy or "
            f"rename it to "
            f"{os.path.join(directory, sim_batch.BATCH_SHARDS_FILENAME)}, or "
            "pass a job id",
            code=sim_batch.BATCH_SHARD_FILENAME_CODE,
        )


def load_resume_shard_map(
    path: str, fingerprint: str, request: dict[str, Any], *, run: Any = None
) -> tuple[dict[str, Any], list[dict[str, Any]], int] | None:
    """Read + validate the retained shard map at ``path`` (issue #5775):
    ``None`` when there is no map, or a well-formed one listing no shards --
    an inert file, not a stale one. An unreadable map, or one written for a
    different fingerprint/request, refuses with
    :data:`sim_batch.BATCH_SHARD_MANIFEST_CODE` -- never a silent attach of
    stale results. ``run`` (the run's ``RunFingerprint``) only words that
    refusal (issue #11581)."""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        hosts = int(document["hosts"])
        entries = sim_batch_shard_map.active_entries(document, hosts)
        map_fingerprint = str(document["fingerprint"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            f"--resume: shard map {path} is unreadable ({exc}); delete it "
            "or drop --resume",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    if not document["shards"]:
        return None
    if map_fingerprint != fingerprint:
        raise mismatch_error(path, document, fingerprint, False, run=run)
    mismatch = shard_map_mismatch(document, request)
    if mismatch is not None:
        raise SimError(
            f"--resume: shard map {path} was submitted from a different "
            f"request ({mismatch}); re-run with exactly the request the "
            "shards were submitted from",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    sim_batch_init_lines.refuse_map("--resume", path, document, request)
    document["shards"] = entries
    return document, entries, hosts


def gate_partial_shard(fleet: Any, index: int, prior: dict[str, Any]) -> None:
    """``--attach <map> --collect-partial``: read one shard's ``status.json``
    once, never waiting. Returns for a shard in a terminal state (collected
    as in a plain attach); raises for any other, which
    :func:`sim_remote._run_sharded` reports as a ``lost_shard`` per unit
    with this reason. Nothing is launched: a shard the map records as
    ``submitted`` (never launched) is reported as unlaunched.
    """
    job_id = str(prior["job_id"])
    if prior.get("state") == "submitted":
        state = "unlaunched"
    else:
        try:
            status = sim_batch._read_status(
                fleet.config, job_id, sim_batch._run_subprocess
            )
        except Exception:  # - an unreadable status is "unknown"
            status = None
        seen = observed_state(status)
        state = seen or "unknown"
        if seen:
            record_observed_launch(fleet.manifest, index, job_id, seen)
    if state in sim_batch.BATCH_TERMINAL_STATES:
        return
    fleet.unfinished[index] = {"index": index, "job_id": job_id, "state": state}
    raise sim_batch.BatchError(
        f"shard still unfinished (--collect-partial): remote job {job_id} "
        f"is {state}; re-run --attach (without --collect-partial) or "
        "--resume with verifiable inputs to finish it",
        code="batch_shard_unfinished",
    )


def with_unfinished(
    environment: dict[str, Any] | None,
    unfinished: dict[int, dict[str, Any]],
    manifest: Any,
) -> dict[str, Any] | None:
    """``environment`` plus ``unfinished_shards[]`` (index order),
    ``resumable`` and ``shard_map`` when ``--collect-partial`` left shards.
    ``shard_map`` is repo-relative when the map lies inside a git repo
    (issue #5542)."""
    if not unfinished:
        return environment
    return {
        **(environment or {}),
        "unfinished_shards": [unfinished[i] for i in sorted(unfinished)],
        "resumable": True,
        "shard_map": _batch_common.repo_relative_str(manifest.path),
    }


def attach_shard(fleet: Any, shard_points: list[Any], index: int) -> Any:
    """One shard of ``--attach <shard map>`` (issue #4620): re-attach the job
    the map records for it, never submit one. A shard the map has no matching
    job for is lost (``--collect-partial`` first reads its status once)."""
    manifest = fleet.manifest
    # Uncovered units form a trailing group with no corresponding job.
    prior = (
        manifest.prior.get(str(index))
        if manifest is not None and index < manifest.hosts
        else None
    )
    if prior is None or prior["units_sha256"] != sim_batch._units_digest(shard_points):
        raise sim_batch.BatchError(
            f"--attach: the shard map has no job for shard {index} "
            f"({len(shard_points)} unit(s); they differ from the submitted ones)",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    if fleet.collect_partial:
        gate_partial_shard(fleet, index, prior)
    unlaunched = prior.get("state") == "submitted"
    if unlaunched:
        hold_for_submitter(fleet, index, str(prior["job_id"]))
    attached = fleet._run_job(
        shard_points,
        str(prior["job_id"]),
        attach=True,
        index=index,
        launch_if_unlaunched=unlaunched,
        launching=prior.get("state") == "launching",
    )
    sim_batch._mark_collected(manifest, index, attached)
    return sim_batch._mark_resumed(attached, True)


def hold_for_submitter(fleet: Any, index: int, job_id: str) -> None:
    """Leave an unlaunched shard to a live submitter (issue #12049): raise, as
    :func:`gate_partial_shard` does, instead of launching it a second time."""
    if (reason := sim_batch_owner.hold_back(fleet.manifest.path)) is None:
        return
    fleet.unfinished[index] = {"index": index, "job_id": job_id, "state": "unlaunched"}
    raise sim_batch.BatchError(
        f"--attach: shard {index} (job {job_id}) is not launched yet and {reason}; "
        "not launching it",
        code=sim_batch_owner.LIVE_CODE,
    )


def warn_unlaunched(manifest: Any, hosts: int) -> None:
    """Tell the caller about shards left submitted but never launched, and how
    to launch them (issue #3896)."""
    if manifest is None or not manifest.unlaunched():
        return
    print_diagnostic(
        f"klt sim: {manifest.unlaunched()} of {hosts} batch job(s) were "
        f"submitted but never launched. For verifiable inputs, rerun with "
        f"--resume and the same outdir to launch them (shard map: {manifest.path})"
    )


def attach_batch_shards(
    *,
    manifest_path: str,
    config: sim_batch.BatchConfig,
    corner_points: list[sim_batch.CornerPoint],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    request: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    shard_fingerprint: ShardFingerprint | None,
    collect_partial: bool = False,
    adopt_legacy_fingerprint: bool = False,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """``--attach <shard map>`` (issue #4620): wait for every shard a
    sharded ``--submit-only`` recorded and merge them exactly as the blocking
    sharded run does. The map must belong to this request (digest and
    fingerprint; only the PDK requirement changing is tolerated, issue
    #10900, or only the nonces keyed on worker-resolved includes, #11581 --
    then every collected shard reports those entries unverified); a shard
    whose job is gone is reported lost, never resubmitted. A pre-#8390 map is
    read without being written under ``--collect-partial
    --adopt-legacy-fingerprint`` (issue #11555)."""
    check_shard_map_filename(manifest_path)
    try:
        with open(manifest_path, encoding="utf-8") as handle:
            document = json.load(handle)
        hosts = int(document["hosts"])
        stored = str(document["fingerprint"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        refuse_retired_map(manifest_path, exc, code=sim_batch.BATCH_SHARD_MANIFEST_CODE)
        raise SimError(
            sim_batch_shard_fingerprint.unreadable_message(
                manifest_path, exc, attach=True
            ),
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    mismatch = shard_map_mismatch(document, request)
    if mismatch is not None:
        raise SimError(
            f"--attach: shard map {manifest_path} was submitted from a "
            f"different request ({mismatch}); pass the request the shards "
            "were submitted from",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    sim_batch_init_lines.refuse_map("--attach", manifest_path, document, request)
    fingerprint, legacy = sim_batch_shard_fingerprint.attach_admitted(
        manifest_path,
        document,
        request,
        shard_fingerprint,
        requested=adopt_legacy_fingerprint,
    )
    try:
        corners, engine_version, environment = sim_batch._run_batch_fleet(
            corner_points=corner_points,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=os.path.dirname(os.path.abspath(manifest_path)),
            request=request,
            hosts=hosts,
            measurements_spec=measurements_spec,
            request_dir=request_dir,
            config=config,
            shard_fingerprint=fingerprint or stored,
            resume=True,
            attach_only=True,
            collect_partial=collect_partial,
            legacy_adoption=legacy,
            read_only=adopt_legacy_fingerprint and collect_partial,
        )
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    run = shard_fingerprint if isinstance(shard_fingerprint, RunFingerprint) else None
    unverified = sim_batch_shard_nonce.tolerance(document, run)
    return (
        corners,
        engine_version,
        sim_batch_shard_nonce.mark_unverified(environment, unverified),
    )
