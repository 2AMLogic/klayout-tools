"""The completion record of a finished multi-job ``batch`` run.

A finished sharded run drops its shard map. An unsharded run that resumes
across jobs has a submit receipt for only the last job's corners. Before
clearing recovery state, both save the full sweep's corner reports in
``<artifacts_dir>/batch-complete.json`` together with the resume fingerprint,
a digest of the request fields the corners depend on, and a digest of every
unit's identity -- corner id, sample index and drawn seeds, checked on their
own so a seed change is refused whichever of the two sees it first (corner ids
carry no seeds; the fingerprint keys the drawn ones only via #8390).
``--resume`` reuses the record locally, before any remote probe and before the
dispatch set is computed, so a finished member is re-reported and nothing is
submitted. A record written for a different request, different units or a
different resolved circuit -- including one whose ``.include`` closure has a
file only the executing host holds -- is refused with
``resume_fingerprint_mismatch``, as is one that cannot show which
``ngspice_init`` lines produced it (:mod:`sim_batch_init_lines`); a run without
``--resume`` discards it before it dispatches anything. A reused record stays
as written: the resuming request did not produce its corners.

The record also keeps the run's provenance (issue #9356): the
``environment.remote`` it reported -- the shard jobs each unit came from --
and its run history's observations. A ``--resume`` that reuses the record
re-reports from them, so regenerating ``report.json`` loses no fleet
provenance and re-reads no remote object. ``remote`` holds only the jobs of
the run that finished, so each worker's reported model library is kept per
corner as well (issue #10653): a corner that came from the checkpoint has it
nowhere else once that file is cleared. A record written before these were
kept is reused without them. Since issue #11576 each corner report names the
job whose collection returned it (``job_id``), so a corner stays attributable
to its job after the map is gone; a record written before that is reused with
the field absent, never inferred.

These artifacts also decide a resumed run's backend
(:func:`continues_batch_run`, issue #8915; :func:`fresh_batch_run`, #8949).
With ``$KLT_SIM_BACKEND=batch``, a shard map, submit receipt or completion
record keeps recovery on ``batch``; a checkpoint alone selects local. With none
a first ``--resume`` sends a multi-unit grid to the fleet. ``=remote``: local.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Any

from . import (
    sim_batch,
    sim_batch_init_lines,
    sim_batch_legacy_skips,
    sim_batch_observer,
    sim_batch_resume,
    sim_batch_reuse,
    sim_batch_shards,
    sim_batch_worker_library,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_complete_identity import (  # noqa: F401 -- ``sim`` calls it here
    netlist_identity,
    units_sha256,
)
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
        dict[str, dict[str, Any]],
    ]
    | None
):
    """``({corner_id: report}, engine_version, remote, history, {corner_id:
    models_lib_sha256}, {corner_id: ngspice_init})`` from the record at
    ``path``, or ``None`` when there is none. ``remote`` and ``history`` are
    the provenance the completing run reported -- its ``environment.remote`` and
    what :func:`sim_batch_history.begin` carries (issue #9356) -- or ``None``
    when the record kept none it can use, and each per-corner map is empty when
    it kept none (issues #10653, #11663): a record written before they were
    stored is reused as before, without them. An unreadable record, or one
    written for a different request (fingerprint) or different units (ids or
    seeds) or a different resolved netlist (an edit in a transitive
    ``.include`` changes none of the request, the top netlist or the
    fingerprint), or one with no identity to compare (a record predating it, or
    a closure that cannot be resolved or fully hashed now), raises -- never a
    silent re-run that re-bills a finished member and never a re-report of
    another request's results."""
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
    sim_batch_init_lines.refuse_record(path, document, request)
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
        sim_batch_reuse.recorded_ngspice_init(document),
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
    (#10653). Return False when the checkpoint and last receipt are needed for a retry.
    """
    if backend != "batch" or attach_job_id is not None:
        return True
    path = record_path(artifacts_dir)
    if outstanding:
        sim_batch_legacy_skips.retire_orphaned_job(artifacts_dir, corners, remote)
        sim_batch_legacy_skips.note_skipped_retry(path, corners, remote, checkpoint)
        return True
    map_path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    request_sha256 = (
        sim_batch_shards.resume_request_sha256(request)
        if checkpoint is None
        else checkpoint.request_sha256
    )
    # A record still here is the one this run replayed (a fresh run discards
    # it first), so only the map is left to remove. The exception is an older
    # client's record of skips this run has now retried: rewrite it (#10610).
    has_map = os.path.isfile(map_path)
    superseded = sim_batch_legacy_skips.holds_skips(path)
    if superseded or (
        not os.path.isfile(path)
        and (has_map or (resume_subset and request_sha256 is not None))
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
            **sim_batch_init_lines.MARKER,
        }
        if request_sha256 is not None:
            document["request_sha256"] = request_sha256
        ran = {corner["corner_id"] for corner in corners}
        if checkpoint is None:
            # Nothing was reused: this run's jobs produced every corner.
            inits = sim_batch_reuse.worker_ngspice_init_by_corner(remote)
        else:
            inits = checkpoint.worker_ngspice_init
            document.update(
                sim_batch_reuse.recorded_payload(checkpoint.worker_models_lib, ran)
            )
        document.update(sim_batch_reuse.recorded_init_payload(inits, ran))
        if not _write(path, document):
            return False
    sim_batch._remove_shard_manifest(artifacts_dir)
    return True


def discard_record(artifacts_dir: str | None) -> None:
    """Drop the record a dispatch is about to supersede, if there is one."""
    if artifacts_dir is None:
        return
    path = record_path(artifacts_dir)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise SimError(f"cannot remove batch completion record {path}: {exc}") from exc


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
    """Return the engine version, remote environment and history on resume.

    A completion record supplies all three offline. Otherwise a retained
    shard map can supply the first two. A record or shard map of a deck whose
    ``batch_netlist`` loads a library only the worker reads is refused first
    (#10632). A fresh batch run discards the old record before dispatch
    (submit-only once admitted), not attach or dry-run."""
    if resume and backend == "batch":
        batch = harvest_kwargs["request"].get("batch") or {}
        sim_batch._validate_batch_request_knobs(batch)
        if not dry_run:
            # A cache hit never polls, but explicit poll settings must be valid.
            sim_batch.resolve_poll_interval_s(batch)
            sim_batch.resolve_poll_timeout_s(batch, default=0.0)
    if backend == "batch" and attach_job_id is None and not dry_run:
        path = record_path(artifacts_dir)
        read_records = resume and checkpoint is not None and not submit_only
        if read_records:
            sim_batch_worker_library.refuse_retained_results(
                batch_netlist,
                path,
                artifacts_dir,
                checkpoint.fingerprint,
                harvest_kwargs["request"],
                run=getattr(checkpoint, "keyed_by", None),
            )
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
            from .sim_batch_legacy_fingerprint import merged_block

            rows: dict[str, Any] = {"fleet": fleet} if fleet else {}
            harvested = {**rows, **merged_block(remote)} or None  # #11555
            checkpoint.completed.clear()
            checkpoint.engine_version = version
            # An attempt with a checkpoint recorded what produced each retained
            # result. Without one its own jobs did, and any file is older.
            kept = dict(checkpoint.worker_ngspice_init) if "resume" in env else None
            sim_batch_resume._record_batch_checkpoint(
                checkpoint, backend, units, version, harvested, inits=kept
            )
            return version, harvested, None
        if read_records:
            sim_batch_legacy_skips.discard_checkpoint_skips(pre_completed, checkpoint)
            loaded = load(
                path,
                checkpoint.fingerprint,
                corner_points,
                netlist_sha,
                harvest_kwargs["request"],
            )
            if restored := sim_batch_legacy_skips.restore_record(
                path, loaded, pre_completed, checkpoint, corner_points, harvest_kwargs
            ):
                return restored
            if not os.path.isfile(
                os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
            ):
                sim_batch_shards.prepare_unsharded_checkpoint(
                    pre_completed, checkpoint, corner_points
                )
        elif not resume and not submit_only:
            discard_record(artifacts_dir)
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
        **harvest_kwargs,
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
