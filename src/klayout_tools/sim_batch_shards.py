"""Request identity and shard scoping for ``--submit-only``, ``--attach``
and ``--resume`` (issues #4620, #4878); split out of :mod:`sim_batch_async`."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from typing import Any

from . import _batch_common, sim_batch, sim_batch_shard_map
from ._broken_pipe import print_diagnostic
from .sim_errors import SimError

#: ``request.batch`` fields that steer submission only (how long to wait for
#: spot capacity, how many jobs to keep in flight) and never change what a
#: shard computes. They are left out of :func:`request_sha256` so a sharded
#: ``--submit-only --wait-for-capacity`` can be collected by an
#: ``--attach <map>`` that (by design) cannot repeat that flag (issue #4878).
_SUBMISSION_ONLY_BATCH_FIELDS = ("capacity_wait_s", "max_concurrent_jobs")

#: ``error.code`` of a ``--submit-only`` whose effective concurrency cap is
#: below its shard count: a split deck list (#9978) and a split corner
#: request (#11253) alike.
SUBMIT_ONLY_CONCURRENCY_CAP_CODE = "submit_only_concurrency_cap"
SUBMIT_ONLY_UNSUPPORTED_CODE = "submit_only_unsupported"


ShardFingerprint = str | Callable[[], str]


def resolve_fingerprint(value: ShardFingerprint | None) -> str | None:
    """Read the fingerprint inputs once dispatch has selected a shard map."""
    return value() if callable(value) else value


def _canonical_sha256(document: Any) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def legacy_request_sha256(request: dict[str, Any]) -> str:
    """The digest of the whole request document, as maps written before
    issue #4878 recorded it; ``--attach`` still accepts it."""
    return _canonical_sha256(request)


def request_sha256(request: dict[str, Any]) -> str:
    """Digest of the request document (canonical JSON), so a caller can tie a
    later status read back to the request it submitted. Submission-only
    ``batch`` fields (:data:`_SUBMISSION_ONLY_BATCH_FIELDS`) are excluded."""
    return _canonical_sha256(without_submission_only(request))


def corner_request_sha256(request: dict[str, Any]) -> str:
    """:func:`request_sha256` that also drops a ``batch`` block the exclusion
    emptied, so a request that never had one (``--wait-for-capacity`` folds
    ``batch.capacity_wait_s`` in) hashes the same as the original file
    (issue #5194). Used by corner receipts and shard maps."""
    return _canonical_sha256(without_submission_only(request, drop_empty=True))


receipt_request_sha256 = corner_request_sha256


def without_submission_only(
    request: dict[str, Any], *, drop_empty: bool = False
) -> dict[str, Any]:
    """The request fields used to identify and collect an already submitted job."""
    batch = request.get("batch")
    if drop_empty and batch == {}:
        return {k: v for k, v in request.items() if k != "batch"}
    if not (
        isinstance(batch, dict)
        and any(k in batch for k in _SUBMISSION_ONLY_BATCH_FIELDS)
    ):
        return request
    kept = {k: v for k, v in batch.items() if k not in _SUBMISSION_ONLY_BATCH_FIELDS}
    if drop_empty and not kept:
        return {k: v for k, v in request.items() if k != "batch"}
    return {**request, "batch": kept}


def request_section_digests(
    request: dict[str, Any], *, split_options: bool | None = None
) -> dict[str, str]:
    """Hash each request field, splitting batch and nonempty options by key.

    When comparing an existing map, use the granularity it recorded for options.
    """
    if split_options is None:
        split_options = bool(request.get("options"))
    sections: dict[str, str] = {}
    for key, value in without_submission_only(request).items():
        if isinstance(value, dict) and (
            key == "batch" or (key == "options" and split_options)
        ):
            for sub, sub_value in value.items():
                sections[f"{key}.{sub}"] = _canonical_sha256(sub_value)[:12]
        else:
            sections[key] = _canonical_sha256(value)[:12]
    return sections


def differing_request_fields(
    recorded: dict[str, str], request: dict[str, Any]
) -> list[str]:
    """Fields whose digest differs between a map's record and ``request``."""
    split_options = None
    if any(key.startswith("options.") for key in recorded):
        split_options = True
    elif "options" in recorded:
        split_options = False
    current = request_section_digests(request, split_options=split_options)
    return sorted(
        key
        for key in set(recorded) | set(current)
        if recorded.get(key) != current.get(key)
    )


def shard_map_request_fields(request: dict[str, Any]) -> dict[str, Any]:
    """The request identity a shard map records (issue #4878)."""
    return {
        "request_sha256": corner_request_sha256(request),
        "request_sections": request_section_digests(request),
    }


def shard_map_mismatch(document: dict[str, Any], request: dict[str, Any]) -> str | None:
    """Why ``request`` is not the one ``document`` (a shard map) was submitted
    from: ``None`` when it is (or the map records no digest), else the text to
    show the caller."""
    recorded = document.get("request_sha256")
    current = corner_request_sha256(request)
    if recorded in (None, current, legacy_request_sha256(request)):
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


def shard_points_for_job(
    artifacts_dir: str, job_id: str, corner_points: list[Any]
) -> list[Any] | None:
    """The slice of ``corner_points`` one shard job of a sharded submit ran,
    read from the shard map in ``artifacts_dir`` (issue #4878); ``None`` when
    no map there lists ``job_id`` (a plain single-job attach)."""
    try:
        path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        hosts = int(document["hosts"])
        entry = next(e for e in document["shards"] if e.get("job_id") == job_id)
        wanted = entry["units_sha256"]
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None
    for points in sim_batch._shard_corner_points(corner_points, hosts):
        if points and sim_batch._units_digest(points) == wanted:
            return points
    return None


def shard_scoped_points(resolved: Any, attach_job_id: str | None) -> list[Any]:
    """``resolved.corner_points`` narrowed to one shard's slice when
    ``--attach`` names a shard job of a sharded submit: a bare shard job
    returns only its own corners, so the echo is compared against that slice
    (issue #4878). Otherwise unchanged."""
    points = resolved.corner_points
    if (
        resolved.backend != "batch"
        or attach_job_id is None
        or attach_job_id.endswith(".json")
        or resolved.artifacts_dir is None
    ):
        return points
    shard = shard_points_for_job(resolved.artifacts_dir, attach_job_id, points)
    return points if shard is None else shard


def mismatch_error(
    path: str, stored: dict[str, Any], fingerprint: str, submit_only: bool
) -> Exception:
    """Refusal for a shard map written for a different request. Issue #4979:
    a ``--submit-only`` caller passed no ``--resume``, so name what they ran
    and keep the first request's map (and its ``--attach`` path) intact."""
    difference = sim_batch._manifest_difference(stored["fingerprint"], fingerprint)
    if submit_only:
        message = (
            f"--submit-only: shard map {path} belongs to a different request "
            f"({difference}); use a distinct -o directory for this request, or "
            "finish/attach the first one (deleting the map would lose its "
            "--attach path)"
        )
    else:
        message = (
            f"--resume: shard map {path} was written for a different request "
            f"({difference}); delete it or drop --resume"
        )
    return SimError(message, code=sim_batch.BATCH_SHARD_MANIFEST_CODE)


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
    (:data:`_SUBMISSION_ONLY_BATCH_FIELDS`), so raising it resumes that map.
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


def read_shard_manifest(
    path: str, fingerprint: str, submit_request: dict[str, Any] | None
) -> tuple[dict[str, Any], int, dict[str, dict[str, Any]]]:
    """Read active dispatch slots and validate identity before reusing any job."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        stored_hosts = int(data["hosts"])
        entries = sim_batch_shard_map.active_entries(data, stored_hosts)
        shards = {str(int(entry["index"])): entry for entry in entries}
        if len(shards) != len(entries):
            raise ValueError("duplicate shard index")
        if len({entry["job_id"] for entry in entries}) != len(entries):
            raise ValueError("duplicate shard job id")
        stored_fingerprint = data["fingerprint"]
        if data.get("schema_version") != 1:
            raise ValueError("unsupported schema_version")
        for entry in shards.values():
            str(entry["job_id"])
            str(entry["units_sha256"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            f"--resume: shard map {path} is unreadable ({exc}); delete it "
            "or drop --resume (resuming would otherwise re-submit shards "
            "that may already have finished)",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    # Issue #4821: ``hosts`` is not identity; resume re-splits remaining units.
    if stored_fingerprint != fingerprint:
        raise mismatch_error(path, data, fingerprint, submit_request is not None)
    if submit_request is not None:
        mismatch = shard_map_mismatch(data, submit_request)
        if mismatch is not None:
            raise SimError(
                f"--submit-only: shard map {path} belongs to a different request "
                f"({mismatch}); use a distinct -o directory for this request",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
    return data, stored_hosts, shards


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
    path: str, fingerprint: str, request: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]], int] | None:
    """Read + validate the retained shard map at ``path`` (issue #5775):
    ``None`` when there is no map, or a well-formed one listing no shards --
    an inert file, not a stale one. An unreadable map, or one written for a
    different fingerprint/request, refuses with
    :data:`sim_batch.BATCH_SHARD_MANIFEST_CODE` -- never a silent attach of
    stale results."""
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
        raise mismatch_error(path, document, fingerprint, False)
    mismatch = shard_map_mismatch(document, request)
    if mismatch is not None:
        raise SimError(
            f"--resume: shard map {path} was submitted from a different "
            f"request ({mismatch}); re-run with exactly the request the "
            "shards were submitted from",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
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
        status = None
        state = "unlaunched"
    else:
        try:
            status = sim_batch._read_status(
                fleet.config, job_id, sim_batch._run_subprocess
            )
        except Exception:  # - an unreadable status is "unknown"
            status = None
        raw = status.get("state") if status else None
        state = str(raw) if raw else "unknown"
    if state in sim_batch.BATCH_TERMINAL_STATES:
        return
    fleet.unfinished[index] = {"index": index, "job_id": job_id, "state": state}
    raise sim_batch.BatchError(
        f"shard still unfinished (--collect-partial): remote job {job_id} "
        f"is {state}; re-run --attach (without --collect-partial) or "
        "--resume to finish it",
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
    attached = fleet._run_job(
        shard_points,
        str(prior["job_id"]),
        attach=True,
        index=index,
        launch_if_unlaunched=prior.get("state") == "submitted",
        launching=prior.get("state") == "launching",
    )
    sim_batch._mark_collected(manifest, index, attached)
    return sim_batch._mark_resumed(attached, True)


def warn_unlaunched(manifest: Any, hosts: int) -> None:
    """Tell the caller about shards left submitted but never launched, and how
    to launch them (issue #3896)."""
    if manifest is None or not manifest.unlaunched():
        return
    print_diagnostic(
        f"klt sim: {manifest.unlaunched()} of {hosts} batch job(s) were "
        f"submitted but never launched; rerun with --resume and the "
        f"same outdir to launch them (shard map: {manifest.path})"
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
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """``--attach <shard map>`` (issue #4620): wait for every shard a
    sharded ``--submit-only`` recorded and merge them exactly as the blocking
    sharded run does. The map must belong to this request (digest and
    fingerprint); a shard whose job is gone is reported lost, never
    resubmitted."""
    check_shard_map_filename(manifest_path)
    try:
        with open(manifest_path, encoding="utf-8") as handle:
            document = json.load(handle)
        hosts = int(document["hosts"])
        fingerprint = str(document["fingerprint"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            f"--attach: shard map {manifest_path} is unreadable ({exc})",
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
    try:
        return sim_batch._run_batch_fleet(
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
            shard_fingerprint=resolve_fingerprint(shard_fingerprint) or fingerprint,
            resume=True,
            attach_only=True,
            collect_partial=collect_partial,
        )
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
