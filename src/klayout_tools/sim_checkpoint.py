"""Fingerprint and persist completed simulation corners for resumable sweeps."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from . import sim_analysis_overrides as _sao
from . import sim_batch_observer, sim_mismatch_scale
from ._provenance import sha256_file, sha256_file_required
from .sim_corner_point import CornerPoint
from .sim_transient_noise import key_in_fingerprint

if TYPE_CHECKING:
    from .sim_batch_netlist import BatchNetlist

DEFAULT_MC_SEED_SCOPE = "per_corner"
DEFAULT_MC_SEED_MODE = "derived"
DEFAULT_SAVE_MODE = "all"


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
    ``options.ngspice_init`` (issue #10546). With ``match_request``, corners
    recorded for another request are counted in ``superseded_corners`` and not
    reused. Reusing corners without a matching digest leaves
    ``checkpoint.request_sha256`` unset: their request is unknown.
    """
    completed, loaded_engine_version, recorded, recorded_request = _load_checkpoint(
        checkpoint_path, fingerprint
    )
    checkpoint = _Checkpoint(checkpoint_path, fingerprint)
    checkpoint.engine_identity = engine_identity
    if engine_identity is not None and (
        recorded != engine_identity
        or not all(
            engine_identity.get(field)
            for field in ("ngspice_binary", "binary_sha256", "version_banner")
        )
    ):
        checkpoint.discarded_corners = len(completed)
        checkpoint.recorded_engine_identity = recorded
        completed, loaded_engine_version = {}, None
    if match_request and recorded_request not in (None, request_sha256):
        checkpoint.superseded_corners = len(completed)
        completed, loaded_engine_version = {}, None
    if not completed or recorded_request == request_sha256:
        checkpoint.request_sha256 = request_sha256
    checkpoint.completed = dict(completed)
    checkpoint.engine_version = loaded_engine_version
    return completed, loaded_engine_version, checkpoint


def _key_in_initial_conditions(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issue #3881: a start state changes the transient result, so a changed
    map must not reuse a stored one. Keyed in only when present, leaving every
    legacy fingerprint untouched."""
    ics = {
        point.corner_id: point.initial_conditions
        for point in corner_points
        if point.initial_conditions
    }
    if ics:
        payload["initial_conditions"] = ics


def _key_in_mc_mismatch_scale(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issues #3942/#5486: corner IDs carry neither seeds nor the sigma scale,
    so a resume under another ``monte_carlo.mismatch_scale`` would reuse
    samples drawn at the old scale. Keyed in only when declared, as the
    ``(param, value)`` cards actually written -- one for a switch family, one
    per scanned sigma otherwise, so two sg13g2 runs differing only in the
    scale key differently."""
    mc_scales = sorted(
        {
            card
            for point in corner_points
            for card in sim_mismatch_scale.seed_cards(point.mc_seed)
        }
    )
    if mc_scales:
        payload["mc_mismatch_scale"] = mc_scales


def _key_in_mc_seed_options(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issues #2899/#4173: corner IDs carry no seeds, so a resume under another
    ``monte_carlo.seed_scope`` / ``seed_mode`` would reuse samples drawn from
    other seeds. Each is keyed in off its default only, so an existing
    checkpoint stays valid for a request that omits the field."""
    for field, default, key in (
        ("seed_scope", DEFAULT_MC_SEED_SCOPE, "mc_seed_scope"),
        ("seed_mode", DEFAULT_MC_SEED_MODE, "mc_seed_mode"),
    ):
        values = {
            point.mc_seed[field]
            for point in corner_points
            if point.mc_seed and field in point.mc_seed
        } - {default}
        if values:
            payload[key] = sorted(values)


def _key_in_mc_seeds(
    payload: dict[str, Any], corner_points: Sequence[CornerPoint]
) -> None:
    """Issue #8390: corner IDs carry no seeds, so a resume under another
    ``monte_carlo.seed`` (or ``seed_mode``/``seed_scope``/``vary``) would
    reuse samples drawn from the old seed. Keys one digest over each sample's
    drawn ``process_seed``/``mismatch_seed``/``rndseed``, in corner order.
    Only when some point is a Monte Carlo sample, so a non-MC fingerprint is
    unchanged; an existing MC checkpoint or shard map stops matching once."""
    rows = [
        [
            point.corner_id,
            point.mc_seed.get("process_seed"),
            point.mc_seed.get("mismatch_seed"),
            point.mc_seed.get("rndseed"),
        ]
        for point in corner_points
        if point.mc_seed
    ]
    if rows:
        blob = json.dumps(rows, separators=(",", ":")).encode("utf-8")
        payload["mc_seeds"] = hashlib.sha256(blob).hexdigest()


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
    complex_vectors: tuple[str, ...] = (),
    ngspice_options: dict[str, Any] | None = None,
    transient_noise_seed: int | None = None,
    stimulus_lines: tuple[str, ...] = (),
    pdk_requirement: dict[str, Any] | None = None,
    netlist_closure: Sequence[dict[str, Any]] = (),
    snapshot: BatchNetlist | None = None,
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
    """
    netlist_sha256, netlist_closure = (
        (snapshot.sha256, snapshot.closure_key())
        if snapshot is not None
        else (sha256_file(netlist_path), netlist_closure)
    )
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
    if osdi_preload:
        # Issue #2513: a rebuilt `.osdi` changes every device it defines, so
        # it invalidates a checkpoint exactly like an edited model library.
        # Only keyed in when declared, so a request without the option keeps
        # its pre-#2513 fingerprint (and its existing checkpoint) unchanged.
        payload["osdi_preload_sha256"] = [sha256_file(p) for p in osdi_preload]
    if save_mode != DEFAULT_SAVE_MODE:
        # Issue #2732: the saved set decides which measurements resolve, so
        # a checkpoint written under one mode never applies to the other.
        # Only keyed in off the default, so an existing checkpoint stays
        # valid for a request that omits the option.
        payload["save_mode"] = save_mode
    # These optional waveforms and stimuli affect the measurements a corner
    # returns. Omit empty sequences to preserve older checkpoint fingerprints.
    # Issue #8395: so does the include closure (`netlist_sha256` covers the
    # top deck only); it is empty for a deck without includes.
    for key, values in (
        ("save_vectors", save_vectors),
        ("complex_vectors", complex_vectors),
        ("stimulus", stimulus_lines),
        ("netlist_closure", netlist_closure),
    ):
        if values:
            payload[key] = list(values)
    if ngspice_options:
        # Issue #3111: solver options change which solves converge, so a
        # checkpoint written under other options never applies. Only keyed
        # in when declared, leaving existing fingerprints untouched.
        payload["ngspice_options"] = ngspice_options
    key_in_fingerprint(payload, transient_noise_seed)
    _key_in_mc_seed_options(payload, corner_points)
    _key_in_mc_seeds(payload, corner_points)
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
    ``local``: expanded as the deck writer does (the local runner gets no
    pin, so ``$PDK_ROOT`` is this host's environment) and keyed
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
            netlist_path, roots=sim_staging.host_resolved_roots(request)
        )
        digests = (
            sha256_file_required(item.source_path or item.local_path or "")
            for item in staged.includes
        )
        if not local:
            return offhost_closure_key(digests, staged.host_resolved_detail)
        return [
            {"sha256": digest} for digest in digests
        ] + sim_local_closure.host_resolved_key(
            [target for target, _ in staged.host_resolved_detail],
            roots=sim_staging.host_resolved_roots(request),
        )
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
) -> Callable[[], str]:
    """The run's one shared resume fingerprint (checkpoint, run history and
    shard map), computed lazily and once: :func:`_checkpoint_fingerprint`
    over ``inputs`` plus the netlist's include closure. Batch jobs and their
    shard map share the same captured source bytes."""

    @functools.cache
    def fingerprint() -> str:
        if snapshot is not None:
            return _checkpoint_fingerprint(**inputs, snapshot=snapshot)
        closure = netlist_closure_key(request, inputs["netlist_path"], local=local)
        return _checkpoint_fingerprint(**inputs, netlist_closure=closure)

    if snapshot is not None:
        # A batch member may need this identity even on its first, non-resume run.
        # The fingerprint leaves out request fields the worker still reads
        # (``options.ngspice_init``), so the request document is identity too,
        # as for a deck list. Checked here, before anything is written or sent.
        from . import sim_batch_shards

        sim_batch_observer.check_capacity_retry_inputs(
            lambda: (fingerprint(), sim_batch_shards.request_sha256(request))
        )
    return fingerprint


def _load_checkpoint(
    path: str, fingerprint: str
) -> tuple[dict[str, dict[str, Any]], str | None, Any, Any]:
    """Read a checkpoint file, returning ``({corner_id: corner_report},
    engine_version, engine_identity, request_sha256)`` -- all empty/``None``
    when the file is missing, unreadable, not valid JSON, or its own
    fingerprint does not match ``fingerprint`` (see
    :func:`_checkpoint_fingerprint`). Never raises:
    a corrupt or stale checkpoint degrades to "nothing completed yet", the
    same outcome as no checkpoint at all, rather than aborting the sweep.
    """
    nothing: tuple[dict[str, Any], None, None, None] = ({}, None, None, None)
    if not os.path.isfile(path):
        return nothing
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return nothing
    if not isinstance(data, dict) or data.get("fingerprint") != fingerprint:
        return nothing
    completed = data.get("completed")
    if not isinstance(completed, dict):
        return nothing
    version, engine = data.get("engine_version"), data.get("engine_identity")
    return completed, version, engine, data.get("request_sha256")


class _Checkpoint:
    """Incrementally persists completed corner reports to a JSON file so an
    interrupted sweep (wall-clock budget hit, orphaned parent, plain crash)
    can resume without recomputing corners that already finished.

    Only constructed when the request enables ``options.resume``/``--resume``
    (see ``run_sim``) -- writing/reading a checkpoint is an explicit opt-in,
    mirroring ``options.keep_artifacts``, so a default sweep leaves no extra
    file behind. Every :meth:`record` call flushes the *entire* completed set
    to disk immediately (via a temp-file-plus-``os.replace`` atomic write,
    never a partially-written file a concurrent resume could read) -- a
    corner report is small, and a sweep is corner-count-bounded, so this
    stays cheap relative to the ``ngspice`` run it follows. Thread-safe: both
    ``local-parallel``'s bounded dispatch window and ``_run_sharded``'s
    per-shard threads call :meth:`record` concurrently.

    A caller that holds a whole set of corners at once -- the ``batch``
    backend, whose reports all come back with the collected job -- records
    it through :meth:`record_many` instead: one flush for the set, not one
    per corner (issue #9507). Each flush re-serialises every record so far,
    so recording N corners one at a time writes ~N^2/2 of them.

    A local ngspice sweep's checkpoint also names the executable whose
    corners it holds (``engine_identity``, issue #10329), written with every
    flush so that :func:`restore_checkpoint` can tell another engine's
    record from its own. Any other sweep leaves it ``None`` and out of the
    file. ``request_sha256`` likewise names the request that produced every
    corner here, or stays ``None`` when that is not known.
    """

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    def __init__(self, path: str, fingerprint: str) -> None:
        self._path = path
        self._fingerprint = fingerprint
        self._lock = threading.Lock()
        self.completed: dict[str, dict[str, Any]] = {}
        self.engine_version: str | None = None
        self.engine_identity: dict[str, Any] | None = None
        self.discarded_corners = 0
        self.recorded_engine_identity: Any = None
        self.request_sha256: str | None = None
        self.superseded_corners = 0

    def record(
        self, corner_id: str, report: dict[str, Any], engine_version: str | None
    ) -> None:
        with self._lock:
            self.completed[corner_id] = report
            if engine_version is not None:
                self.engine_version = engine_version
            self._flush_locked()

    def record_many(
        self, items: Iterable[tuple[str, dict[str, Any]]], engine_version: str | None
    ) -> None:
        """Record ``(corner_id, report)`` pairs as :meth:`record` would, under
        one lock acquisition and one flush (issue #9507). The file ends up
        exactly where the same pairs recorded one at a time would leave it.
        An empty ``items`` records nothing: no flush, no file, and
        ``engine_version`` untouched -- a set with nothing to record must not
        create a checkpoint that did not exist."""
        with self._lock:
            items = list(items)
            if not items:
                return
            for corner_id, report in items:
                self.completed[corner_id] = report
            if engine_version is not None:
                self.engine_version = engine_version
            self._flush_locked()

    def clear(self) -> None:
        """Remove the checkpoint file once a sweep finishes with nothing
        skipped -- a fully-completed sweep has nothing left to resume, and a
        stale file left behind is a pointless leftover (its fingerprint
        guard already makes it harmless to a future *different* request,
        but there is no reason to keep it around either)."""
        with self._lock:
            self.completed = {}
            try:
                os.remove(self._path)
            except OSError:
                pass

    def _flush_locked(self) -> None:
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        tmp_path = f"{self._path}.tmp"
        payload = {
            "fingerprint": self._fingerprint,
            "engine_version": self.engine_version,
            "completed": self.completed,
        }
        if self.engine_identity is not None:
            payload["engine_identity"] = self.engine_identity
        if self.request_sha256 is not None:
            payload["request_sha256"] = self.request_sha256
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp_path, self._path)
