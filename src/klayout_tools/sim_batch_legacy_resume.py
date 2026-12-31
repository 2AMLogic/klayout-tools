"""The ``--resume --adopt-legacy-fingerprint`` rewrite of a pre-#8390 shard map
and checkpoint (issue #11555), split out of
:mod:`sim_batch_legacy_fingerprint` (size ratchet), and of a map and checkpoint
from before #11270 that cannot say which init lines ran (#11960, #11973).
A digestless pre-#8390 map with declared lines retains the user's assertion
about those lines and other unkeyed settings in :mod:`sim_batch_init_lines`.

Nothing is written until the resume has passed every check it makes on what it
would reuse (:func:`_admit`): the map, the fleet location, the circuit inputs
and any completion record. When migrating checkpoint rows the map is written
first, so an interrupted rewrite can finish on the next resume. A blocking-map
assertion keeps no prior rows and resets the checkpoint before publishing the map.

A legacy ``checkpoint.json`` sits beside the map but nothing ties it to the
map's jobs, and that scheme's hash does not tell apart requests that differ
in, say, their init lines. Its corners are therefore kept only when it records
this request's own digest; otherwise they are collected again from the shard
jobs, or run again.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from . import sim_batch_init_lines as init_lines
from . import sim_batch_legacy_fingerprint as legacy
from ._broken_pipe import print_diagnostic
from .sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    FINGERPRINT_SCHEME_KEY,
    LEGACY_FINGERPRINT_SCHEME,
    _Checkpoint,
    _load_checkpoint,
    _LoadedCheckpoint,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch_shards import ShardFingerprint
    from .sim_corner_point import CornerPoint


def adopt_for_resume(
    artifacts_dir: str,
    request: dict[str, Any],
    current: ShardFingerprint | None,
    corner_points: list[CornerPoint],
    *,
    requested: bool,
    active: bool,
    timeout_s: float,
    netlist: Any,
    report_netlist: Any,
) -> legacy.LegacyAdoption | init_lines.InitAdoption | None:
    """``--resume``'s hook, run before the checkpoint is opened. An adoption
    the map already records is finished first.

    ``active`` is the harvest's gate for a blocking batch resume. The map
    must match either the current fingerprint or the pre-#8390 fingerprint.
    A matching current map can assert that no lines were declared. A legacy
    map needs its request digest, or the explicit assertion for a blocking
    campaign with declared lines. Only digest-backed legacy adoption can
    also rekey attributable checkpoint rows."""
    from . import sim_batch

    if not active:
        return None
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    document = legacy.read_map(path)
    if document is None:
        return None
    admission: dict[str, Any] = {
        "artifacts_dir": artifacts_dir,
        "timeout_s": timeout_s,
        "netlist": netlist,
        "report_netlist": report_netlist,
    }
    candidate = init_lines.legacy_candidate(document, request)
    stored = str(document["fingerprint"])
    now = str(current() if callable(current) else current)
    if stored == now:
        if any(
            isinstance(document.get(key), dict)
            for key in (legacy.ADOPTED_KEY, init_lines.ADOPTED_KEY)
        ):
            _finish_adoption(path, document, request, now, corner_points, **admission)
        elif (
            requested
            and init_lines.adoptable(document, request)
            and document.get("shards")
        ):
            _refuse_completion_record(path, artifacts_dir)
            return _adopt_unkeyed(
                path, document, request, now, corner_points, **admission
            )
        return None
    if not legacy.is_legacy(document, current):
        if candidate:
            raise SimError(
                f"--resume: shard map {path} was written for a different request; "
                f"{legacy.FLAG} requires a matching pre-#8390 Monte Carlo fingerprint. "
                "Keep the map and use the original request or collect by job id.",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        return None
    _require_legacy_resume(
        path, document, request, current, now, requested=requested, candidate=candidate
    )
    if candidate:
        _refuse_completion_record(path, artifacts_dir)
    _admit(path, document, request, now, corner_points, **admission)
    if candidate:
        return _adopt_legacy_blocking(path, document, request, now, artifacts_dir)
    return _adopt_with_digest(
        path, document, request, now, corner_points, artifacts_dir
    )


def _refuse_completion_record(path: str, artifacts_dir: str) -> None:
    """Before a fresh init-line adoption. Nothing ties a completion record to a
    map not yet adopted, and replaying another run's record would drop the map
    without checking one of its jobs."""
    from . import sim_batch, sim_batch_complete

    record = sim_batch_complete.record_path(artifacts_dir)
    if os.path.isfile(record):
        raise SimError(
            f"--resume {legacy.FLAG}: completion record {record} cannot be tied "
            f"to the jobs of shard map {path}. Move the record out of the output "
            "directory to adopt the map, or keep both and use another directory.",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )


def _require_legacy_resume(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    current: ShardFingerprint | None,
    now: str,
    *,
    requested: bool,
    candidate: bool,
) -> None:
    """Require a matching digest or the explicit blocking-map assertion."""
    from . import sim_batch

    if not candidate:
        legacy.require_provenance("--resume", path, document, request)
    legacy.require_resolvable_circuit("--resume", path, current)
    if requested:
        return
    if candidate:
        init_lines.refuse_legacy_blocking("--resume", path)
    stored = str(document["fingerprint"])
    raise SimError(
        f"--resume: shard map {path} was written under {legacy.LEGACY_SCHEME} "
        f"(fingerprint: map {stored[:12]}, request {now[:12]}); its "
        "finished units can be verified and kept: re-run with --resume "
        f"{legacy.FLAG}, or use a new output directory for a fresh run",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def _adopt_with_digest(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    now: str,
    corner_points: list[CornerPoint],
    artifacts_dir: str,
) -> legacy.LegacyAdoption:
    """Migrate the digest-backed map and its attributable checkpoint rows."""
    from .sim_batch_launch_seen import publish_shard_map
    from .sim_checkpoint import _checkpoint_path

    stored = str(document["fingerprint"])
    adoption = legacy.LegacyAdoption(path, stored, now)
    checkpoint_path = _checkpoint_path(artifacts_dir)
    loaded = _judge_checkpoint(checkpoint_path, request, corner_points, adoption)
    document["fingerprint"] = now
    document[FINGERPRINT_SCHEME_KEY] = FINGERPRINT_SCHEME
    record: dict[str, Any] = {
        "fingerprint": stored,
        "fingerprint_scheme": LEGACY_FINGERPRINT_SCHEME,
    }
    if adoption.unverified:
        record[legacy.CHECKPOINT_EXCLUDED_KEY] = adoption.unverified
    if adoption.verified:
        record[legacy.CHECKPOINT_VERIFIED_KEY] = sorted(adoption.verified)
    document[legacy.ADOPTED_KEY] = record
    publish_shard_map(path, document)
    kept = _rewrite_checkpoint(
        checkpoint_path,
        now,
        loaded,
        set(adoption.verified),
        _request_digest(request),
    )
    print_diagnostic(
        f"klt sim: --resume: shard map {path} was written under "
        f"{legacy.LEGACY_SCHEME}; its fingerprint ({stored[:12]}) is this "
        f"request's under that scheme, so it is adopted under the current one "
        f"({now[:12]}); {kept} checkpointed unit(s) kept"
    )
    legacy.notice_unverified(adoption, "--resume")
    return adoption


def _admit(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    now: str,
    corner_points: list[CornerPoint],
    *,
    artifacts_dir: str,
    timeout_s: float,
    netlist: Any,
    report_netlist: Any,
) -> None:
    """Raise what ``--resume`` would raise about the state it is to reuse, while
    the map and checkpoint are still as the older client wrote them: an
    unreadable map, a library only the worker reads (#10632), a completion
    record of another run, or jobs at another location than this environment
    resolves."""
    from . import (
        sim_batch,
        sim_batch_complete,
        sim_batch_resume_map,
        sim_batch_submit_plan,
        sim_batch_worker_library,
    )

    stored = str(document["fingerprint"])
    try:
        sim_batch_resume_map.read_shard_map(
            path, stored, attach=False, submit_only=False, request=request
        )
    except SimError as exc:
        if exc.__cause__ is None:
            raise
        raise SimError(
            f"--resume {legacy.FLAG}: shard map {path} is unreadable "
            f"({exc.__cause__}). Keep the map and collect individual shards by job id.",
            code=exc.code,
        ) from exc
    record = sim_batch_complete.record_path(artifacts_dir)
    sim_batch_worker_library.refuse_retained_results(
        netlist, record, artifacts_dir, stored, request
    )
    sim_batch_complete.load(
        record,
        now,
        corner_points,
        sim_batch_complete.netlist_identity(report_netlist),
        request,
    )
    config = sim_batch.resolve_batch_config(
        request,
        corner_count=len(corner_points),
        timeout_s=timeout_s,
        check_budget_ceiling=False,
    )
    sim_batch_submit_plan.verify_corner_location(
        path, document, request, config, f"--resume {legacy.FLAG}"
    )


def _request_digest(request: dict[str, Any]) -> str:
    from . import sim_batch_shards

    return sim_batch_shards.resume_request_sha256(request)


def _judge_checkpoint(
    path: str,
    request: dict[str, Any],
    corner_points: list[CornerPoint],
    adoption: legacy.LegacyAdoption,
) -> _LoadedCheckpoint:
    """Record on ``adoption`` which corners of a legacy ``checkpoint.json`` have
    worker evidence matching this request -- only from a file that records this
    request's digest. Returns the file as read; nothing is written."""
    loaded = _load_checkpoint(path, adoption.stored)
    if loaded.completed and loaded.request_sha256 != _request_digest(request):
        print_diagnostic(
            f"klt sim: notice: --resume: {path} does not record that its "
            f"{len(loaded.completed)} unit(s) were collected for this request, so none "
            "is taken from it; they are collected again from their shard jobs, "
            "or run again"
        )
        return loaded
    by_id = {point.corner_id: point for point in corner_points}
    verified: list[str] = []
    unverified: dict[str, str] = {}
    for corner_id, corner in loaded.completed.items():
        reason = legacy.bound_evidence(corner_id, corner, by_id.get(corner_id))
        if reason is None:
            verified.append(corner_id)
        else:
            unverified[corner_id] = reason
    adoption.record(verified, unverified)
    return loaded


def _rewrite_checkpoint(
    path: str,
    now: str,
    loaded: _LoadedCheckpoint,
    keep: set[str],
    request_sha256: str | None = None,
) -> int:
    """Rewrite the checkpoint read as ``loaded`` under ``now`` with the corners
    in ``keep``. Returns how many were kept; nothing is written when none were."""
    kept = [
        (corner_id, corner)
        for corner_id, corner in loaded.completed.items()
        if corner_id in keep and not legacy.never_ran(corner)
    ]
    checkpoint = _Checkpoint(path, now)
    checkpoint.request_sha256 = request_sha256
    checkpoint.record_many(
        kept,
        loaded.engine_version,
        loaded.models_lib,
        dict(loaded.ngspice_init),
    )
    return len(kept)


def _finish_adoption(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    now: str,
    corner_points: list[CornerPoint],
    **admission: Any,
) -> None:
    """Apply a recorded adoption to a checkpoint the run that recorded it did
    not get to rewrite. A checkpoint already rewritten is left alone."""
    from .sim_checkpoint import _checkpoint_path

    checkpoint_path = _checkpoint_path(admission["artifacts_dir"])
    entry = document.get(init_lines.ADOPTED_KEY)
    if isinstance(entry, dict):
        if init_lines.PRE_8390 in entry:
            init_lines.require_asserted_request(
                f"--resume: shard map {path}", entry, request
            )
            # The checkpoint was reconciled before publishing this assertion.
            return
        loaded = _load_checkpoint(checkpoint_path, now)
        pending = not loaded.init_keyed and loaded.request_sha256 is None
        fields: tuple[str, ...] = ("worker_verified_units", "asserted_units")
        digest = None
    else:
        entry = document[legacy.ADOPTED_KEY]
        loaded = _load_checkpoint(checkpoint_path, str(entry.get("fingerprint")))
        digest = _request_digest(request)
        pending = loaded.request_sha256 == digest
        fields = (legacy.CHECKPOINT_VERIFIED_KEY,)
    keep = {unit for field in fields for unit in entry.get(field) or ()}
    if pending and keep & loaded.completed.keys():
        _admit(path, document, request, now, corner_points, **admission)
        _rewrite_checkpoint(checkpoint_path, now, loaded, keep, digest)


def _adopt_legacy_blocking(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    now: str,
    artifacts_dir: str,
) -> init_lines.InitAdoption:
    """Rekey the map only after removing checkpoint rows from earlier assertions."""
    from .sim_batch_launch_seen import publish_shard_map
    from .sim_checkpoint import _checkpoint_path

    options = request["options"]
    assertion = {
        "stored_fingerprint": document["fingerprint"],
        "ngspice_init": options["ngspice_init"],
        "drawn_seeds": "worker_evidence",
        "unkeyed_request_settings": "user_assertion",
        "asserted_request_sha256": _request_digest(request),
    }
    if options.get("threads_per_worker") is not None:
        assertion["threads_per_worker"] = options["threads_per_worker"]
    adoption = init_lines.InitAdoption.start(path, document, assertion)
    # Even a current-format checkpoint may belong to a prior adoption of
    # this map. No verdict has been established under this assertion yet.
    # Clear it before publishing the map, so either side of a stop is safe.
    checkpoint_path = _checkpoint_path(artifacts_dir)
    if os.path.isfile(checkpoint_path):
        _Checkpoint(checkpoint_path, now).flush()
    document["fingerprint"] = now
    document[FINGERPRINT_SCHEME_KEY] = FINGERPRINT_SCHEME
    publish_shard_map(path, document)
    print_diagnostic(
        f"klt sim: --resume: adopted pre-#8390 shard map {path} on your assertion "
        "of the init lines and unkeyed request settings; checking worker seeds "
        "and init observations as each old job is collected"
    )
    return adoption


def _adopt_unkeyed(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    now: str,
    corner_points: list[CornerPoint],
    **admission: Any,
) -> init_lines.InitAdoption:
    """Adopt a matching current fingerprint whose init lines are unknown."""
    from .sim_batch_launch_seen import publish_shard_map
    from .sim_checkpoint import _checkpoint_path

    _admit(path, document, request, now, corner_points, **admission)
    adoption = init_lines.InitAdoption.start(path, document)
    checkpoint_path = _checkpoint_path(admission["artifacts_dir"])
    loaded = _judge_unkeyed_checkpoint(checkpoint_path, now, adoption)
    publish_shard_map(path, document)
    kept = _rewrite_checkpoint(
        checkpoint_path, now, loaded, adoption.verified | adoption.asserted
    )
    print_diagnostic(
        f"klt sim: --resume: shard map {path} does not record which "
        "options.ngspice_init lines its jobs ran; adopted on your assertion "
        f"that they declared none ({legacy.FLAG}); {kept} checkpointed unit(s) "
        "kept"
    )
    legacy.notice_unverified(adoption, "--resume")
    return adoption


def _judge_unkeyed_checkpoint(
    path: str, now: str, adoption: init_lines.InitAdoption
) -> _LoadedCheckpoint:
    """Record on ``adoption`` which corners of a checkpoint of this fingerprint
    that predates the init-line key have recorded worker evidence that does not
    contradict the assertion. One already marked, or naming a request, is left
    to the ordinary reuse rule. Returns the file as read; nothing is written."""
    loaded = _load_checkpoint(path, now)
    if loaded.init_keyed or loaded.request_sha256 is not None:
        return loaded
    verified: list[str] = []
    unverified: dict[str, str] = {}
    for corner_id, corner in loaded.completed.items():
        if legacy.never_ran(corner):
            continue
        init = loaded.ngspice_init.get(corner_id)
        observed = {"worker_environment": {"ngspice_init": init}}
        reason = adoption.judge(corner_id, corner, None, observed)
        if reason is None:
            verified.append(corner_id)
        else:
            unverified[corner_id] = reason
    adoption.record(verified, unverified)
    return loaded
