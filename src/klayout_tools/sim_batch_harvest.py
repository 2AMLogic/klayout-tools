"""The ``--resume`` harvest of a retained batch shard map (issue #5775),
collected concurrently (issue #11772).

Even a run without ``--resume`` keeps ``<artifacts_dir>/batch-shards.json``
(#3896). Before the resumed dispatch is planned, the harvest collects every
terminal job through the attach machinery and records its corners in the
checkpoint, so the dispatch covers only the outstanding units. At most
:data:`HARVEST_MAX_CONCURRENT` shards are collected at a time (one at a time
held up large campaigns). A collection launches nothing, so
``batch.max_concurrent_jobs`` -- paid jobs in flight -- does not bound it.

Whatever order the shards complete in, the result is the serial harvest's:
corners, ``fleet[]``, the engine version and the harvested indexes follow
map order, and each shard works on its own entry, its own probe record and
its own held units, merged in map order afterwards. The dispatch is planned
from that merge -- ``probed``, ``replacement_jobs``, the held units and the
checkpointed corners (#10613, #10670) -- so it launches exactly what the
serial harvest would.

Two things are written as each shard is collected, not once at the end: its
corners into the checkpoint (``on_collected``), then ``collected`` on its map
entry. The next resume skips a shard by its checkpointed units, so a session
stopped part-way through a harvest downloads only the uncollected shards: a
stop waits for the collectors in flight, keeps the shards that complete and
cancels the rest. The map's writes -- an observed launch published before its
shard is collected, and the ``collected`` stamp -- go through one lock, since
every publish re-serialises the whole document.
"""

from __future__ import annotations

import contextvars
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, NamedTuple

from . import sim_batch, sim_batch_owner, sim_batch_resume_status, sim_batch_shard_map
from . import sim_batch_init_lines as init_lines
from . import sim_batch_legacy_fingerprint as legacy
from ._broken_pipe import print_diagnostic
from .sim_batch_corner_recovery import SUBMISSION_FIELD
from .sim_batch_errored_retry import SUPERSEDED_FIELD, require_resolved
from .sim_batch_failure import UNUSABLE_OUTPUT_CODES
from .sim_batch_launch_fields import set_shared_selection
from .sim_batch_launch_seen import (
    _AT_WORK_STATES,
    JobStillAtWork,
    _probe_state,
    publish_shard_map,
)
from .sim_batch_resume_map import (
    _entry_index,
    _mark_map_collected,
    held_corners,
    observe_resume_state,
)
from .sim_batch_resume_status import (
    _reattach_notice,
    _skip_notice,
    expired_interruption,
    terminal_resume_status,
)
from .sim_batch_shards import load_resume_shard_map
from .sim_batch_submit_plan import verify_corner_location
from .sim_batch_worker_skips import reusable_reports

#: Shards the harvest collects at once. Eight ``aws`` CLI processes is the
#: ceiling the shard dispatch's spawn slots already keep on a submitting host
#: (``sim_batch._SPAWN_SLOTS``); fewer would keep a long harvest serial.
HARVEST_MAX_CONCURRENT = 8

# A harvest's status probe re-reads an unreadable status this many times,
# pausing between attempts (zero in tests; #7115).
_STATUS_READ_ATTEMPTS = 3
_STATUS_READ_BACKOFF_S = 2.0

#: One shard's collection: its corners, engine version, job block and map
#: index, as :func:`_collect_resume_entry` returns them.
_EntryResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None, int]


def _shard_status(config: sim_batch.BatchConfig, job_id: str) -> dict[str, Any] | None:
    """A shard job's remote ``status.json``, re-read a small fixed number of
    times when a read fails (issue #7115) -- ``None`` only when every
    attempt fails (an unreadable status is "unknown", never an error)."""
    for attempt in range(_STATUS_READ_ATTEMPTS):
        if attempt:
            time.sleep(_STATUS_READ_BACKOFF_S)
        try:
            status = sim_batch._read_status(config, job_id, sim_batch._run_subprocess)
        except Exception:
            status = None
        if status is not None:
            return status
    return None


def _collect_resume_entry(
    entry: dict[str, Any],
    config: sim_batch.BatchConfig,
    by_id: dict[str, Any],
    known: frozenset[str] | set[str],
    *,
    probed: dict[str, str | None],
    publish_map: Callable[[str], None],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    artifacts_dir: str,
    request: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    held: dict[str, dict[str, Any]],
    replacement_jobs: set[str],
) -> _EntryResult | None:
    """Probe outstanding shards and publish observed launches before collection.
    Harvest terminal jobs without waiting or launching. Record missing, reclaimed
    and unusable-output jobs for grouped replacement; hold the units of any other
    shard that could not be probed or collected. A shard that came back with no
    remote block is neither: it is left for the dispatch."""
    # Leave never-launched jobs to dispatch (#8441) and skip jobs whose results
    # an explicit retry superseded (#11689).
    if entry.get("state") in {"pending", "submitted"} or entry.get(SUPERSEDED_FIELD):
        return None
    unit_ids = sim_batch_shard_map.recorded_units(entry)
    if unit_ids is None or any(unit not in by_id for unit in unit_ids):
        _skip_notice(entry, "shard grouping not recoverable")
        return None
    if all(unit in known for unit in unit_ids):
        return None
    job_id = str(entry["job_id"])
    points = [by_id[unit] for unit in unit_ids]
    try:
        status = terminal_resume_status(
            config, entry, probed, publish_map, replacement_jobs, _shard_status
        )
        if status is None:
            return None
        result = sim_batch._run_batch_job(
            config=config,
            job_id=job_id,
            corner_points=points,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            request=request,
            measurements_spec=measurements_spec,
            explicit_points=points,
            request_dir=request_dir,
            attach=True,
            runner=sim_batch_resume_status.reusing_status(status, job_id),
            recorded_submission=entry.get(SUBMISSION_FIELD),
            attach_target=os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME),
        )
    except sim_batch.BatchError as exc:
        _reattach_notice(job_id, exc)
        state = probed.get(job_id)
        if not state:
            # Check what the job is doing now, including after a failed lookup.
            state = _probe_state(config, job_id)
            observe_resume_state(entry, state, probed, publish_map)
        expired = state == "interrupted" and expired_interruption(config, entry)
        # A job the fleet still lists is not gone, whatever its status says.
        at_work = state in _AT_WORK_STATES or isinstance(exc, JobStillAtWork)
        gone = exc.code == sim_batch.BATCH_UNKNOWN_JOB_CODE and (expired or not at_work)
        if gone or exc.code in UNUSABLE_OUTPUT_CODES:
            replacement_jobs.add(job_id)
        else:
            lost = [point for point in points if point.corner_id not in known]
            held.update(held_corners(lost, measurements_spec, exc))
        return None
    try:
        corners, engine_version, environment = sim_batch._require_shard_environment(
            result
        )
    except sim_batch.BatchError as exc:
        _reattach_notice(job_id, exc)
        return None
    return corners, engine_version, environment, _entry_index(entry)


def _report_harvest(
    corners_out: list[dict[str, Any]], harvested_indexes: list[int], path: str
) -> None:
    """One stderr line for a non-empty harvest. ``harvested_indexes`` names the
    entries whose corners ran, so it agrees with the unit count: a terminally
    failed shard's unrun corners are neither counted nor named."""
    if not corners_out:
        return
    # Deferred: sim_batch_resume re-exports this module's harvest.
    from .sim_batch_resume import _corner_ran

    ran = sum(1 for corner in corners_out if _corner_ran(corner))
    if ran:
        print_diagnostic(
            f"klt sim: --resume harvested {ran} already-completed "
            f"unit(s) from {len(harvested_indexes)} shard(s) of {path}"
        )


def _ran(corners: list[dict[str, Any]]) -> bool:
    """Whether any of a shard's corners ran, including a run that errored."""
    # Deferred: sim_batch_resume re-exports this module's harvest.
    from .sim_batch_resume import _corner_ran

    return any(_corner_ran(corner) for corner in corners)


def _fleet_entry(result: _EntryResult) -> dict[str, Any] | None:
    """The ``fleet[]`` slot a shard keeps -- its job block stamped
    ``resumed`` -- or ``None`` when none of its corners ran: such a shard is
    neither harvested nor counted (:func:`_Merged.add`)."""
    corners, _engine_version, environment = result[:3]
    if environment is None or not _ran(corners):
        return None
    return sim_batch._mark_resumed(result[:3], True)[2]


class _EntryHarvest(NamedTuple):
    """One shard's harvest: what :func:`_collect_resume_entry` returned, with
    the probe record, held units and replacement jobs it recorded -- its own
    alone, so collectors never share a dict. :func:`_Merged` folds these in
    map order."""

    result: _EntryResult | None
    probed: dict[str, str | None]
    held: dict[str, dict[str, Any]]
    replacement_jobs: set[str]


class _MapWrites:
    """The harvest threads' writes of the one shared map document, one at a
    time: every publish re-serialises the whole document, so an entry is
    updated under the lock that writes it."""

    def __init__(self, path: str, document: dict[str, Any]) -> None:
        self._path = path
        self._document = document
        self._lock = threading.Lock()

    def publisher(
        self, entry: dict[str, Any], scratch: dict[str, Any]
    ) -> Callable[[str], None]:
        """``publish_map`` for a shard collecting on ``scratch``, its private
        copy of ``entry``: the launch it observed reaches the shared entry and
        the file under one lock, before that shard is collected (#10670)."""

        def publish(job_id: str) -> None:
            with self._lock:
                entry.update(scratch)
                publish_shard_map(self._path, self._document, job_id)

        return publish

    def mark_collected(self, index: int) -> None:
        with self._lock:
            _mark_map_collected(self._path, self._document, [index])


def _persist(
    result: _EntryResult | None,
    on_collected: Callable[[_EntryResult, dict[str, Any] | None], None] | None,
    writes: _MapWrites,
) -> None:
    """A collected shard keeps its progress at once: its corners go into the
    checkpoint, then its entry is stamped ``collected``. The corners go first
    -- the next resume skips a shard by its checkpointed units, so a stop
    between the two writes costs an unstamped entry, never a second
    download."""
    if result is None:
        return
    _corners, _engine_version, environment, index = result
    if environment is None or not environment.get("client_collected_at"):
        return
    if on_collected is not None:
        on_collected(result, _fleet_entry(result))
    writes.mark_collected(index)


class _Merged:
    """The harvest's return value under assembly, in map order."""

    def __init__(self, held: dict[str, dict[str, Any]]) -> None:
        self.held = held
        self.corners: list[dict[str, Any]] = []
        self.fleet: list[dict[str, Any] | None] = []
        self.harvested: list[int] = []
        self.collected: list[int] = []
        self.engine_version: str | None = None

    def add(self, outcome: _EntryHarvest) -> None:
        result = outcome.result
        if result is None:
            if outcome.held:
                self.fleet.append(None)  # a lost shard keeps its fleet[] slot
            return
        corners, engine_version, environment, index = result
        self.corners.extend(corners)
        entry = _fleet_entry(result)
        if entry is not None:
            self.harvested.append(index)
            self.fleet.append(entry)
        if engine_version is not None:
            self.engine_version = engine_version
        # Only a shard whose outputs were actually collected is marked
        # collected -- exactly the fleet's own `_mark_collected` rule -- so a
        # terminally failed job stays outstanding for the dispatch (its
        # corners come back unrun and are filtered by the caller).
        if environment is not None and environment.get("client_collected_at"):
            self.collected.append(index)

    def result(
        self, block: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
        """``block`` is what a legacy adoption adds to the environment."""
        if not self.fleet:
            return self.corners, self.engine_version, block or None
        harvested = {"fleet": self.fleet, **block}
        set_shared_selection(harvested, self.fleet)
        return self.corners, self.engine_version, harvested


def _merge_harvest(
    outcomes: list[_EntryHarvest],
    *,
    document: dict[str, Any],
    path: str,
    recovered: bool,
    held: dict[str, dict[str, Any]] | None,
    adoption: Any,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """Fold the per-shard outcomes, in map order, into the harvest's return
    value and write the map's plan as the serial harvest did."""
    probed: dict[str, str | None] = {}
    replacement_jobs: set[str] = set()
    merged = _Merged({} if held is None else held)
    for outcome in outcomes:
        probed.update(outcome.probed)
        replacement_jobs.update(outcome.replacement_jobs)
        merged.held.update(outcome.held)
        merged.add(outcome)
    if merged.collected or recovered or probed:
        # What the probe read rides the same write for the dispatch (#10613).
        document[sim_batch_shard_map.PROBED_KEY] = probed
        document[sim_batch_shard_map.REPLACEMENT_JOBS_KEY] = sorted(replacement_jobs)
        _mark_map_collected(path, document, merged.collected)
    _report_harvest(merged.corners, merged.harvested, path)
    # An adoption is reported however many shards this harvest collected.
    return merged.result(legacy.harvested_block(adoption))


def _collect_concurrently(
    entries: list[dict[str, Any]],
    collect: Callable[[dict[str, Any]], _EntryHarvest],
    *,
    max_concurrent: int,
) -> list[_EntryHarvest]:
    """``collect(entry)`` for every entry, at most ``max_concurrent`` at a
    time and in the caller's context (a ``--batch-set`` member's job observer
    is the main thread's); the outcomes come back in ``entries`` order.

    Whatever a collector raises ends the harvest, as the serial loop's first
    failing shard did: the queued shards are cancelled and the exception
    propagates once the collectors in flight return. A shard collected before
    then is already durable (:func:`_persist`)."""
    workers = max(1, min(len(entries), max_concurrent))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # A context cannot be entered twice at once, so every shard gets its
        # own copy of the collector's.
        futures = [
            pool.submit(contextvars.copy_context().run, collect, entry)
            for entry in entries
        ]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        return [future.result() for future in futures]


def harvest_resume_shards(
    *,
    artifacts_dir: str,
    config: sim_batch.BatchConfig | None = None,
    corner_points: list[sim_batch.CornerPoint],
    request: dict[str, Any],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    fingerprint: str,
    known: frozenset[str] | set[str],
    held: dict[str, dict[str, Any]] | None = None,
    run: Any = None,
    on_collected: Callable[[_EntryResult, dict[str, Any] | None], None] | None = None,
    max_concurrent: int | None = None,
    discard: Callable[[list[str]], None] | None = None,
    contested: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """Collect terminal shards before dispatch (#5775).

    Refuse a live submitter (#12049). Probe launched jobs, retrying unreadable
    status (#7115). Leave pending and submitted jobs for dispatch. Persist probe
    results to keep groups intact (#10613) and record launches (#10670) before
    collecting terminal jobs without waiting or launching. Failed lookups or
    collections add loss reports to ``held`` for this invocation only. Refuse a
    retry if an uncollected job may still own a contested unit.

    Return corners, engine version and fleet provenance in map order (only shards
    with executed corners contribute; held shards keep a ``None`` slot).
    Nothing found returns ``([], None, None)``, but legacy adoption is
    reported even with no collected shards. A mismatched request raises
    ``batch_shard_manifest``, which ``run`` (a ``RunFingerprint``) only words.
    Collect up to ``max_concurrent`` shards at once (default
    :data:`HARVEST_MAX_CONCURRENT`). ``on_collected(result, fleet_entry)`` sees
    each as it finishes (``fleet[]`` entry or ``None``), and ``discard`` forgets
    results an init-line adoption sets aside (#11960)."""
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    loaded = load_resume_shard_map(path, fingerprint, request, run=run)
    if loaded is None:
        return [], None, None
    document, entries, hosts = loaded
    adoption = legacy.recorded_adoption(document, path, fingerprint)
    known = init_lines.settled_units(adoption, known, discard)
    config = config or sim_batch.resolve_batch_config(
        request,
        corner_count=len(corner_points),
        timeout_s=timeout_s,
        check_budget_ceiling=False,
    )
    verify_corner_location(path, document, request, config, "--resume")
    if token := sim_batch_owner.admit(path, document, config, "--resume"):
        document[sim_batch_owner.RECORD_KEY] = token
    by_id = {point.corner_id: point for point in corner_points}
    recovered = sim_batch_shard_map.recover_legacy_units(entries, corner_points, hosts)
    writes = _MapWrites(path, document)

    def collect(entry: dict[str, Any]) -> _EntryHarvest:
        probed: dict[str, str | None] = {}
        held_here: dict[str, dict[str, Any]] = {}
        replacements: set[str] = set()
        scratch = dict(entry)
        result = _collect_resume_entry(
            scratch,
            config,
            by_id,
            known,
            probed=probed,
            publish_map=writes.publisher(entry, scratch),
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            request=request,
            measurements_spec=measurements_spec,
            request_dir=request_dir,
            held=held_here,
            replacement_jobs=replacements,
        )
        if result is None:
            require_resolved(scratch, contested, replacements)
        else:
            # Both before `_persist`: under a legacy adoption only corners with
            # worker evidence may reach the checkpoint (#11555), and a skip whose
            # limit was raised is dropped for the dispatch (#10610). Verify
            # first: it would report a dropped skip as unverified.
            corners = legacy.verified_entry(
                adoption, result[:3], scratch, by_id, measurements_spec, replacements
            )
            corners = reusable_reports(
                corners, scratch["job_id"], config, request, timeout_s, replacements
            )
            result = (corners, result[1], result[2], result[3])
        _persist(result, on_collected, writes)
        return _EntryHarvest(result, probed, held_here, replacements)

    outcomes = _collect_concurrently(
        sorted(entries, key=_entry_index),
        collect,
        max_concurrent=max_concurrent or HARVEST_MAX_CONCURRENT,
    )
    return _merge_harvest(
        outcomes,
        document=document,
        path=path,
        recovered=recovered,
        held=held,
        adoption=adoption,
    )
