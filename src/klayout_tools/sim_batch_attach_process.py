"""Verify direct-attach settings absent from individual report rows."""

from __future__ import annotations

import json
from collections.abc import Callable
from operator import attrgetter
from typing import TYPE_CHECKING, Any

from . import sim_injected, sim_mismatch_scale
from ._jsonnum import is_finite_number
from .sim_batch_attach_inputs import (
    param_file_selection,
    pdk_context,
    reads_unreported_inputs,
    require_param_file,
    require_runner_preloads,
)
from .sim_batch_attach_models import staged_inputs_match
from .sim_batch_contract import (
    BATCH_NETLIST_FILENAME,
    BATCH_REQUEST_FILENAME,
    BatchError,
)
from .sim_batch_contract_worker import BATCH_WORKER_ENVIRONMENT_FILENAME
from .sim_batch_failure import BATCH_REPORT_INVALID_CODE
from .sim_corner_point import CornerPoint
from .sim_corners import (
    _corner_points_from_wire,
    _corner_points_to_wire,
    expand_corners,
)
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_batch_netlist import BatchNetlist


#: One model section: the PDK it resolves under, its library and its name.
_Section = tuple[tuple[str | None, str | None] | None, str | None, str]


def _selection(point: CornerPoint, models: dict[str, Any]) -> list[_Section]:
    if point.process is None:
        return []
    sections = point.process_sections or [point.process]
    libs = point.process_section_libs or [None] * len(sections)
    return [
        (pdk_context(ref, models), ref, section)
        for lib, section in zip(libs, sections, strict=True)
        for ref in [lib or models.get("lib")]
    ]


def _unit_id(point: CornerPoint) -> str:
    # A corners.units record is the base point for all of its samples.
    return (
        point.corner_id.rsplit("/mc", 1)[0]
        if point.sample_index is not None
        else point.corner_id
    )


def _selections(
    submitted: dict[str, Any], points: list[CornerPoint]
) -> list[list[_Section]]:
    """Index per-unit selections where the wire allows them. A crossed process
    axis selects the same sections at every voltage, temperature and sample."""
    corners = submitted.get("corners", {})
    key: Callable[[CornerPoint], str | None]
    if "_explicit_points" in submitted:
        ran = _corner_points_from_wire(submitted["_explicit_points"])
        key = attrgetter("corner_id")
    else:
        # Expand what the worker ran, exclusions included: the process axis
        # alone can collide where no surviving points do.
        ran = expand_corners(corners, submitted.get("exclude") or [])
        key = _unit_id if "units" in corners else attrgetter("process")
    from .sim import _model_resolution_models

    worker_models = _model_resolution_models(submitted, submitted.get("models") or {})
    selections: dict[str | None, list[_Section]] = {}
    for point in ran:
        chosen = _selection(point, worker_models)
        if selections.setdefault(key(point), chosen) != chosen:
            raise ValueError("ambiguous submitted process selections")
    return [selections[key(p)] for p in points]


def _applied_scale(point: CornerPoint) -> float | None:
    """The ``mc_inj_scale`` the point's deck sets; ``None`` with no injection."""
    return point.mc_injected[0]["scale"] if point.mc_injected else None


def _require_requested_scales(
    submitted: dict[str, Any], points: list[CornerPoint]
) -> None:
    """Raise unless the job's decks set the requested injection scale. A row
    records only ``scale * sigma * z``, which different scales can share."""
    injected = [p for p in points if p.mc_injected]
    if not injected:
        return
    if "_explicit_points" in submitted:
        ran = {
            p.corner_id: _applied_scale(p)
            for p in _corner_points_from_wire(submitted["_explicit_points"])
        }
    else:
        _, scale = sim_injected.validate(submitted["monte_carlo"])
        ran = {p.corner_id: scale for p in injected}
    if any(ran[p.corner_id] != _applied_scale(p) for p in injected):
        raise ValueError("the submitted decks set another injection scale")


def _require_mismatch_cards(
    job_id: str,
    points: list[CornerPoint],
    worker_monte_carlo: Any,
    submitted: dict[str, Any] | None,
) -> None:
    """Compare the parameter names and values the deck writer uses."""
    if not points or (worker_monte_carlo is None and submitted is None):
        return
    invalid = BatchError(
        f"job {job_id!r} does not confirm the requested mismatch parameter assignments",
        code=BATCH_REPORT_INVALID_CODE,
    )
    try:
        if worker_monte_carlo is None:
            # Workers given explicit points do not emit an environment.monte_carlo
            # block. The submitted points carry the resolved cards themselves.
            assert submitted is not None
            ran = _corner_points_from_wire(submitted["_explicit_points"])
            seeds = {point.corner_id: point.mc_seed for point in ran}
            if len(seeds) != len(ran):
                raise ValueError("duplicate submitted corner IDs")
        else:
            seeds = dict.fromkeys(
                (point.corner_id for point in points), worker_monte_carlo
            )
        for point in points:
            actual = sim_mismatch_scale.seed_cards(seeds[point.corner_id])
            if actual != sim_mismatch_scale.seed_cards(point.mc_seed) or not all(
                is_finite_number(value) for _, value in actual
            ):
                raise ValueError("the worker set different mismatch parameters")
    except (AttributeError, KeyError, TypeError, ValueError, SimError) as exc:
        raise invalid from exc


def _read_document(config: BatchConfig, job_id: str, key: str) -> dict[str, Any]:
    from .sim_batch_read import read_job_object

    body = read_job_object(config, job_id, key, "-").stdout
    try:
        document = json.loads(body)
        if not isinstance(document, dict):
            raise ValueError("expected a JSON object")
    except ValueError as exc:
        raise BatchError(
            f"job {job_id!r} has unusable {key}: {exc}", code=BATCH_REPORT_INVALID_CODE
        ) from exc
    return document


def _staged_names(
    requested: dict[str, Any],
    submitted: dict[str, Any],
    ran: list[list[_Section]],
    points: list[CornerPoint],
) -> set[tuple[str, str]]:
    """The name(s) the job gave each declared input of ``requested``. Flat
    staging can name one file differently in two submissions, so declared
    inputs are paired by the unit and field that names them."""
    pairs: list[tuple[Any, Any]] = []
    for mine, theirs in zip(_selections(requested, points), ran, strict=True):
        # Everything but the library's name, including whether there is one.
        if [(c, ref is None, s) for c, ref, s in mine] != [
            (c, ref is None, s) for c, ref, s in theirs
        ]:
            raise ValueError("the job was sent other process sections")
        pairs += [(a[1], b[1]) for a, b in zip(mine, theirs, strict=True)]
    # Run-wide inputs apply to every unit, so the job must have had the same.
    models, job_models = requested.get("models") or {}, submitted.get("models") or {}
    if (models.get("param_file") is None) is not (job_models.get("param_file") is None):
        raise ValueError("the job was sent another models.param_file")
    pairs.append((models.get("param_file"), job_models.get("param_file")))
    # The effective section pairs above also cover a models.lib fallback
    # spelled as an explicit section library in the other request.
    if job_models.get("lib") is not None:
        pairs.append((models.get("lib"), job_models["lib"]))
    preload, job_preload = (
        (document.get("options") or {}).get("osdi_preload") or []
        for document in (requested, submitted)
    )
    pairs += zip(preload, job_preload, strict=True)
    names: set[tuple[str, str]] = set()
    for mine, theirs in pairs:
        if isinstance(mine, str):
            if not isinstance(theirs, str):
                raise ValueError("the job was missing a declared model input")
            names.add((mine, theirs))
    return names


def verify_unit_evidence(
    config: BatchConfig,
    job_id: str,
    request: dict[str, Any],
    netlist_path: str,
    request_dir: str | None,
    batch_netlist: BatchNetlist,
    points: list[CornerPoint],
    environment: Any,
    *,
    tied: bool = False,
) -> None:
    """Check the worker's mismatch assignments and any settings that need the
    submitted request as evidence before grading. Model files are checked on a
    ``tied`` attach too: a receipt or map fingerprints the request, not the
    bytes its paths held when the job was submitted."""
    scaled = [
        point for point in points if point.mc_seed and "mismatch_scale" in point.mc_seed
    ]
    worker_monte_carlo = (
        environment.get("monte_carlo") if isinstance(environment, dict) else None
    )
    from . import sim_staging

    stage_models = sim_staging.stage_model_inputs_requested(request)
    if not stage_models:
        require_param_file(job_id, points, environment)
    needs_submitted = (stage_models and bool(points)) or (
        not tied
        and (
            (bool(scaled) and worker_monte_carlo is None)
            or any(p.process is not None or p.mc_injected for p in points)
            or bool(points and reads_unreported_inputs(request))
        )
    )
    submitted = (
        _read_document(config, job_id, f"inputs/{BATCH_REQUEST_FILENAME}")
        if needs_submitted
        else None
    )
    _require_mismatch_cards(
        job_id, scaled, worker_monte_carlo, None if tied else submitted
    )
    if submitted is not None:
        _verify_submitted_selections(
            config,
            job_id,
            request,
            netlist_path,
            request_dir,
            batch_netlist,
            points,
            submitted,
            tied=tied,
        )


def _verify_submitted_selections(
    config: BatchConfig,
    job_id: str,
    request: dict[str, Any],
    netlist_path: str,
    request_dir: str | None,
    batch_netlist: BatchNetlist,
    points: list[CornerPoint],
    submitted: dict[str, Any],
    *,
    tied: bool,
) -> None:
    from . import sim_staging

    invalid = BatchError(
        f"job {job_id!r}'s submitted request does not identify the requested "
        "process sections and injection scale",
        code=BATCH_REPORT_INVALID_CODE,
    )
    stage_models = sim_staging.stage_model_inputs_requested(request)
    unreadable = (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        SimError,
    )
    require_runner_preloads(job_id, request, request_dir, submitted)
    if not stage_models and param_file_selection(submitted) != (
        param_file_selection(request)
    ):
        raise BatchError(
            f"job {job_id!r} was sent another models.param_file",
            code=BATCH_REPORT_INVALID_CODE,
        )
    try:
        if not tied:
            _require_requested_scales(submitted, points)
        if not stage_models and not any(p.process is not None for p in points):
            return
        actual = _selections(submitted, points)
    except unreadable as exc:
        raise invalid from exc
    if submitted.get(sim_staging.STAGED_MODEL_INPUTS_FIELD, False) is not stage_models:
        raise invalid
    if not stage_models:
        models = request.get("models") or {}
        if actual != [_selection(point, models) for point in points]:
            raise invalid
        return
    # Stage only what these units use: the job may also hold the libraries of
    # excluded or other units, which decide nothing about these rows.
    wire = {key: value for key, value in request.items() if key != "corners"}
    wire["_explicit_points"] = _corner_points_to_wire(points)
    staged = sim_staging.stage_sim_job(
        wire,
        netlist_path,
        request_dir=request_dir,
        backend="batch",
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        reserved_names=(BATCH_REQUEST_FILENAME,),
        captured_netlist=batch_netlist.staged,
    )
    try:
        names = _staged_names(staged.request, submitted, actual, points)
    except unreadable as exc:
        raise invalid from exc
    if staged.model_assets and not staged_inputs_match(
        config,
        job_id,
        staged,
        names,
        _read_document(config, job_id, f"outputs/{BATCH_WORKER_ENVIRONMENT_FILENAME}"),
    ):
        raise BatchError(
            f"job {job_id!r}'s staged libraries do not match the requested "
            "process selection",
            code=BATCH_REPORT_INVALID_CODE,
        )
