"""The ``--resume --adopt-legacy-fingerprint`` rewrite of a pre-#8390 shard map
and checkpoint (issue #11555), split out of
:mod:`sim_batch_legacy_fingerprint` (size ratchet).

Nothing is written until the resume has passed every check it makes on what it
would reuse (:func:`_admit`): the map, the fleet location, the circuit inputs
and any completion record. The checkpoint is written first: interrupted before
the map, the map is still a legacy one and the flag adopts it again, while the
checkpoint already loads as it stands.

A legacy ``checkpoint.json`` sits beside the map but nothing ties it to the
map's jobs, and that scheme's hash does not tell apart requests that differ
in, say, their init lines. Its corners are therefore kept only when it records
this request's own digest; otherwise they are collected again from the shard
jobs, or run again.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from . import sim_batch_legacy_fingerprint as legacy
from ._broken_pipe import print_diagnostic
from .sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    FINGERPRINT_SCHEME_KEY,
    LEGACY_FINGERPRINT_SCHEME,
    _Checkpoint,
    _load_checkpoint,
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
) -> legacy.LegacyAdoption | None:
    """``--resume``'s hook, run before the checkpoint is opened.

    ``active`` is the harvest's own gate (``--resume`` on ``batch``, neither
    dry run, submit-only nor attach). Returns ``None`` when there is nothing
    to adopt: no map, one already under the current fingerprint, or one of
    any other scheme -- the harvest's own refusal then follows. A legacy map
    is refused unless ``requested``, its provenance verifies and the resume
    could reuse it (``netlist`` and ``report_netlist`` are the run's captured
    netlist identities); then the map and checkpoint are rewritten under the
    current fingerprint, so the rest of the run needs no flag, and the adoption
    is returned."""
    from . import sim_batch
    from .sim_batch_launch_seen import publish_shard_map
    from .sim_checkpoint import _checkpoint_path

    if not active:
        return None
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    document = legacy.read_map(path)
    if document is None or not legacy.is_legacy(document, current):
        return None
    legacy.require_provenance("--resume", path, document, request)
    legacy.require_resolvable_circuit("--resume", path, current)
    stored = str(document["fingerprint"])
    now = str(current() if callable(current) else current)
    if not requested:
        raise SimError(
            f"--resume: shard map {path} was written under {legacy.LEGACY_SCHEME} "
            f"(fingerprint: map {stored[:12]}, request {now[:12]}); its "
            "finished units can be verified and kept: re-run with --resume "
            f"{legacy.FLAG}, or delete it or drop --resume",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    _admit(
        path,
        document,
        request,
        now,
        corner_points,
        artifacts_dir=artifacts_dir,
        timeout_s=timeout_s,
        netlist=netlist,
        report_netlist=report_netlist,
    )
    adoption = legacy.LegacyAdoption(path, stored, now)
    kept = _adopt_checkpoint(
        _checkpoint_path(artifacts_dir), request, now, corner_points, adoption
    )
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
    sim_batch_resume_map.read_shard_map(
        path, stored, attach=False, submit_only=False, request=request
    )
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
        path, document, request, config, "--resume"
    )


def _adopt_checkpoint(
    path: str,
    request: dict[str, Any],
    now: str,
    corner_points: list[CornerPoint],
    adoption: legacy.LegacyAdoption,
) -> int:
    """Rewrite a legacy ``checkpoint.json`` under ``now``, keeping the corners
    whose worker evidence matches this request -- only from a file that
    records this request's digest. Returns how many were kept; nothing is
    written when none were."""
    from . import sim_batch_shards

    loaded = _load_checkpoint(path, adoption.stored)
    digest = sim_batch_shards.resume_request_sha256(request)
    if loaded.completed and loaded.request_sha256 != digest:
        print_diagnostic(
            f"klt sim: notice: --resume: {path} does not record that its "
            f"{len(loaded.completed)} unit(s) were collected for this request, so none "
            "is taken from it; they are collected again from their shard jobs, "
            "or run again"
        )
        return 0
    by_id = {point.corner_id: point for point in corner_points}
    verified: dict[str, dict[str, Any]] = {}
    unverified: dict[str, str] = {}
    for corner_id, corner in loaded.completed.items():
        reason = legacy.bound_evidence(corner_id, corner, by_id.get(corner_id))
        if reason is None:
            verified[corner_id] = corner
        else:
            unverified[corner_id] = reason
    adoption.record(list(verified), unverified)
    checkpoint = _Checkpoint(path, now)
    checkpoint.request_sha256 = digest
    checkpoint.record_many(
        verified.items(),
        loaded.engine_version,
        loaded.models_lib,
        dict(loaded.ngspice_init),
    )
    return len(verified)
