"""Verify direct-attach settings absent from individual report rows."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from operator import attrgetter
from typing import TYPE_CHECKING, Any

from . import sim_injected, sim_mismatch_scale
from ._jsonnum import is_finite_number
from .sim_batch_contract import (
    BATCH_NETLIST_FILENAME,
    BATCH_REQUEST_FILENAME,
    BatchError,
)
from .sim_batch_contract_worker import (
    BATCH_WORKER_ENVIRONMENT_FILENAME,
    _bounded_model_inputs,
    _bounded_model_inputs_closure,
)
from .sim_batch_failure import BATCH_REPORT_INVALID_CODE
from .sim_batch_pdk import _compare_staged_model_inputs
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
    from .sim_staging import StagedSimJob


#: One model section: the PDK it resolves under, its library and its name.
_Section = tuple[tuple[str | None, str | None] | None, str | None, str]


def _pdk_context(
    lib: str | None, models: dict[str, Any]
) -> tuple[str | None, str | None] | None:
    """What a PDK-relative ``lib`` resolves under (see
    :func:`sim_model_paths.resolve_lib_ref`): the declared variant, else the
    declared root. ``None`` when the reference does not depend on a PDK."""
    variant, root = models.get("pdk"), models.get("pdk_root")
    if lib is None or os.path.isabs(lib) or (variant is None and root is None):
        return None
    return (variant, root if variant is None else None)


def _selection(point: CornerPoint, models: dict[str, Any]) -> list[_Section]:
    if point.process is None:
        return []
    sections = point.process_sections or [point.process]
    libs = point.process_section_libs or [None] * len(sections)
    return [
        (_pdk_context(ref, models), ref, section)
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
    elif "units" in corners:
        ran = expand_corners(corners, [])
        key = _unit_id
    else:
        ran = expand_corners({"process": corners.get("process")}, [])
        key = attrgetter("process")
    worker_models = submitted.get("models") or {}
    selections = {key(p): _selection(p, worker_models) for p in ran}
    if len(selections) != len(ran):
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


def _staged_inputs_match(
    config: BatchConfig, job_id: str, staged: StagedSimJob
) -> bool:
    # Flat staging can give distinct source libraries the same job-relative
    # name across two submissions. Use the worker's file digests in that namespace.
    capture = _read_document(
        config, job_id, f"outputs/{BATCH_WORKER_ENVIRONMENT_FILENAME}"
    )
    comparison = _compare_staged_model_inputs(
        [asset.to_json() for asset in staged.model_assets],
        _bounded_model_inputs(capture),
        None,
        worker_closure=_bounded_model_inputs_closure(capture),
    )
    return comparison["status"] == "match"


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
    submitted request as evidence before grading."""
    scaled = [
        point for point in points if point.mc_seed and "mismatch_scale" in point.mc_seed
    ]
    worker_monte_carlo = (
        environment.get("monte_carlo") if isinstance(environment, dict) else None
    )
    needs_submitted = not tied and (
        (bool(scaled) and worker_monte_carlo is None)
        or any(p.process is not None or p.mc_injected for p in points)
    )
    submitted = (
        _read_document(config, job_id, f"inputs/{BATCH_REQUEST_FILENAME}")
        if needs_submitted
        else None
    )
    _require_mismatch_cards(job_id, scaled, worker_monte_carlo, submitted)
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
) -> None:
    from . import sim_staging

    invalid = BatchError(
        f"job {job_id!r}'s submitted request does not identify the requested "
        "process sections and injection scale",
        code=BATCH_REPORT_INVALID_CODE,
    )
    try:
        _require_requested_scales(submitted, points)
        if not any(p.process is not None for p in points):
            return
        actual = _selections(submitted, points)
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        SimError,
    ) as exc:
        raise invalid from exc
    stage_models = sim_staging.stage_model_inputs_requested(request)
    if submitted.get(sim_staging.STAGED_MODEL_INPUTS_FIELD, False) is not stage_models:
        raise invalid
    if stage_models:
        # Reproduce the submitted namespace: an axis request stages even its
        # excluded model libraries, while a shard stages only its own points.
        wire = dict(request)
        if "_explicit_points" in submitted:
            wire.pop("corners", None)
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
        if actual != _selections(staged.request, points):
            raise invalid
        if staged.model_assets and not _staged_inputs_match(config, job_id, staged):
            raise BatchError(
                f"job {job_id!r}'s staged libraries do not match the requested "
                "process selection",
                code=BATCH_REPORT_INVALID_CODE,
            )
    else:
        models = request.get("models") or {}
        if actual != [_selection(point, models) for point in points]:
            raise invalid
