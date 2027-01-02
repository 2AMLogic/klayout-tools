"""Build the worker command and inputs for one place-and-route batch unit,
and resolve the fleet config its job runs under."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shlex
from collections.abc import Iterator
from typing import Any

from . import _batch_common, sim_batch
from .place_and_route import PlaceAndRouteError
from .sim_errors import SimError

#: The tree input and the per-unit request under ``inputs/``.
BATCH_TREE_FILENAME = "tree.tar.gz"
BATCH_REQUEST_FILENAME = "request.json"

#: What a single-unit submit records about itself under ``inputs/``, for
#: ``--attach JOB_ID`` (issue #12597): ``{"request_sha256": DIGEST}``. The
#: uploaded request cannot stand in for it, because the upload rewrites macro
#: file paths after the digest is taken. The runner does not read it.
BATCH_IDENTITY_FILENAME = "submit_identity.json"

#: The stage-output directory the runner writes under the extracted tree:
#: recorded in ``_batch_common.BATCH_TREE_ROOT_FILENAME`` so collected
#: reports can be re-rooted, and copied out to
#: ``$EDA_OUTPUT_DIR/artifacts/``.
STAGE_DIRNAME = ".klt/place-and-route"

#: ``job.json``'s ``tool`` label.
BATCH_JOB_TOOL = "openroad"

#: Both profiles run the fleet's OpenROAD image. The first is the default.
PAR_IMAGE_PROFILES = ("heavy", "heavylong")

BATCH_THREADS_EXCEED_VCPUS_CODE = "batch_threads_exceed_vcpus"

#: Request keys that tune *how* a job is submitted or run, not what flow it
#: runs: left out of the request digest so ``--threads`` or
#: ``--wait-for-capacity`` given on one invocation and not the other never
#: makes a finished job uncollectable. The runner reports its effective
#: thread count in the collected report.
_SUBMIT_SIDE_KEYS = frozenset({"batch", "threads"})


def flow_identity(unit: dict[str, Any]) -> dict[str, Any]:
    """The fields of ``unit`` that define the flow it runs."""
    return {k: v for k, v in unit.items() if k not in _SUBMIT_SIDE_KEYS}


def request_digest(unit: dict[str, Any]) -> str:
    """Hash the caller's unit request before rewriting macro paths for upload."""
    encoded = json.dumps(flow_identity(unit), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def batch_block(request: dict[str, Any]) -> dict[str, Any]:
    """``request.batch``, empty when absent, refusing one that is no object."""
    batch = request.get("batch")
    if batch is None:
        return {}
    if not isinstance(batch, dict):
        raise PlaceAndRouteError(f"request.batch must be a JSON object (got {batch!r})")
    return batch


def resolve_fleet_config(
    request: dict[str, Any],
    pdk_variant: str | None,
    timeout_s: float,
    no_fallback: str,
    *,
    collecting: bool = False,
) -> sim_batch.BatchConfig:
    """:func:`sim_batch.resolve_batch_config` fed a synthetic request, so the
    fleet config resolves exactly as for ``klt sim``/``klt netlist``, except
    that ``request.batch.image_profile`` is read against
    :data:`PAR_IMAGE_PROFILES` before any S3 write. ``no_fallback`` closes
    each error, as the calling backend phrases it. ``collecting`` leaves out
    the checks about a job yet to be launched: the published runner's version
    and the job ceiling."""
    synthetic: dict[str, Any] = {"batch": batch_block(request)}
    if pdk_variant:
        synthetic["models"] = {"pdk": pdk_variant}
    try:
        return sim_batch.resolve_batch_config(
            synthetic,
            corner_count=1,
            timeout_s=timeout_s,
            image_profiles=PAR_IMAGE_PROFILES,
            check_runner=not collecting,
            check_budget_ceiling=not collecting,
        )
    except (SimError, sim_batch.BatchError) as exc:
        raise PlaceAndRouteError(
            f"batch backend: {exc} {no_fallback}", code=getattr(exc, "code", None)
        ) from exc


def with_capacity_wait_override(
    request: dict[str, Any], capacity_wait_s: float | None, backend: str
) -> dict[str, Any]:
    """Fold ``--wait-for-capacity`` into a copy of ``request.batch.capacity_wait_s``
    (issue #9692), leaving the loaded request untouched.

    The flag wins over the request field. The value goes through the one
    resolver the field uses (:func:`sim_batch.resolve_capacity_wait_s`), so a
    negative, non-finite, boolean or non-numeric value is refused before any
    upload, and :func:`resolve_fleet_config` then
    reads it exactly as it reads the request field. ``backend`` is the
    *resolved* backend: a flag with nothing to wait for (``local``, including
    a host-default ``batch`` that stepped back for a single unit) is refused,
    as ``klt sim`` refuses it, rather than accepted and ignored.
    """
    if capacity_wait_s is None:
        return request
    try:
        value = sim_batch.resolve_capacity_wait_s({"capacity_wait_s": capacity_wait_s})
    except SimError as exc:
        raise PlaceAndRouteError(str(exc), code=getattr(exc, "code", None)) from exc
    if backend != "batch":
        raise PlaceAndRouteError(
            f"--wait-for-capacity requires backend 'batch' (got '{backend}')"
        )
    return {**request, "batch": {**batch_block(request), "capacity_wait_s": value}}


def declared_input_fields(
    request: dict[str, Any],
) -> Iterator[tuple[dict[str, Any], str]]:
    """Yield the request fields whose files the batch packager needs."""
    yield request, "netlist"
    for macro in request.get("macros") or []:
        if isinstance(macro, dict):
            for key in ("lef", "gds"):
                if isinstance(macro.get(key), str) and macro[key]:
                    yield macro, key
    floor = request.get("floorplan")
    if isinstance(floor, dict) and floor.get("method") == "def":
        if isinstance(floor.get("def_path"), str) and floor["def_path"]:
            yield floor, "def_path"
    # Issue #12654. A ``$PDK_ROOT/`` value is relative, so it is left for the
    # worker, which places it under its own PDK.
    if request.get("post_route_spef") and request.get("post_route_spef_rules"):
        yield request, "post_route_spef_rules"


def unit_request(
    request: dict[str, Any], corner: str | None, request_dir: str | None = None
) -> dict[str, Any]:
    """Stage one worker request using archive-relative paths for absolute inputs."""
    unit = copy.deepcopy(request)
    if corner is not None:
        unit["pdk"].pop("rebuild_corners", None)
        unit["pdk"]["corner"] = corner
    unit.pop("backend", None)
    if request_dir is not None:
        root = os.path.realpath(request_dir)
        for owner, key in declared_input_fields(unit):
            if os.path.isabs(owner[key]):
                owner[key] = os.path.relpath(os.path.realpath(owner[key]), root)
    return unit


def _thread_preflight(threads: int | str) -> str:
    """Resolve max or refuse an undersized worker before any routing starts."""
    capacity = "klt_vcpus=$(nproc) || exit 1; "
    if threads == "max":
        return capacity + "klt_threads=$klt_vcpus; "
    envelope = json.dumps(
        {
            "schema_version": 1,
            "error": {
                "command": "place-and-route",
                "code": BATCH_THREADS_EXCEED_VCPUS_CODE,
                "message": "requested %s OpenROAD threads but the worker has %s vCPUs",
            },
        }
    )
    fmt = shlex.quote(envelope + "\n")
    return (
        capacity
        + f"klt_threads={shlex.quote(str(threads))}; "
        + 'if ! [ "$klt_threads" -le "$klt_vcpus" ]; then '
        + f'printf {fmt} "$klt_threads" "$klt_vcpus" '
        + f'> "$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"; exit 1; fi; '
    )


def _stage_copy(stage_dir: str) -> str:
    """Shell that copies ``stage_dir`` -- when it exists -- into
    ``$EDA_OUTPUT_DIR/artifacts/``; safe to run twice."""
    out = f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_ARTIFACTS_DIRNAME}'
    return (
        f'if [ -d {stage_dir} ]; then mkdir -p {out}" && '
        f'cp -a {stage_dir}/. {out}/"; fi'
    )


def build_job_spec(
    *,
    request_name: str,
    unit: dict[str, Any],
    tarball_path: str,
    pdk_variant: str | None,
    timeout_s: float,
    version_check: str = "enforce",
    request_sha256: str | None = None,
) -> sim_batch.BatchJobSpec:
    """One unit's job as a :class:`~klayout_tools.sim_batch.BatchJobSpec`,
    recording ``request_sha256`` as :data:`BATCH_IDENTITY_FILENAME` when given.

    ``cmd`` is the runner-version preflight, then: extract the tree into a
    fresh directory, record that directory's path, install the unit request
    over the original, and run ``klt place-and-route`` there with ``--backend
    local --format json``. The report goes to ``report.json`` and stderr is
    teed to ``stderr.log`` (where klt writes an error envelope), the channels
    ``klt sim``'s batch job uses; the stage output is copied to
    ``$EDA_OUTPUT_DIR/artifacts/`` when ``klt place-and-route`` returns,
    whether or not the run succeeded, and once more when the harness ends the
    job at its ceiling instead (issue #11572). The harness runs this command
    under ``timeout``, whose ``TERM`` reaches the job's shell while it waits
    on ``klt``, so a ``TERM``/``INT``/``HUP`` trap repeats the copy before
    the shell goes on: a timed-out route's stage records and engine logs
    still reach ``outputs/``. A job killed outright (``SIGKILL`` after the
    harness's grace, a reclaimed instance) copies nothing.
    """
    name = shlex.quote(request_name)
    argv = ["klt place-and-route", name]
    if pdk_variant:
        argv += ["--pdk", shlex.quote(pdk_variant)]
    argv += ["--backend local --format json"]
    identity = (
        ()
        if request_sha256 is None
        else (
            sim_batch.BatchJobInput(
                name=BATCH_IDENTITY_FILENAME,
                label="submit identity",
                content=json.dumps({"request_sha256": request_sha256}),
            ),
        )
    )
    preflight = sim_batch.par_backend_preflight_lines()
    if "threads" in unit:
        preflight += _thread_preflight(unit["threads"])
        argv.append('--threads "$klt_threads"')
    killed_dir = f'"$w/{STAGE_DIRNAME}"'  # expanded when the trap runs
    command = _batch_common.build_job_command(
        tree_member=BATCH_TREE_FILENAME,
        run=" ".join(argv),
        err_cls=PlaceAndRouteError,
        stdout_target=sim_batch.BATCH_REPORT_FILENAME,
        version_check=version_check,
        preflight_extra=preflight,
        extra_setup=(
            f'cp "$EDA_INPUT_DIR/{BATCH_REQUEST_FILENAME}" "$w/"{name}',
            # Installed before `cd "$w"`, so the handler names the tree by
            # `$w`; the tail below runs inside it and uses the relative name.
            f"trap {shlex.quote(_stage_copy(killed_dir))} TERM INT HUP",
        ),
        tree_root_subdir=STAGE_DIRNAME,
        extra_tail=_stage_copy(STAGE_DIRNAME),
    )
    return _batch_common.build_job_spec(
        cmd=command,
        tool=BATCH_JOB_TOOL,
        pdk_variant=pdk_variant,
        tree_member=BATCH_TREE_FILENAME,
        tree_label="request tree",
        tarball_path=tarball_path,
        timeout_s=timeout_s,
        # Deliberately NOT _batch_common.job_timeout_seconds': unlike every
        # sibling backend this command wraps `klt place-and-route` in no inner
        # `timeout`, so there is nothing for that headroom to fire ahead of,
        # and `request.batch.job_timeout_s` is documented as the bound on one
        # job (docs/cli/place-and-route.md). Adding the overhead would push
        # the real cap past the number the operator set.
        timeout_seconds=int(timeout_s),
        extra_inputs=(
            sim_batch.BatchJobInput(
                name=BATCH_REQUEST_FILENAME,
                label="unit request",
                content=json.dumps(unit),
            ),
            *identity,
        ),
    )
