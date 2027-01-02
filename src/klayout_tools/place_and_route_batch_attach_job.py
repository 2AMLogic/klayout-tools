"""``klt place-and-route --attach JOB_ID --request-sha256 DIGEST``: collect a
``--submit-only`` job from a checkout that does not hold its manifest (issue
#12597).

The manifest ``--submit-only`` writes lives under the submitting checkout's
``.klt/place-and-route/``, which is neither uploaded nor committed, so a
later session on another host or in a fresh worktree has the request and
fleet access but not the file. This form takes the two values the submit
printed -- the job id and ``request_sha256`` -- and reads the rest back from
the job's own record on the fleet:

* ``request_sha256`` is compared with this request's digest first, before
  anything is read from the fleet, exactly as the manifest's is.
* ``job.json`` says whether the id names a place-and-route job at all, and
  which image profile and job timeout it was submitted with: the two values
  the digest leaves out. A request that names another profile is refused.
* ``inputs/submit_identity.json`` holds the digest that very submit printed. It
  must be the one given here, so a job id paired with another submit's digest
  is refused instead of collected as this request's. A job without one (an
  earlier klt's) is matched on its uploaded ``inputs/request.json`` instead,
  and refused where the upload's rewrite of macro paths leaves that undecided.

One fleet config, resolved before the first read, serves the whole collection:
what was checked is what is polled and installed. Nothing is uploaded or
launched, and OpenROAD never runs here. The Liberty deck hashes a manifest
would have saved are resolved on this host, as for a blocking run
(:func:`place_and_route_batch_single.unit_deck_hashes`).
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from typing import Any

from . import remote_transport, sim_batch, sim_batch_read
from ._jsonnum import is_finite_number
from .place_and_route import PlaceAndRouteError
from .place_and_route_batch_async import (
    MANIFEST_INVALID_CODE,
    MANIFEST_MISMATCH_CODE,
)
from .place_and_route_batch_inputs import _NO_FALLBACK
from .place_and_route_batch_job import (
    BATCH_IDENTITY_FILENAME,
    BATCH_JOB_TOOL,
    BATCH_REQUEST_FILENAME,
    PAR_IMAGE_PROFILES,
    batch_block,
    flow_identity,
    request_digest,
    resolve_fleet_config,
)
from .sim_batch_async import BATCH_JOB_ID_INVALID_CODE
from .sim_batch_job_timeout import caller_poll_timeout_s

#: ``sim_batch_async.new_job_id``'s alphabet: the only ids that can name a job.
_JOB_ID_RE = re.compile(r"[A-Za-z0-9._-]+")

#: ``request_digest``'s output: a lowercase SHA-256 hex digest.
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")

#: The AWS CLI's own report of an S3 object that is not there.
_MISSING_OBJECT = re.compile(r"An error occurred \((?:404|NotFound|NoSuchKey)\)")


def _check_reference(job_id: str, digest: str) -> None:
    """Refuse a job id or digest that cannot be the submit's, before the
    request is compared or the fleet is read."""
    if not _JOB_ID_RE.fullmatch(job_id):
        raise PlaceAndRouteError(
            f"--attach: invalid batch job id {job_id!r} (allowed: letters, "
            "digits, '.', '_', '-'). With --request-sha256, --attach takes the "
            "job id --submit-only printed, not a manifest path",
            code=BATCH_JOB_ID_INVALID_CODE,
        )
    if not _DIGEST_RE.fullmatch(digest):
        raise PlaceAndRouteError(
            f"--request-sha256 {digest!r} is not a SHA-256 digest: pass the 64 "
            "lowercase hex digits --submit-only printed as `request_sha256`",
            code=MANIFEST_INVALID_CODE,
        )


def _not_this_job(job_id: str, why: str) -> PlaceAndRouteError:
    return PlaceAndRouteError(
        f"--attach: batch job {job_id} is not the job this request was "
        f"submitted from: {why}",
        code=MANIFEST_MISMATCH_CODE,
    )


def _transport_error(job_id: str, exc: sim_batch.BatchError) -> PlaceAndRouteError:
    # Deferred: both load the `klt sim` orchestrator, as this module must not.
    from . import place_and_route_batch as _par_batch
    from . import place_and_route_batch_single as _single

    return _single._failure_error(_par_batch._transport_failure(job_id, exc))


def _read_json(
    config: sim_batch.BatchConfig,
    job_id: str,
    key: str,
    runner: remote_transport.CommandRunner | None,
) -> dict[str, Any] | None:
    """One JSON object of the job's own record, ``key`` under its prefix, or
    ``None`` when the job has no such object."""
    try:
        result = sim_batch_read.read_job_object(
            config, job_id, key, "-", runner=runner, label=f"aws s3 cp ({key})"
        )
    except sim_batch.BatchError as exc:
        if _MISSING_OBJECT.search(str(exc)):
            return None
        raise _transport_error(job_id, exc) from exc
    try:
        document = json.loads(result.stdout or "")
    except ValueError as exc:
        raise _not_this_job(job_id, f"its {key} is not JSON ({exc})") from exc
    if not isinstance(document, dict):
        raise _not_this_job(job_id, f"its {key} is not a JSON object")
    return document


def _submitted_settings(
    config: sim_batch.BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> tuple[str, float]:
    """The image profile and job timeout ``job_id`` was submitted with, from
    its ``job.json``. An id the configured bucket does not hold is
    ``batch_unknown_job``, so a mistyped id is refused at once instead of
    polled until the budget runs out; another verb's job is a mismatch."""
    try:
        exists = sim_batch.job_exists(config, job_id, runner=runner)
    except sim_batch.BatchError as exc:
        raise _transport_error(job_id, exc) from exc
    if not exists:
        raise PlaceAndRouteError(
            f"--attach: no batch job {job_id!r} in the configured bucket under "
            f"prefix {config.jobs_prefix!r} (never submitted, wrong "
            "bucket/profile/region, or expired)",
            code=sim_batch.BATCH_UNKNOWN_JOB_CODE,
        )
    spec = _read_json(config, job_id, "job.json", runner) or {}
    if spec.get("tool") != BATCH_JOB_TOOL:
        raise _not_this_job(
            job_id,
            f"its job.json names tool {spec.get('tool')!r}, not a `klt place-and-route "
            "--backend batch` job",
        )
    # A job predating profile selection recorded none and ran on the default.
    profile = spec.get("image_profile", PAR_IMAGE_PROFILES[0])
    seconds = spec.get("timeout_seconds")
    if profile not in PAR_IMAGE_PROFILES or not (
        is_finite_number(seconds) and seconds > 0
    ):
        raise _not_this_job(
            job_id,
            f"its job.json records image_profile {profile!r} and "
            f"timeout_seconds {seconds!r}, which no `klt place-and-route` "
            "submit writes",
        )
    return profile, float(seconds)


def _check_identity(
    config: sim_batch.BatchConfig,
    job_id: str,
    unit: dict[str, Any],
    digest: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Refuse a job another submit launched. The caller's digest binds this
    request to *a* submit; only the digest the job itself recorded says that
    ``job_id`` is that submit's job."""
    key = f"inputs/{BATCH_IDENTITY_FILENAME}"
    identity = _read_json(config, job_id, key, runner)
    if identity is None:
        _check_uploaded_request(config, job_id, unit, runner)
        return
    recorded = identity.get("request_sha256")
    if recorded != digest:
        raise _not_this_job(
            job_id,
            f"its submit recorded request_sha256 {str(recorded)[:12]}, not "
            f"{digest[:12]}. Pass the job id and the request_sha256 of one submit",
        )


def _check_uploaded_request(
    config: sim_batch.BatchConfig,
    job_id: str,
    unit: dict[str, Any],
    runner: remote_transport.CommandRunner | None,
) -> None:
    """:func:`_check_identity` for a job that recorded no digest: the request
    its runner answered must be this one. The upload rewrote macro file paths
    after the digest was taken, so a request that differs in ``macros`` alone
    may or may not be this one, and is refused as undecided."""
    key = f"inputs/{BATCH_REQUEST_FILENAME}"
    uploaded = _read_json(config, job_id, key, runner)
    if uploaded is None:
        raise _not_this_job(job_id, f"it has no uploaded {key}")
    submitted = flow_identity(uploaded)
    given = flow_identity(json.loads(json.dumps(unit)))
    differing = sorted(
        name
        for name in submitted.keys() | given.keys()
        if submitted.get(name) != given.get(name)
    )
    if not differing:
        return
    if differing == ["macros"]:
        raise PlaceAndRouteError(
            f"--attach: cannot tell whether batch job {job_id} is this request's: "
            "it recorded no request_sha256 (an earlier klt submitted it, or a "
            "multi-corner run did), and its uploaded `macros` differ from this "
            "request's, which the upload's rewrite of macro file paths may or may "
            "not explain. Collect it with the submit's par-submit.json manifest",
            code=MANIFEST_MISMATCH_CODE,
        )
    raise _not_this_job(
        job_id,
        "the request it was submitted with differs in "
        + ", ".join(f"`{name}`" for name in differing)
        + ". Pass the job id and the request_sha256 of one submit",
    )


def _as_submitted(
    config: sim_batch.BatchConfig,
    batch: dict[str, Any],
    job_id: str,
    profile: str,
    timeout_s: float,
) -> sim_batch.BatchConfig:
    """``config`` with the job's own profile and timeout wherever the
    request's ``batch`` names none, as a manifest's saved values apply. The
    bucket, region and prefix stay the ones the job's record was read from."""
    if "image_profile" in batch and config.image_profile != profile:
        raise PlaceAndRouteError(
            f"--attach: job {job_id} was submitted to image_profile '{profile}', "
            f"but the request names '{config.image_profile}'; set the "
            "request.batch.image_profile the submit used, or omit it",
            code=MANIFEST_MISMATCH_CODE,
        )
    config = dataclasses.replace(config, image_profile=profile)
    if config.job_timeout_s is not None:
        return config  # the poll budget already follows the request's own
    budget = config.poll_timeout_s
    if "poll_timeout_s" not in batch:
        budget = caller_poll_timeout_s(timeout_s)
    return dataclasses.replace(config, job_timeout_s=timeout_s, poll_timeout_s=budget)


def attach_job(
    request_path: str,
    request: dict[str, Any],
    corner: str | None,
    job_id: str,
    *,
    digest: str,
    pdk_variant: str | None,
    pdk_root: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait for ``job_id``, install its artifacts and return its report, as
    :func:`place_and_route_batch_async.attach` does from a manifest.

    ``digest`` is the ``request_sha256`` its submit printed. The request is
    compared with it before the fleet is read, then the job's own record
    supplies what the manifest would have (see the module docstring); every
    refusal is raised before the job is polled or anything is installed.
    """
    # Deferred for the same reason as in `_transport_error`.
    from . import place_and_route_batch_single as _single

    _check_reference(job_id, digest)
    batch = batch_block(request)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    unit = _single.single_unit_request(request, corner, request_dir)
    actual = request_digest(unit)
    if actual != digest:
        raise PlaceAndRouteError(
            f"--attach: the request does not match --request-sha256 (job "
            f"{job_id}): its flow-defining fields hash to {actual[:12]}, the "
            f"submitted request's to {digest[:12]}. Attach with the request the "
            "job was submitted from; `batch` and `threads` may differ",
            code=MANIFEST_MISMATCH_CODE,
        )
    # The job's own timeout is not known yet; `_as_submitted` applies it.
    config = resolve_fleet_config(
        request, pdk_variant, 0.0, _NO_FALLBACK, collecting=True
    )
    profile, timeout_s = _submitted_settings(config, job_id, runner)
    _check_identity(config, job_id, unit, digest, runner)
    config = _as_submitted(config, batch, job_id, profile, timeout_s)
    nominal, repair = _single.unit_deck_hashes(unit, pdk_variant, pdk_root)
    with tempfile.TemporaryDirectory(prefix="klt-par-batch-") as scratch:
        return _single.collect_single(
            config,
            job_id,
            request_dir=request_dir,
            deck_content_hash=nominal,
            repair_deck_hashes=repair,
            unit=unit,
            scratch=scratch,
            runner=runner,
            sleep=sleep,
        )


def collector(digest: str) -> Callable[..., dict[str, Any]]:
    """:func:`attach_job` bound to ``digest``, callable as ``attach`` is."""
    return functools.partial(attach_job, digest=digest)


__all__ = ["attach_job", "collector"]
