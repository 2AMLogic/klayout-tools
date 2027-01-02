"""``klt place-and-route --backend batch`` for a single-unit flow run
(issue #5799).

``place_and_route_batch`` dispatches one fleet job per ``pdk.rebuild_corners``
unit. A real ~12k-instance route is a ~78-minute single-threaded OpenROAD
process, and with one corner there was no way to move it off the host. This
module submits **the whole flow** -- honoring ``target_stage`` -- as **one**
fleet job when the backend is selected *explicitly* (``--backend batch`` or
``request.backend``):

* A host-default ``$KLT_SIM_BACKEND=batch`` still keeps a single unit local
  (:func:`place_and_route_batch.resolve_backend`): it is a preference, and a
  smoke/debug run must not go to the fleet.
* The request is shipped unchanged (``backend`` dropped; a one-element
  ``pdk.rebuild_corners`` list becomes ``pdk.corner`` exactly as in a
  multi-corner unit), so the runner executes the same flow a local run would.
* The runner's ``.klt/place-and-route/`` is copied back into this host's
  ``.klt/place-and-route/`` (no ``<corner>/`` subdirectory), so
  ``--check``/``--rerun`` and every report path read as for a local run.
* The returned report is the runner's own single-run report with its effective
  OpenROAD thread count and the fleet job metadata in ``environment``.
* **No fallback, ever.** A failed upload, launch, poll or run raises
  :class:`~klayout_tools.place_and_route.PlaceAndRouteError` carrying the
  existing ``batch_*`` ``error.code``; OpenROAD is never launched here. What
  a failed job's runner had written is installed under
  ``.klt/place-and-route/failed-<job_id>/`` and named in the error (issue
  #11572, :mod:`klayout_tools.place_and_route_batch_failure`).

Transport, packaging, the job spec, the preflight and the failure translation
are :mod:`klayout_tools.place_and_route_batch`'s, called as they are.

The run is two halves, :func:`submit_single` (preflight, upload, launch) and
:func:`collect_single` (poll, collect, install, deck check). A blocking run
does both in one call; ``--submit-only`` / ``--attach`` do one each, from
separate sessions (:mod:`klayout_tools.place_and_route_batch_async`, issue
#9761).
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import tempfile
import time
from collections.abc import Callable
from typing import Any

from . import place_and_route_batch as _par_batch
from . import remote_transport, sim_batch
from ._report_verify import get_path
from .pdk import PdkNotFoundError, find_pdk
from .pdk_cells import default_variant_shipping
from .place_and_route import PlaceAndRouteError
from .place_and_route_batch_job import resolve_fleet_config
from .place_and_route_corner_decks import (
    reaches_repair_stage,
    repair_corner_names,
    repair_deck_hashes,
    requested_repair_corners,
)
from .place_and_route_macro_lib import liberty_identity
from .place_and_route_request import _validate_target_stage


def _refuse_search(request: dict[str, Any]) -> None:
    if "utilization_search" in request:
        raise PlaceAndRouteError(
            "request.utilization_search is not supported with the batch backend "
            "(its trials run serially on this host)"
        )


def single_unit_request(
    request: dict[str, Any], corner: str | None, request_dir: str | None = None
) -> dict[str, Any]:
    """Stage the single job, replacing a one-element rebuild list with its corner."""
    _refuse_search(request)  # every submit and attach path builds its unit here
    selected = corner if "rebuild_corners" in request["pdk"] else None
    return _par_batch.unit_request(request, selected, request_dir)


def _check_deck(
    report: dict[str, Any],
    job_id: str,
    local_deck: str | None,
) -> None:
    """Compare the runner's Liberty deck with the submitter's selected deck."""
    runner_deck = _par_batch._runner_deck_hash(report)
    if local_deck is not None and local_deck != runner_deck:
        raise _par_batch._UnitFailed(
            f"batch job {job_id}: the runner's liberty deck ({runner_deck}) "
            f"differs from the expected deck ({local_deck}); the fleet image's PDK "
            f"does not match {_par_batch._NO_FALLBACK}",
            code=_par_batch.BATCH_DECK_MISMATCH_CODE,
            job_id=job_id,
        )


def _local_repair_deck_hashes(
    unit: dict[str, Any], variant: str | None, root: str | None
) -> dict[str, str]:
    """Capture each available repair deck, even on a partially installed PDK."""
    pdk = unit["pdk"]
    names = requested_repair_corners(pdk)
    if not names or not reaches_repair_stage(
        _validate_target_stage(unit.get("target_stage", "route"))
    ):
        return {}
    cell_library = pdk["cell_library"]
    try:
        info = default_variant_shipping(
            cell_library, find_pdk(variant=variant, root=root), variant, root
        )
    except PdkNotFoundError:
        return {}
    # With an implicit nominal corner the runner tells us which named deck
    # was nominal. Its digest then lives in provenance.deck on collection.
    extras = [name for name in names if name != pdk.get("corner")]
    hashes = repair_deck_hashes(extras, cell_library, info)
    return {name: digest for name, digest in hashes.items() if digest is not None}


def _local_nominal_hash(
    unit: dict[str, Any], variant: str | None, root: str | None
) -> str | None:
    """This host's digest of the nominal deck, in the form the run reports it:
    a repair-corner run covers the files the deck includes."""
    pdk = unit["pdk"]
    library, corner = pdk["cell_library"], pdk.get("corner")
    if requested_repair_corners(pdk) is None:
        return _par_batch._local_deck_hash(library, corner, variant, pdk_root=root)
    try:
        path, _corner, _info = _par_batch._resolve_liberty(
            library, corner, variant=variant, root=root
        )
    except PlaceAndRouteError:
        return None
    return liberty_identity(path)


def _reported_nominal_corner(report: dict[str, Any], cell_library: str) -> str:
    name = get_path(report, ("provenance", "deck", "name"))
    prefix = f"{cell_library}__"
    return (
        name[len(prefix) :] if isinstance(name, str) and name.startswith(prefix) else ""
    )


def _check_repair_corners(
    report: dict[str, Any],
    job_id: str,
    unit: dict[str, Any],
    saved_hashes: dict[str, str],
) -> None:
    """Require the runner to have honored the request before accepting its output."""
    pdk = unit["pdk"]
    names = requested_repair_corners(pdk)
    if names is None:
        return
    target = _validate_target_stage(unit.get("target_stage", "route"))
    nominal = pdk.get("corner") or _reported_nominal_corner(report, pdk["cell_library"])
    expected = (
        repair_corner_names(names, nominal) if reaches_repair_stage(target) else None
    )
    repair = report.get("timing_repair")
    actual = (
        repair.get("corners", "<missing>") if isinstance(repair, dict) else "<missing>"
    )
    stage = report.get("stage_reached")
    if stage != target or actual != expected or (expected is not None and not nominal):
        raise _par_batch._UnitFailed(
            f"batch job {job_id}: the runner did not confirm "
            f"request.pdk.repair_corners {list(names)!r} for target stage '{target}'. "
            f"The runner reached {stage!r} "
            f"with timing_repair.corners {actual!r}, expected {expected!r}. "
            f"Use a fleet image that supports multi-corner timing repair "
            f"{_par_batch._NO_FALLBACK}",
            code=_par_batch.BATCH_DECK_MISMATCH_CODE,
            job_id=job_id,
        )
    for name, saved in saved_hashes.items():
        digest = (
            _par_batch._runner_deck_hash(report)
            if name == nominal
            else get_path(report, ("provenance", "repair_decks", name))
        )
        if digest != saved:
            raise _par_batch._UnitFailed(
                f"batch job {job_id}: repair corner '{name}' reported Liberty digest "
                f"{digest!r}, expected {saved!r} {_par_batch._NO_FALLBACK}",
                code=_par_batch.BATCH_DECK_MISMATCH_CODE,
                job_id=job_id,
            )


def unit_deck_hashes(
    unit: dict[str, Any],
    variant: str | None,
    root: str | None,
    *,
    manifest: dict[str, Any] | None = None,
) -> tuple[str | None, dict[str, str]]:
    """Resolve only the deck hashes a submit manifest has not already recorded."""
    saved = manifest or {}
    nominal = (
        saved["deck_content_hash"]
        if "deck_content_hash" in saved
        else _local_nominal_hash(unit, variant, root)
    )
    repair = (
        saved["repair_deck_hashes"]
        if "repair_deck_hashes" in saved
        else _local_repair_deck_hashes(unit, variant, root)
    )
    return nominal, repair


def submitted_config(
    request: dict[str, Any],
    pdk_variant: str | None,
    image_profile: str,
    job_timeout_s: float | None,
) -> tuple[dict[str, Any], sim_batch.BatchConfig]:
    """The request and fleet config for collecting a job submitted on
    ``image_profile`` with ``job_timeout_s``. Each applies only where the
    request's own ``batch`` names none, so a collecting session may omit them."""
    batch: dict[str, Any] = {"image_profile": image_profile}
    if job_timeout_s is not None:
        batch["job_timeout_s"] = job_timeout_s
    request = {**request, "batch": {**batch, **(request.get("batch") or {})}}
    config = resolve_fleet_config(
        request,
        pdk_variant,
        _par_batch._job_timeout_s(request),
        _par_batch._NO_FALLBACK,
    )
    return request, config


@dataclasses.dataclass(frozen=True)
class SubmittedUnit:
    """One launched single-unit job and what collecting it later needs."""

    config: sim_batch.BatchConfig
    job_id: str
    deck_content_hash: str | None
    unit: dict[str, Any]
    request_dir: str
    repair_deck_hashes: dict[str, str] = dataclasses.field(default_factory=dict)

    @property
    def unit_dir(self) -> str:
        return stage_dir(self.request_dir)


def stage_dir(request_dir: str) -> str:
    """Where a single-unit run's artifacts are installed on this host."""
    return os.path.join(request_dir, ".klt", "place-and-route")


def _failure_error(exc: _par_batch._UnitFailed) -> PlaceAndRouteError:
    return PlaceAndRouteError(
        str(exc), code=exc.code or _par_batch.BATCH_JOB_FAILED_CODE
    )


def submit_single(
    request_path: str,
    request: dict[str, Any],
    corner: str | None,
    *,
    pdk_variant: str | None,
    pdk_root: str | None = None,
    scratch: str,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SubmittedUnit:
    """Upload and launch the whole flow of ``request`` as one fleet job and
    return at once, without polling.

    ``corner`` is the one ``pdk.rebuild_corners`` name when the request has a
    one-element list, else ``None`` (the request's own ``pdk.corner`` or the
    library default applies). ``scratch`` holds the tarball for the upload.
    Request-level problems and every transport failure raise
    :class:`PlaceAndRouteError`; a request-level problem does so before any
    upload.
    """
    request_dir = os.path.dirname(os.path.abspath(request_path))
    _, _, staged, files, timeout_s, config = _par_batch._preflight(
        request, request_dir, pdk_variant, pdk_root
    )
    job_id = _par_batch.new_job_id()
    tarball = os.path.join(scratch, _par_batch.BATCH_TREE_FILENAME)
    _par_batch._build_tarball(files, tarball)
    unit = single_unit_request(staged, corner, request_dir)
    nominal_hash, repair_hashes = unit_deck_hashes(unit, pdk_variant, pdk_root)
    spec = _par_batch.build_job_spec(
        request_name=os.path.basename(request_path),
        unit=unit,
        tarball_path=tarball,
        pdk_variant=pdk_variant,
        timeout_s=timeout_s,
        version_check=config.runner_version_check,
    )
    try:
        sim_batch.submit_job(config, job_id, spec, runner=runner)
        sim_batch.launch_job(config, job_id, runner=runner, sleep=sleep)
    except sim_batch.BatchError as exc:
        raise _failure_error(_par_batch._transport_failure(job_id, exc)) from exc
    return SubmittedUnit(config, job_id, nominal_hash, unit, request_dir, repair_hashes)


def collect_single(
    config: sim_batch.BatchConfig,
    job_id: str,
    *,
    request_dir: str,
    deck_content_hash: str | None,
    repair_deck_hashes: dict[str, str] | None = None,
    unit: dict[str, Any],
    scratch: str,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Poll ``job_id`` to a terminal state, install its artifacts into this
    host's ``.klt/place-and-route/`` and return the runner's single-run report
    (``environment.backend`` and ``environment.remote`` added)."""

    def validate_report(report: dict[str, Any]) -> None:
        _check_deck(report, job_id, deck_content_hash)
        _check_repair_corners(report, job_id, unit, repair_deck_hashes or {})

    try:
        report, remote = _par_batch._finish_unit(
            config,
            job_id,
            os.path.join(scratch, "collected"),
            stage_dir(request_dir),
            runner=runner,
            sleep=sleep,
            validate_report=validate_report,
        )
    except _par_batch._UnitFailed as exc:
        raise _failure_error(exc) from exc
    report.setdefault("environment", {}).update(backend="batch", remote=remote)
    return report


def run_single_batch(
    request_path: str,
    request: dict[str, Any],
    corner: str | None,
    *,
    pdk_variant: str | None,
    pdk_root: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run the whole flow of ``request`` as one fleet job and return the
    runner's single-run report.

    ``corner`` is the one ``pdk.rebuild_corners`` name when the request has a
    one-element list, else ``None`` (the request's own ``pdk.corner`` or the
    library default applies). Request-level problems raise
    :class:`PlaceAndRouteError` before any upload; so does every failure
    after it.
    """
    with tempfile.TemporaryDirectory(prefix="klt-par-batch-") as scratch:
        submitted = submit_single(
            request_path,
            request,
            corner,
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
            scratch=scratch,
            runner=runner,
            sleep=sleep,
        )
        return collect_single(
            submitted.config,
            submitted.job_id,
            request_dir=submitted.request_dir,
            deck_content_hash=submitted.deck_content_hash,
            repair_deck_hashes=submitted.repair_deck_hashes,
            unit=submitted.unit,
            scratch=scratch,
            runner=runner,
            sleep=sleep,
        )


def run_batch(
    request_path: str,
    request: dict[str, Any],
    rebuild_corners: list[str] | None,
    *,
    resume: bool,
    pdk_variant: str | None,
    pdk_root: str | None = None,
    ownership: contextlib.ExitStack,
) -> dict[str, Any]:
    """The ``batch`` branch of ``run_place_and_route``: refuse what the fleet
    cannot honor, then dispatch one job per ``pdk.rebuild_corners`` unit, or
    the whole flow as one job when there is at most one unit."""
    if "dir" in request.get("outputs", {}):
        raise PlaceAndRouteError(
            "request.outputs.dir is not supported with the batch backend "
            "(the fleet copies artifacts back into .klt/place-and-route/)"
        )
    _refuse_search(request)
    if resume:
        raise PlaceAndRouteError(
            "--resume is not supported with the batch backend (the fleet job "
            "runs the whole flow and copies its artifacts back)"
        )
    if rebuild_corners is not None and len(rebuild_corners) > 1:
        return _par_batch.run_rebuild_corners_batch(
            request_path,
            request,
            rebuild_corners,
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
            ownership=ownership,
        )
    return run_single_batch(
        request_path,
        request,
        rebuild_corners[0] if rebuild_corners else None,
        pdk_variant=pdk_variant,
        pdk_root=pdk_root,
    )


__all__ = [
    "SubmittedUnit",
    "collect_single",
    "run_batch",
    "run_single_batch",
    "single_unit_request",
    "stage_dir",
    "submit_single",
    "submitted_config",
]
