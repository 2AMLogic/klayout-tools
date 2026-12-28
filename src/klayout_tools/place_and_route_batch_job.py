"""Build the worker command and inputs for one place-and-route batch unit,
and resolve the fleet config its job runs under."""

from __future__ import annotations

import copy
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

#: The stage-output directory the runner writes under the extracted tree:
#: recorded in ``_batch_common.BATCH_TREE_ROOT_FILENAME`` so collected
#: reports can be re-rooted, and copied out to
#: ``$EDA_OUTPUT_DIR/artifacts/``.
STAGE_DIRNAME = ".klt/place-and-route"

#: ``job.json``'s ``tool`` label.
BATCH_JOB_TOOL = "openroad"

#: The fleet profiles a place-and-route job may run on (issue #9421), first
#: entry the default for ``request.batch.image_profile``: ``heavy``, the one
#: published profile whose image carries ``openroad`` (2am's
#: ``batch-fleet-provision.sh`` ``profile_name_for``; its
#: ``repo-script-submit.py`` lists heavy as "yosys, OpenROAD, klt"). The
#: ``sim`` image has no ``openroad``, so a job there fails on the runner after
#: an instance was launched. Known by name only: whether the image actually
#: carries the tool is not knowable from this repo.
PAR_IMAGE_PROFILES = ("heavy",)

BATCH_THREADS_EXCEED_VCPUS_CODE = "batch_threads_exceed_vcpus"


def resolve_fleet_config(
    request: dict[str, Any],
    pdk_variant: str | None,
    timeout_s: float,
    no_fallback: str,
) -> sim_batch.BatchConfig:
    """:func:`sim_batch.resolve_batch_config` fed a synthetic request, so the
    fleet config resolves exactly as for ``klt sim``/``klt netlist``, except
    that ``request.batch.image_profile`` is read against
    :data:`PAR_IMAGE_PROFILES` (issue #9421): omitted means ``heavy``, and
    ``sim``/``simlong`` or any other name is refused here, before any S3
    write. ``no_fallback`` closes each error, as the calling backend phrases
    it."""
    synthetic: dict[str, Any] = {}
    if pdk_variant:
        synthetic["models"] = {"pdk": pdk_variant}
    if isinstance(request.get("batch"), dict):
        synthetic["batch"] = request["batch"]
    try:
        return sim_batch.resolve_batch_config(
            synthetic,
            corner_count=1,
            timeout_s=timeout_s,
            image_profiles=PAR_IMAGE_PROFILES,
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
    batch = request.get("batch")
    return {
        **request,
        "batch": {
            **(batch if isinstance(batch, dict) else {}),
            "capacity_wait_s": value,
        },
    }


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
) -> sim_batch.BatchJobSpec:
    """One unit's job as a :class:`~klayout_tools.sim_batch.BatchJobSpec`.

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
        ),
    )
