"""``klt place-and-route --backend batch`` without holding the session open
(issue #9761): ``--submit-only``, ``--job-status`` and ``--attach``.

A single-unit batch run (:mod:`klayout_tools.place_and_route_batch_single`)
submits the whole flow as one fleet job, but the submitting ``klt`` then polls
until the job ends -- hours for a large route -- so a session that ends first
never collects the runner's ``.klt/place-and-route/``. Three entry points split
that run the way ``klt sim`` and ``klt pex`` split theirs:

* :func:`submit_only` -- the same preflight, upload and launch as the blocking
  run, then write ``.klt/place-and-route/par-submit.json`` and return.
* :func:`job_status` -- one ``status.json`` read by job id
  (:func:`klayout_tools.sim_batch_async.read_job_status`).
* :func:`attach` -- poll the job in the manifest and collect its report and
  artifacts as a blocking run would.

The manifest records the job identity, the flow-defining request digest and
the submitter's Liberty deck hash. Attach uses the saved hash and rejects a
different request or fleet configuration.

Refused with ``par_async_unsupported``, before anything is uploaded: a
multi-corner ``pdk.rebuild_corners``, ``--resume``, ``request.outputs.dir``,
and any run that resolves to the local backend. OpenROAD is never started on
this host.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from . import output_lock, remote_transport, sim_batch, sim_batch_async
from .place_and_route import (
    PlaceAndRouteError,
    _own_stage_root,
    _validate_rebuild_corners,
    load_request,
)
from .place_and_route_batch_job import resolve_fleet_config, with_capacity_wait_override
from .sim_errors import SimError

#: File name of the submit manifest, written under ``.klt/place-and-route/``.
MANIFEST_NAME = "par-submit.json"

#: Schema of the manifest and of the ``submitted`` payload. New documents, so
#: they start at 1 (as :data:`klayout_tools.sim_batch_async.ASYNC_SCHEMA_VERSION`).
ASYNC_SCHEMA_VERSION = 1

#: ``error.code`` values this module sets itself.
ASYNC_UNSUPPORTED_CODE = "par_async_unsupported"
MANIFEST_INVALID_CODE = "par_manifest_invalid"
MANIFEST_MISMATCH_CODE = "par_manifest_mismatch"
MANIFEST_WRITE_FAILED_CODE = "par_manifest_write_failed"

#: Request keys that tune *how* a job is submitted or run, not what flow it
#: runs: left out of the request digest so ``--threads`` or
#: ``--wait-for-capacity`` given on one invocation and not the other never
#: makes a finished job uncollectable. The runner reports its effective
#: thread count in the collected report.
_SUBMIT_SIDE_KEYS = frozenset({"batch", "threads"})

#: ``sim_batch_async.new_job_id``'s alphabet: the only ids that can name a job.
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

_MANIFEST_STRING_FIELDS = (
    "job_id",
    "bucket",
    "region",
    "jobs_prefix",
    "request_sha256",
)


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


def _refuse(flag: str, why: str) -> PlaceAndRouteError:
    return PlaceAndRouteError(f"{flag} {why}", code=ASYNC_UNSUPPORTED_CODE)


def _refuse_unsupported(
    request: dict[str, Any],
    rebuild_corners: list[str] | None,
    *,
    submit_only: bool,
    attach: str | None,
    resume: bool,
    capacity_wait_s: float | None,
    backend: str,
) -> None:
    """Refuse every combination the async forms cannot represent, by name,
    before anything is uploaded."""
    if submit_only and attach is not None:
        raise _refuse(
            "--submit-only",
            "and --attach are mutually exclusive: attach collects an "
            "already-submitted job, submit-only launches a new one",
        )
    flag = "--submit-only" if submit_only else "--attach"
    if resume:
        raise _refuse(flag, "cannot be combined with --resume")
    if "dir" in request.get("outputs", {}):
        raise _refuse(
            flag,
            "cannot be combined with request.outputs.dir (the fleet copies "
            "artifacts back into .klt/place-and-route/)",
        )
    if rebuild_corners is not None and len(rebuild_corners) > 1:
        raise _refuse(
            flag,
            "supports a single unit only: pdk.rebuild_corners names "
            f"{len(rebuild_corners)} corners (one job each); run it without "
            "the flag, or one corner per request",
        )
    if backend != "batch":
        raise _refuse(
            flag,
            f"requires the batch backend (resolved '{backend}'); pass "
            "--backend batch -- a host-default $KLT_SIM_BACKEND=batch keeps a "
            "single unit local",
        )
    if attach is not None and capacity_wait_s is not None:
        raise _refuse(
            flag, "cannot be combined with --wait-for-capacity: it launches nothing"
        )


# --------------------------------------------------------------------------- #
# Manifest
# --------------------------------------------------------------------------- #


def request_digest(unit: dict[str, Any]) -> str:
    """sha256 of the flow-defining part of the staged unit request: what a
    later session must present again for ``--attach`` to accept the manifest."""
    identity = {k: v for k, v in unit.items() if k not in _SUBMIT_SIDE_KEYS}
    encoded = json.dumps(identity, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_manifest(path: str, manifest: dict[str, Any]) -> None:
    """Atomically (temp + rename) write ``manifest``. Unlike ``klt sim``'s
    receipt, a failure is an error: the manifest is the only thing ``--attach``
    takes, so a submit that cannot write one has not handed the run off."""
    tmp_path = f"{path}.tmp.{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, path)
    except OSError as exc:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise PlaceAndRouteError(
            f"batch job {manifest['job_id']} was launched, but its manifest "
            f"{path} could not be written: {exc}. Read the job with "
            f"--job-status {manifest['job_id']}; `klt sim --cancel "
            f"{manifest['job_id']}` stops it",
            code=MANIFEST_WRITE_FAILED_CODE,
        ) from exc


def read_manifest(path: str) -> dict[str, Any]:
    """The manifest at ``path``, or a :data:`MANIFEST_INVALID_CODE` error
    naming what is wrong with it."""

    def invalid(why: str) -> PlaceAndRouteError:
        return PlaceAndRouteError(
            f"--attach: manifest '{path}' {why}", code=MANIFEST_INVALID_CODE
        )

    try:
        with open(path, encoding="utf-8") as handle:
            manifest = json.load(handle)
    except OSError as exc:
        raise invalid(f"cannot be read: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise invalid(f"is not JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise invalid("is not a JSON object")
    if manifest.get("schema_version") != ASYNC_SCHEMA_VERSION:
        raise invalid(
            f"has schema_version {manifest.get('schema_version')!r} "
            f"(this klt reads {ASYNC_SCHEMA_VERSION})"
        )
    for field in _MANIFEST_STRING_FIELDS:
        if not isinstance(manifest.get(field), str) or not manifest[field]:
            raise invalid(f"has no `{field}`")
    deck_hash = manifest.get("deck_content_hash")
    if deck_hash is not None and (
        not isinstance(deck_hash, str)
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", deck_hash)
    ):
        raise invalid("has an invalid `deck_content_hash`")
    if not _JOB_ID_RE.match(manifest["job_id"]):
        raise invalid(f"names an invalid job id {manifest['job_id']!r}")
    return manifest


def _check_manifest_matches(
    manifest: dict[str, Any],
    manifest_path: str,
    unit: dict[str, Any],
    config: sim_batch.BatchConfig,
) -> None:
    """Refuse a manifest whose job this request/fleet config would not have
    submitted, before anything is read from the fleet or written here."""
    digest = request_digest(unit)
    if manifest["request_sha256"] != digest:
        raise PlaceAndRouteError(
            f"--attach: the request does not match manifest '{manifest_path}' "
            f"(job {manifest['job_id']}): its flow-defining fields hash to "
            f"{digest[:12]}, the submitted request's to "
            f"{manifest['request_sha256'][:12]}. Attach with the request the "
            "job was submitted from; `batch` and `threads` may differ",
            code=MANIFEST_MISMATCH_CODE,
        )
    for field in ("bucket", "region", "jobs_prefix"):
        if manifest[field] != getattr(config, field):
            raise PlaceAndRouteError(
                f"--attach: job {manifest['job_id']} was submitted to {field} "
                f"'{manifest[field]}', but the fleet config resolves '{field}' "
                f"to '{getattr(config, field)}' here; set the same request.batch "
                "or KLT_BATCH_* values the submit used",
                code=MANIFEST_MISMATCH_CODE,
            )


# --------------------------------------------------------------------------- #
# The three entry points
# --------------------------------------------------------------------------- #


def submit_only(
    request_path: str,
    request: dict[str, Any],
    corner: str | None,
    *,
    pdk_variant: str | None,
    pdk_root: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Upload and launch the whole flow as one job, write the manifest and
    return the ``status: "submitted"`` payload at once."""
    # Deferred: `place_and_route_batch_single` imports `place_and_route_batch`,
    # which loads the `klayout_tools.sim` orchestrator. Importing it at module
    # scope would undo the `sim_errors` split for the light `--job-status` path
    # (tests/test_import_isolation.py).
    from . import place_and_route_batch_single as _single

    with tempfile.TemporaryDirectory(prefix="klt-par-batch-") as scratch:
        submitted = _single.submit_single(
            request_path,
            request,
            corner,
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
            scratch=scratch,
            runner=runner,
            sleep=sleep,
        )
    config, job_id = submitted.config, submitted.job_id
    launched_at = _utc_now()
    # Attach compares the caller's request without reopening submit-host inputs.
    digest = request_digest(
        _single.single_unit_request(request, corner, submitted.request_dir)
    )
    manifest_path = os.path.join(submitted.unit_dir, MANIFEST_NAME)
    _write_manifest(
        manifest_path,
        {
            "schema_version": ASYNC_SCHEMA_VERSION,
            "job_id": job_id,
            "bucket": config.bucket,
            "region": config.region,
            "jobs_prefix": config.jobs_prefix,
            "launched_at": launched_at,
            "request": os.path.basename(request_path),
            "request_sha256": digest,
            "deck_content_hash": submitted.deck_content_hash,
            "hdl_toplevel": request.get("hdl_toplevel"),
            "target_stage": request.get("target_stage", "route"),
        },
    )
    return {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        "job_id": job_id,
        "bucket": config.bucket,
        "region": config.region,
        "jobs_prefix": config.jobs_prefix,
        "job_uri": sim_batch.job_uri(config, job_id),
        "launched_at": launched_at,
        "request_sha256": digest,
        "manifest_path": manifest_path,
        "target_stage": request.get("target_stage", "route"),
    }


def attach(
    request_path: str,
    request: dict[str, Any],
    corner: str | None,
    manifest_path: str,
    *,
    pdk_variant: str | None,
    pdk_root: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait for the manifest's job, install its artifacts and return its report."""
    # Deferred for the same reason as in `submit_only`: both modules reach
    # `klayout_tools.sim` through `place_and_route_batch`.
    from . import place_and_route_batch as _par_batch
    from . import place_and_route_batch_single as _single

    manifest = read_manifest(manifest_path)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    config = resolve_fleet_config(
        request,
        pdk_variant,
        _par_batch._job_timeout_s(request),
        _par_batch._NO_FALLBACK,
    )
    unit = _single.single_unit_request(request, corner, request_dir)
    _check_manifest_matches(manifest, manifest_path, unit, config)
    if "deck_content_hash" in manifest:
        deck_hash = manifest["deck_content_hash"]
    else:
        # Older manifests have no submit-time deck identity.
        deck_hash = _par_batch._local_deck_hash(
            unit["pdk"]["cell_library"],
            unit["pdk"].get("corner"),
            pdk_variant,
            pdk_root=pdk_root,
        )
    with tempfile.TemporaryDirectory(prefix="klt-par-batch-") as scratch:
        return _single.collect_single(
            config,
            manifest["job_id"],
            request_dir=request_dir,
            deck_content_hash=deck_hash,
            scratch=scratch,
            runner=runner,
            sleep=sleep,
        )


def job_status(
    request: dict[str, Any],
    job_id: str,
    *,
    pdk_variant: str | None,
    runner: remote_transport.CommandRunner | None = None,
) -> dict[str, Any]:
    """One status read for ``job_id`` (the ``klt sim --job-status`` payload).
    The request supplies only the bucket/region/profile resolution; nothing is
    submitted, launched or collected."""
    batch = request.get("batch")
    # `image_profile` is this verb's own vocabulary (`heavy`); the shared
    # status read validates against `klt sim`'s and would refuse it. A status
    # read launches nothing, so the field has no meaning here.
    synthetic: dict[str, Any] = {
        "batch": {
            k: v
            for k, v in (batch if isinstance(batch, dict) else {}).items()
            if k != "image_profile"
        }
    }
    if pdk_variant:
        synthetic["models"] = {"pdk": pdk_variant}
    try:
        return sim_batch_async.read_job_status(synthetic, job_id, runner=runner)
    except SimError as exc:
        raise PlaceAndRouteError(str(exc), code=exc.code) from exc


def run_async(
    request_path: str,
    request: dict[str, Any],
    rebuild_corners: list[str] | None,
    *,
    submit: bool,
    attach_manifest: str | None,
    resume: bool,
    backend: str | None,
    capacity_wait_s: float | None,
    pdk_variant: str | None,
    pdk_root: str | None = None,
) -> dict[str, Any]:
    """The ``--submit-only`` / ``--attach`` branch of ``run_place_and_route``:
    resolve the backend, refuse what the async forms cannot represent, then
    submit or collect the one job."""
    # Deferred for the same reason as in `submit_only`.
    from . import place_and_route_batch as _par_batch

    selected = _par_batch.resolve_backend(
        backend, request, units=len(rebuild_corners) if rebuild_corners else 1
    )
    _refuse_unsupported(
        request,
        rebuild_corners,
        submit_only=submit,
        attach=attach_manifest,
        resume=resume,
        capacity_wait_s=capacity_wait_s,
        backend=selected,
    )
    request = with_capacity_wait_override(request, capacity_wait_s, selected)
    corner = rebuild_corners[0] if rebuild_corners else None
    if attach_manifest is not None:
        return attach(
            request_path,
            request,
            corner,
            attach_manifest,
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
        )
    return submit_only(
        request_path, request, corner, pdk_variant=pdk_variant, pdk_root=pdk_root
    )


@output_lock.owns_run
def run_place_and_route_async(
    request_path: str,
    *,
    submit_only: bool = False,
    attach: str | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    backend: str | None = None,
    threads: int | str | None = None,
    resume: bool = False,
    capacity_wait_s: float | None = None,
    _ownership: contextlib.ExitStack | None = None,
) -> dict[str, Any]:
    """``run_place_and_route`` for ``--submit-only`` / ``--attach``.

    Returns the ``status: "submitted"`` payload for ``submit_only`` and, for
    ``attach`` (a manifest path), the report a blocking run would. Like
    ``run_place_and_route`` it owns ``.klt/place-and-route/`` for the whole
    call (:func:`klayout_tools.output_lock.hold_output_dir`), so it cannot
    interleave with a competing run on the same request directory. Raises
    :class:`PlaceAndRouteError` for every refusal and failure.
    """
    request = load_request(request_path, threads=threads)
    assert _ownership is not None  # supplied by `owns_run`
    # A populated `outputs.dir` is lifted here: `request.outputs.dir` is
    # refused by name below, and that refusal must be the one reported.
    _own_stage_root(_ownership, request_path, request, reuse_outputs_dir=True)
    return run_async(
        request_path,
        request,
        _validate_rebuild_corners(request),
        submit=submit_only,
        attach_manifest=attach,
        resume=resume,
        backend=backend,
        capacity_wait_s=capacity_wait_s,
        pdk_variant=pdk_variant,
        pdk_root=pdk_root,
    )


__all__ = [
    "ASYNC_SCHEMA_VERSION",
    "ASYNC_UNSUPPORTED_CODE",
    "MANIFEST_INVALID_CODE",
    "MANIFEST_MISMATCH_CODE",
    "MANIFEST_NAME",
    "MANIFEST_WRITE_FAILED_CODE",
    "attach",
    "job_status",
    "read_manifest",
    "request_digest",
    "run_async",
    "run_place_and_route_async",
    "submit_only",
]
