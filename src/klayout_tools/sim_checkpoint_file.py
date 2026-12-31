"""``checkpoint.json`` itself: reading it back and rewriting it as corners
finish. :mod:`klayout_tools.sim_checkpoint` decides what a file may be reused
for."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterable
from typing import Any, NamedTuple

from .sim_batch_errored_retry import attempts_in, recorded_attempts
from .sim_batch_reuse import (
    recorded_init_payload,
    recorded_libraries,
    recorded_ngspice_init,
    recorded_payload,
)

#: Written into every checkpoint whose fingerprint keys ``options.ngspice_init``
#: (issue #11270). A file without it may have run under lines it does not show.
INIT_KEYED = "fingerprint_keys_ngspice_init"

#: Written into every checkpoint and shard map this client writes (issue
#: #11555): the scheme that computed its ``fingerprint``. An artifact without
#: it predates recorded schemes, so a hash mismatch cannot say whether the
#: client or a fingerprinted input changed.
FINGERPRINT_SCHEME_KEY = "fingerprint_scheme"
#: The current scheme: keys the Monte Carlo drawn seeds (#8390), the netlist
#: include closure (#8395) and ``options.ngspice_init`` (#11270).
FINGERPRINT_SCHEME = 1
#: The pre-#8390 scheme, which keyed none of those three. No artifact records
#: it; a map of that scheme is recognised by recomputing under it.
LEGACY_FINGERPRINT_SCHEME = 0


class _LoadedCheckpoint(NamedTuple):
    """What a checkpoint file records; every per-corner map is keyed by id."""

    completed: dict[str, dict[str, Any]]
    engine_version: str | None
    engine_identity: Any
    request_sha256: Any
    models_lib: dict[str, str]  # worker library hash (issue #10653)
    init_keyed: bool
    ngspice_init: dict[str, dict[str, Any]]  # observed init (issue #11663)
    retry_attempts: dict[str, int]  # --retry-errored ledger (issue #11689)


def _load_checkpoint(path: str, fingerprint: str) -> _LoadedCheckpoint:
    """Read a checkpoint file. Every field is empty/``None``/``False`` when the
    file is
    missing, unreadable, not valid JSON, or its own fingerprint does not match
    ``fingerprint`` (see :func:`_checkpoint_fingerprint`). Never raises: a
    corrupt or stale checkpoint degrades to "nothing completed yet", the same
    outcome as no checkpoint at all, rather than aborting the sweep.
    """
    nothing = _LoadedCheckpoint({}, None, None, None, {}, False, {}, {})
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
    return _LoadedCheckpoint(
        completed,
        data.get("engine_version"),
        data.get("engine_identity"),
        data.get("request_sha256"),
        recorded_libraries(data),
        data.get(INIT_KEYED) is True,
        recorded_ngspice_init(data),
        attempts_in(data),
    )


class CheckpointWriteError(OSError):
    """An atomic checkpoint write failed. filename names its final destination."""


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
        self.unverified_init_corners = 0
        #: ``{corner_id: models_lib_sha256}`` each batch worker reported for
        #: the corners it produced (issue #10653).
        self.worker_models_lib: dict[str, str] = {}
        #: ``{corner_id: ngspice_init}``, the same for the worker's observed
        #: init file (issue #11663).
        self.worker_ngspice_init: dict[str, dict[str, Any]] = {}
        #: ``{corner_id: attempts}``: how many times ``--resume --retry-errored``
        #: re-opened each unit that ran and errored (issue #11689). Written with
        #: every flush so the bound outlives an interrupted retry.
        self.retried_units: dict[str, int] = {}
        #: The fingerprint object that keyed this run, when its opener holds
        #: one besides the digest (a ``RunFingerprint``, issue #11581): the
        #: resume readers word their refusals with its worker-resolved entries.
        self.keyed_by: Any = None

    def record(
        self, corner_id: str, report: dict[str, Any], engine_version: str | None
    ) -> None:
        self.record_many(((corner_id, report),), engine_version)

    def flush(self) -> None:
        """Write the file as it stands, corners and retry ledger alike, without
        recording a corner (issue #11689: the ledger is durable before a retry
        is submitted)."""
        with self._lock:
            self._flush_locked()

    @property
    def directory(self) -> str:
        """The artifacts directory this checkpoint is kept in."""
        return os.path.dirname(self._path)

    def record_many(
        self,
        items: Iterable[tuple[str, dict[str, Any]]],
        engine_version: str | None,
        worker_models_lib: dict[str, str] | None = None,
        worker_ngspice_init: dict[str, dict[str, Any] | None] | None = None,
        *,
        persist: bool = True,
    ) -> None:
        """Record ``(corner_id, report)`` pairs as :meth:`record` would, under
        one lock acquisition and one flush (issue #9507). The file ends up
        exactly where the same pairs recorded one at a time would leave it.
        An empty ``items`` records nothing: no flush, no file, and
        ``engine_version`` untouched -- a set with nothing to record must not
        create a checkpoint that did not exist.

        ``worker_models_lib`` (issue #10653) is the ``{corner_id: sha256}``
        the batch jobs reported; only entries whose corner is recorded reach
        the file. ``worker_ngspice_init`` (issue #11663) replaces the earlier
        observation for each corner recorded again. A missing entry or ``None``
        clears it. Without ``persist`` the file is not rewritten."""
        with self._lock:
            items = list(items)
            if not items:
                return
            inits = worker_ngspice_init or {}
            for corner_id, report in items:
                self.completed[corner_id] = report
                if block := inits.get(corner_id):
                    self.worker_ngspice_init[corner_id] = block
                else:
                    self.worker_ngspice_init.pop(corner_id, None)
            self.worker_models_lib.update(worker_models_lib or {})
            if engine_version is not None:
                self.engine_version = engine_version
            if persist:
                self._flush_locked()

    def discard(self, corner_ids: Iterable[str]) -> None:
        """Forget recorded corners and rewrite the file, when any was held."""
        with self._lock:
            held = [unit for unit in corner_ids if unit in self.completed]
            for corner_id in held:
                del self.completed[corner_id]
                self.worker_models_lib.pop(corner_id, None)
                self.worker_ngspice_init.pop(corner_id, None)
            if held:
                self._flush_locked()

    def clear(self) -> None:
        """Remove the checkpoint file once a sweep finishes with nothing
        skipped -- a fully-completed sweep has nothing left to resume, and a
        stale file left behind is a pointless leftover (its fingerprint
        guard already makes it harmless to a future *different* request,
        but there is no reason to keep it around either)."""
        with self._lock:
            self.completed = {}
            self.worker_models_lib = {}
            self.worker_ngspice_init = {}
            self.retried_units = {}
            try:
                os.remove(self._path)
            except OSError:
                pass

    def _flush_locked(self) -> None:
        tmp_path = f"{self._path}.tmp"
        payload = {
            "fingerprint": self._fingerprint,
            FINGERPRINT_SCHEME_KEY: FINGERPRINT_SCHEME,
            "engine_version": self.engine_version,
            "completed": self.completed,
            INIT_KEYED: True,
        }
        if self.engine_identity is not None:
            payload["engine_identity"] = self.engine_identity
        if self.request_sha256 is not None:
            payload["request_sha256"] = self.request_sha256
        payload.update(recorded_payload(self.worker_models_lib, self.completed))
        payload.update(recorded_init_payload(self.worker_ngspice_init, self.completed))
        payload.update(recorded_attempts(self))
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp_path, self._path)
        except OSError as exc:
            raise CheckpointWriteError(
                exc.errno, exc.strerror or str(exc), self._path
            ) from exc
