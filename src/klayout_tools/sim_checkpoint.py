"""Fingerprint and persist completed simulation corners for resumable sweeps."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from . import sim_analysis_overrides as _sao
from . import sim_batch_observer
from ._provenance import sha256_file, sha256_file_required
from .sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    LEGACY_FINGERPRINT_SCHEME,
    _Checkpoint,
    _load_checkpoint,
)
from .sim_checkpoint_keys import (
    DEFAULT_MC_SEED_MODE as DEFAULT_MC_SEED_MODE,
)
from .sim_checkpoint_keys import (
    DEFAULT_MC_SEED_SCOPE as DEFAULT_MC_SEED_SCOPE,
)
from .sim_checkpoint_keys import DEFAULT_SAVE_MODE as DEFAULT_SAVE_MODE
from .sim_checkpoint_keys import (
    _key_in_deck_options,
    _key_in_initial_conditions,
    _key_in_mc_mismatch_scale,
    _key_in_mc_seed_options,
    _key_in_mc_seeds,
)
from .sim_corner_point import CornerPoint
from .sim_transient_noise import key_in_fingerprint

if TYPE_CHECKING:
    from .sim_batch_netlist import BatchNetlist


def _checkpoint_path(artifacts_dir: str) -> str:
    """Where a resumable sweep's checkpoint lives: a single ``checkpoint.json``
    directly under ``artifacts_dir`` -- the same directory ``keep_artifacts``
    already writes per-corner logs/rawfiles into (see ``run_sim``'s
    docstring), so a resumable run's on-disk footprint stays in one place
    regardless of ``keep_artifacts``.
    """
    return os.path.join(artifacts_dir, "checkpoint.json")


def restore_checkpoint(
    checkpoint_path: str,
    fingerprint: str,
    *,
    engine_identity: dict[str, Any] | None = None,
    request_sha256: str | None = None,
    match_request: bool = False,
) -> tuple[dict[str, dict[str, Any]], str | None, _Checkpoint]:
    """Restore matching completed corners and the checkpoint to extend.

    With ``engine_identity`` (issue #10329) a recorded corner is reused only
    when all required fields are available and match the checkpoint. The
    fingerprint covers only the request. If the identity is incomplete or
    differs, the checkpoint reports the corners set aside through
    ``discarded_corners`` and ``recorded_engine_identity``.

    ``request_sha256`` covers fields the fingerprint omits, such as
    ``options.retry_on_convergence_error`` (issue #10546). With
    ``match_request``, corners recorded for another request are counted in
    ``superseded_corners`` and not reused. Reusing corners without a matching
    digest leaves ``checkpoint.request_sha256`` unset: their request is
    unknown.

    A file written before ``options.ngspice_init`` was fingerprinted (issue
    #11270) matches with or without those lines, so on any backend it is reused
    only when it names this request; otherwise its corners are counted in
    ``unverified_init_corners``.

    A launcher's identity also names its ``exec`` chain (issue #11664): a
    determinable chain whose files could not all be hashed prevents reuse
    like any other unreadable field.
    """
    (
        completed,
        loaded_engine_version,
        recorded,
        recorded_request,
        libraries,
        keyed,
        inits,
        retries,
    ) = _load_checkpoint(checkpoint_path, fingerprint)
    checkpoint = _Checkpoint(checkpoint_path, fingerprint)
    checkpoint.engine_identity = engine_identity
    required = ["ngspice_binary", "binary_sha256", "version_banner"]
    if engine_identity is not None and engine_identity.get("launcher_target"):
        required.append("launcher_chain_sha256")
    if engine_identity is not None and (
        recorded != engine_identity
        or not all(engine_identity.get(field) for field in required)
    ):
        checkpoint.discarded_corners = len(completed)
        checkpoint.recorded_engine_identity = recorded
        completed, loaded_engine_version = {}, None
        retries = {}
    if match_request and recorded_request not in (None, request_sha256):
        checkpoint.superseded_corners = len(completed)
        completed, loaded_engine_version = {}, None
        retries = {}
    if not keyed and (recorded_request is None or recorded_request != request_sha256):
        checkpoint.unverified_init_corners = len(completed)
        completed, loaded_engine_version = {}, None
        retries = {}
    if not completed or recorded_request == request_sha256:
        checkpoint.request_sha256 = request_sha256
    checkpoint.completed = dict(completed)
    # Worker evidence belongs to the retained result, not just its corner ID.
    checkpoint.worker_models_lib = {
        corner_id: digest
        for corner_id, digest in libraries.items()
        if corner_id in completed
    }
    checkpoint.worker_ngspice_init = {
        corner_id: block for corner_id, block in inits.items() if corner_id in completed
    }
    checkpoint.retried_units = retries
    checkpoint.engine_version = loaded_engine_version
    return completed, loaded_engine_version, checkpoint


def _checkpoint_fingerprint(
    *,
    netlist_path: str,
    models_lib: str | None,
    analysis: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    corner_points: list[CornerPoint],
    timeout_s: float,
    engine: str,
    osdi_preload: tuple[str, ...] = (),
    corner_section_libs: tuple[str, ...] = (),
    save_mode: str = DEFAULT_SAVE_MODE,
    save_vectors: tuple[str, ...] = (),
    report_terminals: tuple[str, ...] = (),
    complex_vectors: tuple[str, ...] = (),
    ngspice_options: dict[str, Any] | None = None,
    transient_noise_seed: int | None = None,
    stimulus_lines: tuple[str, ...] = (),
    pdk_requirement: dict[str, Any] | None = None,
    ngspice_init: tuple[str, ...] = (),
    netlist_closure: Sequence[dict[str, Any]] | None = None,
    snapshot: BatchNetlist | None = None,
    fingerprint_scheme: int = FINGERPRINT_SCHEME,
    terminal_voltage: dict[str, dict[str, float]] | None = None,
    unit_slice: dict[str, Any] | None = None,
) -> str:
    """A SHA-256 fingerprint of everything that determines what a sweep's
    corners actually run -- the basis for deciding whether an on-disk
    checkpoint still applies to *this* request.

    Content-hashes the netlist/model library (not just their paths -- an
    edited-in-place file at the same path must invalidate the checkpoint,
    per this issue's own acceptance criteria) alongside the analysis,
    measurement cards, engine (not ``timeout_s``: #5410), and the exact list of
    expanded corner IDs (covers the whole corner matrix, including any
    Monte Carlo expansion, since two requests that expand to a different
    corner list are not resumable against each other's progress). A
    fingerprint mismatch means "resume against a request file that has
    changed since the checkpoint was written" -- the checkpoint is treated
    as if it did not exist, never silently reused against a since-modified
    matrix (see ``run_sim``'s docstring).

    With a ``snapshot`` the top deck's digest is the snapshot's own, and the
    include-closure key is ``netlist_closure`` when given -- a recorded key
    a caller re-keys the run under (issue #11581) -- else the snapshot's
    freshly keyed one.

    ``fingerprint_scheme`` (:data:`FINGERPRINT_SCHEME`) recomputes the hash
    as a client before #8390 did (:data:`LEGACY_FINGERPRINT_SCHEME`: no drawn
    seeds, include closure or init lines), so a retained map of that scheme
    can be recognised (issue #11555).
    """
    netlist_sha256 = (
        snapshot.sha256 if snapshot is not None else sha256_file(netlist_path)
    )
    netlist_closure = (
        netlist_closure
        if netlist_closure is not None
        else (snapshot.closure_key() if snapshot is not None else [])
    )
    if fingerprint_scheme == LEGACY_FINGERPRINT_SCHEME:
        netlist_closure, ngspice_init = (), ()
    payload: dict[str, Any] = {
        "netlist_sha256": netlist_sha256,
        "models_lib_sha256": sha256_file(models_lib),
        "analysis": analysis,
        "measurements_spec": measurements_spec,
        "engine": engine,
        "corner_ids": [point.corner_id for point in corner_points],
    }
    if pdk_requirement is not None:
        payload["pdk_requirement"] = pdk_requirement
    _key_in_deck_options(payload, osdi_preload, save_mode, ngspice_options)
    # These optional waveforms and stimuli affect the measurements a corner
    # returns. Omit empty sequences to preserve older checkpoint fingerprints.
    # Issue #8395: so does the include closure (`netlist_sha256` covers the
    # top deck only); it is empty for a deck without includes.
    for key, values in (
        ("save_vectors", save_vectors),
        ("report_terminals", report_terminals),
        ("complex_vectors", complex_vectors),
        ("stimulus", stimulus_lines),
        ("netlist_closure", netlist_closure),
        ("ngspice_init", ngspice_init),  # #11270: ordered `.spiceinit` lines
    ):
        if values:
            payload[key] = list(values)
    key_in_fingerprint(payload, transient_noise_seed)
    _key_in_mc_seed_options(payload, corner_points)
    # Issue #8390 keyed the seeds; the pre-#8390 scheme keys none (#11555).
    _key_in_mc_seeds(
        payload,
        [] if fingerprint_scheme == LEGACY_FINGERPRINT_SCHEME else corner_points,
    )
    _key_in_mc_mismatch_scale(payload, corner_points)
    if any(point.nodeset for point in corner_points):
        # Issue #3036: an initial guess can change which solution a
        # multi-equilibrium circuit lands on, so a changed hint must not reuse
        # a stored result. The corner IDs above do not carry it. Only keyed
        # in when a hint exists, leaving every legacy fingerprint untouched.
        payload["nodeset"] = {
            point.corner_id: point.nodeset for point in corner_points if point.nodeset
        }
    _key_in_initial_conditions(payload, corner_points)
    # Issue #12146: the ratings decide each stored corner's verdict.
    payload.update({"terminal_voltage": terminal_voltage} if terminal_voltage else {})
    # Issue #12425: a slice's rows are stamped with its whole request.
    payload.update({"unit_slice": unit_slice} if unit_slice else {})
    if windows := _sao.windows_by_corner(corner_points):
        payload["analysis_overrides"] = windows  # issue #4970
    if corner_section_libs:
        # Issue #2522: a corner's per-section libraries determine its device
        # models exactly as `models.lib` does, so editing one must invalidate
        # the checkpoint too. Only keyed in when the request declares them, so
        # a bundle without per-section libraries keeps its pre-#2522
        # fingerprint (and its existing checkpoint) unchanged.
        payload["corner_section_libs_sha256"] = [
            sha256_file(p) for p in corner_section_libs
        ]
    blob = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def netlist_closure_key(
    request: dict[str, Any],
    netlist_path: str,
    *,
    local: bool = False,
    pdk_root: str | None = None,
) -> list[dict[str, Any]]:
    """The resume identity of ``netlist_path``'s include closure (issue #8395),
    empty when the deck includes nothing (its fingerprint stays the
    pre-#8395 value, so existing checkpoints and shard maps still resume).

    Resolved by the off-host stager's walk
    (:func:`sim_local_closure.local_closure`), in its resolution order, skipping the
    top deck (``netlist_sha256`` already covers it) -- but in its
    ``local_identity`` mode: the off-host-only refusals (the 64-file/32 MiB
    caps, an absolute `.lib` outside ``$PDK_ROOT``) say nothing about what a
    local run reads, and letting them end the walk would blank out the hashing
    of the whole ``.include`` chain. A file read here is keyed
    ``{"sha256"}`` -- verified bytes, no path, so moving the tree keeps the key.
    A directive left to the executing host is read on *this* host when
    ``local``: visited inline in the original deck search context and expanded
    as the deck writer does (``pdk_root`` is the run's PDK-root pin, which the
    deck writer puts in place of ``$PDK_ROOT``; ``None`` reads this host's
    environment, issue #10556) and keyed
    ``{"sha256"}`` for the file and its transitive closure, so editing or
    deleting it changes the key. Off-host its bytes cannot be
    verified: it is keyed ``{"host_resolved", "reason", "nonce"}``, which
    matches no earlier run, so a saved map or checkpoint is never reused on
    the strength of a target string. A genuinely unreadable closure (a missing
    include) is keyed ``[{"unresolved": <reason>, "nonce": <random>}]``: it
    differs from every resolved key *and from itself on the next run*, so
    recorded measurements never stand in for a closure that was not verified.
    """
    from . import sim_local_closure, sim_staging

    try:
        staged = sim_local_closure.local_closure(
            netlist_path,
            roots=sim_staging.host_resolved_roots(request),
            resolve_host=local,
            pdk_root=pdk_root,
        )
        digests = (
            sha256_file_required(item.source_path or item.local_path or "")
            for item in staged.includes
        )
        if not local:
            return offhost_closure_key(digests, staged.host_resolved_includes)
        return [{"sha256": digest} for digest in digests]
    except (sim_staging.IncludeStagingError, OSError) as exc:
        return unresolved_closure_key(str(exc))


def offhost_closure_key(
    include_digests: Iterable[str], host_targets: Sequence[tuple[str, str]]
) -> list[dict[str, Any]]:
    return [{"sha256": digest} for digest in include_digests] + [
        {"host_resolved": target, "reason": reason, "nonce": uuid.uuid4().hex}
        for target, reason in host_targets
    ]


def unresolved_closure_key(error: str) -> list[dict[str, Any]]:
    return [{"unresolved": error, "nonce": uuid.uuid4().hex}]


def resume_fingerprint(
    request: dict[str, Any],
    inputs: dict[str, Any],
    *,
    local: bool = False,
    snapshot: BatchNetlist | None = None,
    pdk_root: str | None = None,
    legacy_model_inputs: Callable[[], Sequence[str]] = tuple,
) -> Callable[[], str]:
    """The run's one shared resume fingerprint (checkpoint, run history and
    shard map), computed lazily and once: :func:`_checkpoint_fingerprint`
    over ``inputs`` plus the netlist's include closure. Batch jobs and their
    shard map share the same captured source bytes. ``pdk_root`` is the
    local runner's PDK-root pin, which a ``local`` closure key expands
    ``$PDK_ROOT`` with (:func:`netlist_closure_key`). The result can also key
    the same run with another PDK requirement (issue #10900), exposes the
    closure key it was keyed with, so a recorded key's nonces can be tried in
    its place (issue #11581), and recomputes the run's hash as a client before
    #8390 wrote it (issue #11555)."""
    from . import sim_batch_shards
    from .sim_batch_shard_fingerprint import RunFingerprint

    def closure_key() -> list[dict[str, Any]]:
        if snapshot is not None:
            return snapshot.closure_key()
        return netlist_closure_key(
            request, inputs["netlist_path"], local=local, pdk_root=pdk_root
        )

    def keyed(
        requirement: dict[str, Any] | None, closure: Sequence[dict[str, Any]] | None
    ) -> str:
        keyed_inputs = {**inputs, "pdk_requirement": requirement}
        return _checkpoint_fingerprint(
            **keyed_inputs, netlist_closure=closure, snapshot=snapshot
        )

    def as_before_8390(requirement: dict[str, Any] | None) -> str:
        """The hash a client before #8390 computed for this run (issue
        #11555): the same inputs under the pre-#8390 scheme."""
        return _checkpoint_fingerprint(
            **{**inputs, "pdk_requirement": requirement},
            snapshot=snapshot,
            fingerprint_scheme=LEGACY_FINGERPRINT_SCHEME,
        )

    # #8390 changed the hash of a drawn Monte Carlo schedule only. Without one
    # the two schemes coincide, so an older client's map is not evidently ours.
    drawn = any(point.mc_seed for point in inputs["corner_points"])
    staged = None if snapshot is None else snapshot.staged
    fingerprint = RunFingerprint(
        keyed,
        inputs["pdk_requirement"],
        closure_key,
        legacy=as_before_8390 if drawn else None,
        legacy_model_inputs=legacy_model_inputs,
        worker_libraries=() if staged is None else staged.worker_libraries,
    )
    if snapshot is not None:
        # A batch member may need this identity even on its first, non-resume run.
        # The fingerprint leaves out request fields the worker still reads, so
        # the request document is identity too, as for a deck list. Checked
        # here, before anything is written or sent.
        sim_batch_observer.check_capacity_retry_inputs(
            lambda: (fingerprint(), sim_batch_shards.request_sha256(request))
        )
    return fingerprint
