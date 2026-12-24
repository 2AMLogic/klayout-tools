"""The completion record of a finished multi-job ``batch`` run.

A finished sharded run drops its shard map. An unsharded run that resumes
across jobs has a submit receipt for only the last job's corners. Before
clearing recovery state, both save the full sweep's corner reports in
``<artifacts_dir>/batch-complete.json`` together with the resume fingerprint,
a digest of the request fields the corners depend on, and a digest of every
unit's identity -- corner id, sample index
and drawn seeds, checked on their own so a seed change is refused whichever
of the two sees it first (corner ids carry no seeds; the fingerprint keys the
drawn ones only via #8390). ``--resume`` reuses the record locally, before any
remote probe and before the dispatch set is computed, so a finished member is
re-reported and nothing is submitted. A record written for a different
request, different units or a different resolved circuit -- including one
whose ``.include`` closure has a file only the executing host holds -- is
refused with ``resume_fingerprint_mismatch``; a run without ``--resume``
discards it before it dispatches anything. A reused record stays as written:
the resuming request did not produce its corners and must not relabel them.

The record also keeps the run's provenance (issue #9356): the
``environment.remote`` it reported -- the shard jobs each unit came from --
and its run history's observations. A ``--resume`` that reuses the record
re-reports from them, so regenerating ``report.json`` loses no fleet
provenance relative to the report it replaces and re-reads no remote object.
``remote`` holds only the jobs of the run that finished, so the model library
each worker reported is kept per corner as well (issue #10653): a corner that
came from the checkpoint has it nowhere else once that file is cleared.
A record written before they were kept is reused as before, without them.

These artifacts also decide a resumed run's backend
(:func:`continues_batch_run`, issue #8915). With ``$KLT_SIM_BACKEND=batch``,
a shard map, submit receipt or completion record keeps recovery on ``batch``.
A checkpoint alone selects local recovery. With no recovery artifacts,
a first ``--resume`` uses the ordinary batch dispatch rule: an eligible
multi-unit grid goes to the fleet and a single corner runs locally
(:func:`fresh_batch_run`, issue #8949). With ``$KLT_SIM_BACKEND=remote``,
``--resume`` selects ``local`` regardless of the output directory.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any

from . import (
    sim_batch,
    sim_batch_observer,
    sim_batch_reattach,
    sim_batch_resume,
    sim_batch_reuse,
    sim_batch_shards,
    sim_batch_worker_library,
    sim_closure_paths,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_knobs import _resolve_capacity
from .sim_checkpoint import _checkpoint_path
from .sim_errors import SimError

COMPLETE_FILENAME = "batch-complete.json"
_SCHEMA_VERSION = 1

#: What a ``batch`` run leaves in its output directory for ``--resume``: the
#: map of a run with shards outstanding, a single job's submit receipt, and
#: the record of a run that finished.
_RETAINED_BATCH_FILES = (
    sim_batch.BATCH_SHARDS_FILENAME,
    sim_batch.BATCH_RECEIPT_FILENAME,
    COMPLETE_FILENAME,
)


def record_path(artifacts_dir: str) -> str:
    return os.path.join(artifacts_dir, COMPLETE_FILENAME)


def units_sha256(corner_points: Sequence[Any]) -> str:
    """Digest of each unit's identity, in request order: its corner id plus
    the Monte Carlo sample index and seeds it draws. The record's own seed
    check: corner ids carry no seeds and the fingerprint carries the drawn
    ones only via #8390, so this is what tells a seed-42 record from a
    seed-43 request wherever the fingerprint alone does not."""
    units = [
        [point.corner_id, point.sample_index, point.mc_seed] for point in corner_points
    ]
    blob = json.dumps(units, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def netlist_identity(digests: Any) -> str | None:
    """Digest of the resolved circuit: the top netlist's bytes plus the
    ``.include`` closure (every transitive file's path and bytes). ``None``
    when either is unavailable, or when a closure entry is unhashed (a
    directive left to the executing host: ``sha256`` ``None``) -- only that
    host holds the file's bytes, so its descriptor reads the same whatever
    the file holds now and an identity over it would match an edited file.
    The identity then cannot prove a record still describes this circuit, so
    :func:`load` refuses rather than guess."""
    closure = getattr(digests, "closure", {}).get("netlist_closure")
    top = getattr(digests, "sha256", None)
    if top is None or closure is None:
        return None
    if any(
        not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str)
        for entry in closure
    ):
        return None
    # Naming an ignored include (#10246) must not change which run this is.
    entries = sim_closure_paths.default_shape(closure)
    blob = json.dumps([top, entries], sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _refuse(path: str, reason: str) -> SimError:
    return SimError(
        f"--resume: completion record {path} {reason}; delete it or drop "
        "--resume to run the request again",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def load(
    path: str,
    fingerprint: str,
    corner_points: Sequence[Any],
    netlist_sha: str | None,
    request: dict[str, Any],
) -> (
    tuple[
        dict[str, dict[str, Any]],
        str | None,
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, str],
    ]
    | None
):
    """``({corner_id: report}, engine_version, remote, history, {corner_id:
    models_lib_sha256})`` from the record at ``path``, or ``None`` when there
    is none. ``remote`` and ``history`` are the provenance the completing run
    reported -- its ``environment.remote`` and what
    :func:`sim_batch_history.begin` carries (issue #9356) -- or ``None`` when
    the record kept none it can use, and the last is empty when it kept no
    worker library (issue #10653): one written before they were stored is
    reused as before, without them. An
    unreadable record, or one written for a different request (fingerprint)
    or different units (ids or seeds) or a different resolved netlist (an
    edit in a transitive ``.include`` changes none of the request, the top
    netlist or the fingerprint), or one with no identity to compare (a record
    predating it, or a closure that cannot be resolved or fully hashed now),
    raises -- never a silent re-run that re-bills a finished member and never
    a re-report of another request's results."""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if document["schema_version"] != _SCHEMA_VERSION:
            raise ValueError("unsupported schema_version")
        stored_fingerprint = str(document["fingerprint"])
        stored_units = str(document["units_sha256"])
        corners = {str(c["corner_id"]): dict(c) for c in document["corners"]}
        engine_version = document.get("engine_version")
        stored_netlist = document.get("netlist_sha256")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise _refuse(path, f"is unreadable ({exc})") from exc
    if netlist_sha is None or not isinstance(stored_netlist, str):
        raise _refuse(
            path,
            "cannot be matched to this circuit: "
            + (
                "the netlist or its .include closure cannot be resolved or "
                "fully hashed now"
                if netlist_sha is None
                else "the record predates or lacks the netlist identity"
            ),
        )
    if stored_fingerprint != fingerprint:
        raise _refuse(
            path,
            "was written for a different request "
            f"({sim_batch._manifest_difference(stored_fingerprint, fingerprint)})",
        )
    if "request_sha256" in document and document["request_sha256"] != (
        sim_batch_shards.resume_request_sha256(request)
    ):
        raise _refuse(path, "was written for a different request (request_sha256)")
    if stored_netlist != netlist_sha:
        raise _refuse(
            path,
            "was written for a different netlist or .include closure "
            f"(netlist_sha256: record {stored_netlist[:12]}, request "
            f"{netlist_sha[:12]})",
        )
    wanted = units_sha256(corner_points)
    if stored_units != wanted or set(corners) != {
        point.corner_id for point in corner_points
    }:
        raise _refuse(
            path,
            f"was written for different units (units_sha256: record "
            f"{stored_units[:12]}, request {wanted[:12]} -- corner ids, Monte "
            "Carlo sample indexes or seeds differ)",
        )
    remote = document.get("remote")
    history = document.get("history")
    return (
        corners,
        engine_version if isinstance(engine_version, str) else None,
        remote if isinstance(remote, dict) and remote else None,
        history if isinstance(history, dict) else None,
        sim_batch_reuse.recorded_libraries(document),
    )


def _write(path: str, document: dict[str, Any]) -> bool:
    """Atomic, durable write (temp + fsync + rename); ``False`` on failure."""
    tmp_path = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except OSError as exc:
        print_diagnostic(
            f"klt sim: warning: could not write completion record {path} "
            f"({exc}); retaining recovery state for --resume"
        )
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return False
    return True


def finish(
    artifacts_dir: str,
    fingerprint: Callable[[], str],
    corner_points: Sequence[Any],
    corners: list[dict[str, Any]],
    engine_version: str | None,
    netlist_sha: str | None,
    *,
    backend: str,
    request: dict[str, Any],
    checkpoint: Any,
    resume_subset: bool,
    attach_job_id: str | None,
    outstanding: int,
    remote: dict[str, Any] | None = None,
    history: dict[str, Any] | None = None,
) -> bool:
    """Save the complete reports and their provenance before removing any map.

    A resume that reused earlier corners needs the whole sweep on disk even
    without a map, since its last job receipt can cover only a subset. The
    record names the request only when every reused corner is known to come
    from it. An unsharded sweep whose checkpoint does not say leaves no record:
    a later resume runs it again rather than vouch for those corners.
    ``checkpoint``, not yet cleared, supplies each corner's worker library
    (#10653). An ``--attach`` keeps the map: a job id may be one shard of it
    (#10913). Return False when the checkpoint and last
    receipt are needed for a retry.
    """
    if backend != "batch" or outstanding or attach_job_id is not None:
        return True
    map_path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    path = record_path(artifacts_dir)
    request_sha256 = (
        sim_batch_shards.resume_request_sha256(request)
        if checkpoint is None
        else checkpoint.request_sha256
    )
    # A record still here is the one this run replayed (a fresh run discards
    # it first), so only the map is left to remove.
    has_map = os.path.isfile(map_path)
    if not os.path.isfile(path) and (
        has_map or (resume_subset and request_sha256 is not None)
    ):
        # The last job's receipt checks every option; the completion record
        # ignores execution limits. Keep the checkpoint paired with that receipt
        # so the same limits collect the job and changed ones rerun it.
        if not has_map and any(map(sim_batch_shards.stopped_by_limit, corners)):
            return False
        document = {
            "schema_version": _SCHEMA_VERSION,
            "fingerprint": fingerprint(),
            "units_sha256": units_sha256(corner_points),
            "netlist_sha256": netlist_sha,
            "engine_version": engine_version,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "corners": corners,
            "remote": remote,
            "history": history,
        }
        if request_sha256 is not None:
            document["request_sha256"] = request_sha256
        if checkpoint is not None:
            document.update(
                sim_batch_reuse.recorded_payload(
                    checkpoint.worker_models_lib,
                    {corner["corner_id"] for corner in corners},
                )
            )
        if not _write(path, document):
            return False
    sim_batch._remove_shard_manifest(artifacts_dir)
    return True


def _discard(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def reused_units(pre_completed: dict[str, dict[str, Any]]) -> int:
    """How many units a resume took from earlier results. One held back by
    :func:`sim_batch_reattach._hold_outstanding` never ran."""
    unrun = sim_batch_resume._is_unrun_batch_corner
    return sum(not unrun(corner) for corner in pre_completed.values())


def reuse_or_harvest(
    *,
    resume: bool | None,
    backend: str,
    checkpoint: Any,
    dry_run: bool,
    submit_only: bool,
    attach_job_id: str | None,
    artifacts_dir: str,
    corner_points: list[Any],
    pre_completed: dict[str, dict[str, Any]],
    netlist_sha: str | None,
    batch_netlist: Any = None,
    **harvest_kwargs: Any,
) -> tuple[str | None, dict[str, Any] | None, dict[str, Any] | None]:
    """``_run_sim_corners``'s resume step: ``(engine version, harvested
    environment, record history)``. A matching completion record covers the
    whole request locally (no remote probe, nothing dispatched): its stored
    ``environment.remote`` is the harvested environment, so the re-reported
    run keeps the shard jobs its units came from, and its stored history is
    for :func:`sim_batch_history.begin` (issue #9356). Otherwise
    :func:`sim_batch_resume.maybe_harvest_resume_shards` runs as before and
    the history is ``None``. A record or shard map of a deck whose
    ``batch_netlist`` loads a library only the worker reads is refused first
    (issue #10632). A batch run that is not resuming discards a stale record
    before it dispatches. ``--attach`` and ``--dry-run`` leave the record alone.
    A finished job the harvest could not read holds back every outstanding unit."""
    if resume and backend == "batch":
        # A fully cached resume launches nothing, so nothing later would
        # refuse a bad selection (issue #10198).
        _resolve_capacity(harvest_kwargs["request"].get("batch") or {})
    if backend == "batch" and attach_job_id is None and not dry_run:
        previous = sim_batch_observer.capacity_retry_report()
        if previous is not None and checkpoint is not None:
            # The previous attempt already collected these results under the
            # same output lock. Do not depend on a second read of fleet outputs.
            units = sim_batch_observer.retained_retry_units(previous, "corners")
            pre_completed.clear()
            pre_completed.update((unit["corner_id"], unit) for unit in units)
            env = previous["environment"]
            version = env.get("engine_version")
            remote = env.get("remote") or {}
            fleet = [
                row
                for row in remote.get("fleet", [remote])
                if row
                and row.get("job_id")
                and not sim_batch_observer.is_retired_job(row["job_id"])
            ]
            harvested = {"fleet": fleet} if fleet else None
            checkpoint.completed.clear()
            checkpoint.engine_version = version
            sim_batch_resume._record_batch_checkpoint(
                checkpoint, backend, units, version, harvested
            )
            return version, harvested, None
        path = record_path(artifacts_dir)
        if resume and checkpoint is not None and not submit_only:
            sim_batch_worker_library.refuse_retained_results(
                batch_netlist,
                path,
                artifacts_dir,
                checkpoint.fingerprint,
                harvest_kwargs["request"],
            )
            loaded = load(
                path,
                checkpoint.fingerprint,
                corner_points,
                netlist_sha,
                harvest_kwargs["request"],
            )
            if loaded is not None:
                corners, engine_version, remote, history, libraries = loaded
                pre_completed.update(corners)
                # The record covers every corner, so it also replaces whatever
                # a leftover checkpoint.json said about them (issue #10653).
                checkpoint.worker_models_lib = libraries
                print_diagnostic(
                    f"klt sim: --resume reused all {len(corners)} unit(s) of a "
                    f"completed run from {path}; nothing submitted"
                )
                return engine_version, remote, history
            if not os.path.isfile(
                os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
            ):
                sim_batch_shards.drop_stopped_corners(pre_completed, checkpoint)
        elif not resume:
            _discard(path)
    unreadable: list[str] = []
    version, environment = sim_batch_resume.maybe_harvest_resume_shards(
        resume=resume,
        backend=backend,
        checkpoint=checkpoint,
        dry_run=dry_run,
        submit_only=submit_only,
        attach_job_id=attach_job_id,
        artifacts_dir=artifacts_dir,
        corner_points=corner_points,
        pre_completed=pre_completed,
        unreadable=unreadable,
        **harvest_kwargs,
    )
    if unreadable:
        specs = harvest_kwargs["measurements_spec"]
        sim_batch_reattach._hold_outstanding(
            corner_points, pre_completed, specs, unreadable
        )
    return version, environment, None


def continues_batch_run(artifacts_dir: str | None, resume: bool, backend: str) -> bool:
    """Whether ``--resume`` continues a ``batch`` run whose state
    ``artifacts_dir`` retains (issue #8915): ``resume`` is set, ``backend``
    is ``batch`` and the directory holds one of :data:`_RETAINED_BATCH_FILES`.
    Whether that state belongs to *this* request is left to the batch
    readers -- a mismatch refuses, or launches afresh, exactly as it does for
    an explicit ``--backend batch``."""
    if not resume or backend != "batch" or not artifacts_dir:
        return False
    return any(
        os.path.isfile(os.path.join(artifacts_dir, name))
        for name in _RETAINED_BATCH_FILES
    )


def fresh_batch_run(artifacts_dir: str | None, resume: bool, backend: str) -> bool:
    """Whether ``--resume`` begins a ``batch`` run with nothing to resume
    (issue #8949): ``resume`` is set, ``backend`` is ``batch`` and
    ``artifacts_dir`` holds neither retained batch state nor a
    ``checkpoint.json``. An empty directory counts, and so does one holding
    only unrelated files. There is nothing to recover on this host, so the
    run is a fresh dispatch: whether it leaves is decided by the ordinary
    compatibility and unit-count checks, as for the same request without
    ``--resume``."""
    if not resume or backend != "batch" or not artifacts_dir:
        return False
    if continues_batch_run(artifacts_dir, resume, backend):
        return False
    return not os.path.isfile(_checkpoint_path(artifacts_dir))


def resume_yield(
    backend: str,
    from_host_default: bool,
    resume: bool,
    artifacts_dir: str | None,
    unit_count: int,
) -> str:
    """Resolve the host default before computing a checkpoint fingerprint.

    On resume, a ``remote`` default yields to ``local``. A ``batch`` default
    stays on the fleet for retained batch state or a fresh multi-unit grid.
    A fresh single corner needs the local fingerprint for its next resume.
    """
    return _yield_host_default(
        backend,
        from_host_default,
        not resume
        or (unit_count > 1 and fresh_batch_run(artifacts_dir, resume, backend)),
        artifacts_dir,
        resume,
    )


def single_unit_yield(
    backend: str,
    from_host_default: bool,
    dispatch_points: Sequence[Any],
    artifacts_dir: str | None,
    resume: bool,
) -> str:
    """``sim.yield_host_default_backend`` at the single-unit site of
    ``sim._run_sim_corners`` (issue #8915): one unit left after the harvest
    does not repay a Spot boot for a fresh run, but the last outstanding
    unit of a resumed batch run is dispatched off-host like the rest."""
    return _yield_host_default(
        backend, from_host_default, len(dispatch_points) > 1, artifacts_dir, resume
    )


def _yield_host_default(
    backend: str,
    from_host_default: bool,
    reason_ok: bool,
    artifacts_dir: str | None,
    resume: bool,
) -> str:
    from . import sim  # deferred: ``sim`` imports this module at import time

    return sim.yield_host_default_backend(
        backend,
        from_host_default,
        reason_ok=reason_ok or continues_batch_run(artifacts_dir, resume, backend),
    )
