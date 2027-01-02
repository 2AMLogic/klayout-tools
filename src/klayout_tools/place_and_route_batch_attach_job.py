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
* ``inputs/request.json`` is the request the runner answered. Its
  flow-defining fields must be this request's, so a job id paired with
  another job's digest is refused instead of collected as this request's.

Nothing is uploaded or launched, and OpenROAD never runs here. The Liberty
deck hashes a manifest would have saved are resolved on this host, as for a
blocking run (:func:`place_and_route_batch_single.unit_deck_hashes`).
"""

from __future__ import annotations

import functools
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from typing import Any

from . import place_and_route_batch as _par_batch
from . import place_and_route_batch_single as _single
from . import remote_transport, sim_batch, sim_batch_read
from ._jsonnum import is_finite_number
from .place_and_route import PlaceAndRouteError
from .place_and_route_batch_async import (
    _SUBMIT_SIDE_KEYS,
    MANIFEST_INVALID_CODE,
    MANIFEST_MISMATCH_CODE,
    request_digest,
)
from .place_and_route_batch_job import (
    BATCH_JOB_TOOL,
    BATCH_REQUEST_FILENAME,
    PAR_IMAGE_PROFILES,
)
from .sim_batch_async import BATCH_JOB_ID_INVALID_CODE
from .sim_errors import SimError

#: ``sim_batch_async.new_job_id``'s alphabet: the only ids that can name a job.
_JOB_ID_RE = re.compile(r"[A-Za-z0-9._-]+")

#: ``request_digest``'s output: a lowercase SHA-256 hex digest.
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")

#: The AWS CLI's own report of an S3 object that is not there.
_MISSING_OBJECT = re.compile(r"An error occurred \((?:404|NotFound|NoSuchKey)\)")

#: The macro fields the upload rewrites to archive members
#: (:func:`place_and_route_batch_inputs._stage_macro`): the one part of a
#: request whose uploaded spelling can differ from the caller's.
_MACRO_FILE_KEYS = frozenset({"lef", "gds", "lib", "liberty"})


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
    return _single._failure_error(_par_batch._transport_failure(job_id, exc))


def _location_config(
    request: dict[str, Any], pdk_variant: str | None
) -> sim_batch.BatchConfig:
    """Where the job's record is read from: the bucket, region and jobs prefix
    this request and environment resolve, without the checks that are about a
    job about to be launched (the runner-version gate, the budget ceiling)."""
    synthetic: dict[str, Any] = {}
    if pdk_variant:
        synthetic["models"] = {"pdk": pdk_variant}
    if isinstance(request.get("batch"), dict):
        synthetic["batch"] = request["batch"]
    try:
        return sim_batch.resolve_batch_config(
            synthetic,
            corner_count=1,
            timeout_s=_par_batch._job_timeout_s(request),
            image_profiles=PAR_IMAGE_PROFILES,
            check_runner=False,
            check_budget_ceiling=False,
        )
    except (SimError, sim_batch.BatchError) as exc:
        raise PlaceAndRouteError(
            f"batch backend: {exc} {_par_batch._NO_FALLBACK}",
            code=getattr(exc, "code", None),
        ) from exc


def _read_json(
    config: sim_batch.BatchConfig,
    job_id: str,
    key: str,
    runner: remote_transport.CommandRunner | None,
) -> Any:
    """One JSON object of the job's own record, ``key`` under its prefix."""
    try:
        result = sim_batch_read.read_job_object(
            config, job_id, key, "-", runner=runner, label=f"aws s3 cp ({key})"
        )
    except sim_batch.BatchError as exc:
        if _MISSING_OBJECT.search(str(exc)):
            raise _not_this_job(job_id, f"it has no uploaded {key}") from exc
        raise _transport_error(job_id, exc) from exc
    try:
        return json.loads(result.stdout or "")
    except ValueError as exc:
        raise _not_this_job(job_id, f"its {key} is not JSON ({exc})") from exc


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
    spec = _read_json(config, job_id, "job.json", runner)
    if not isinstance(spec, dict) or spec.get("tool") != BATCH_JOB_TOOL:
        tool = spec.get("tool") if isinstance(spec, dict) else None
        raise _not_this_job(
            job_id,
            f"its job.json names tool {tool!r}, not a `klt place-and-route "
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


def _flow_identity(unit: dict[str, Any]) -> dict[str, Any]:
    """``unit`` without what a submit tunes or rewrites: the submit-side keys
    the digest leaves out too, and each macro's file paths."""
    identity = {k: v for k, v in unit.items() if k not in _SUBMIT_SIDE_KEYS}
    if isinstance(identity.get("macros"), list):
        identity["macros"] = [
            {k: v for k, v in macro.items() if k not in _MACRO_FILE_KEYS}
            if isinstance(macro, dict)
            else macro
            for macro in identity["macros"]
        ]
    return identity


def _check_uploaded_request(
    config: sim_batch.BatchConfig,
    job_id: str,
    unit: dict[str, Any],
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Refuse a job whose runner answered another request. The caller's
    digest binds this request to the one some submit hashed; only the job's
    own upload says that ``job_id`` is that submit's job."""
    key = f"inputs/{BATCH_REQUEST_FILENAME}"
    uploaded = _read_json(config, job_id, key, runner)
    if not isinstance(uploaded, dict):
        raise _not_this_job(job_id, f"its {key} is not a JSON object")
    submitted = _flow_identity(uploaded)
    given = _flow_identity(json.loads(json.dumps(unit)))
    differing = sorted(
        name
        for name in submitted.keys() | given.keys()
        if submitted.get(name) != given.get(name)
    )
    if differing:
        raise _not_this_job(
            job_id,
            "the request it was submitted with differs in "
            + ", ".join(f"`{name}`" for name in differing)
            + ". Pass the job id and the request_sha256 of one submit",
        )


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
    _check_reference(job_id, digest)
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
    location = _location_config(request, pdk_variant)
    profile, timeout_s = _submitted_settings(location, job_id, runner)
    _check_uploaded_request(location, job_id, unit, runner)
    request, config = _single.submitted_config(request, pdk_variant, profile, timeout_s)
    if config.image_profile != profile:
        raise PlaceAndRouteError(
            f"--attach: job {job_id} was submitted to image_profile '{profile}', "
            f"but the request names '{config.image_profile}'; set the "
            "request.batch.image_profile the submit used, or omit it",
            code=MANIFEST_MISMATCH_CODE,
        )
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
