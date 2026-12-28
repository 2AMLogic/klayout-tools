"""Verify the model sections behind a worker's process label on direct attach."""

from __future__ import annotations

import json
from collections.abc import Callable
from operator import attrgetter
from typing import TYPE_CHECKING, Any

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


def _selection(
    point: CornerPoint, default_lib: str | None
) -> list[tuple[str | None, str]]:
    if point.process is None:
        return []
    sections = point.process_sections or [point.process]
    libs = point.process_section_libs or [None] * len(sections)
    return [
        (lib or default_lib, section)
        for lib, section in zip(libs, sections, strict=True)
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
) -> list[list[tuple[str | None, str]]]:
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
    worker_lib = (submitted.get("models") or {}).get("lib")
    selections = {key(p): _selection(p, worker_lib) for p in ran}
    if len(selections) != len(ran):
        raise ValueError("ambiguous submitted process selections")
    return [selections[key(p)] for p in points]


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


def verify_process_selections(
    config: BatchConfig,
    job_id: str,
    request: dict[str, Any],
    netlist_path: str,
    request_dir: str | None,
    batch_netlist: BatchNetlist,
    points: list[CornerPoint],
) -> None:
    """A named process in a report can denote either a single model section or
    a whole bundle. Read the submitted job's selections before grading it."""
    from . import sim_staging

    if not any(p.process is not None for p in points):
        return
    invalid = BatchError(
        f"job {job_id!r}'s submitted request does not identify the requested "
        "process sections",
        code=BATCH_REPORT_INVALID_CODE,
    )
    submitted = _read_document(config, job_id, f"inputs/{BATCH_REQUEST_FILENAME}")
    try:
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
        default_lib = (request.get("models") or {}).get("lib")
        if actual != [_selection(point, default_lib) for point in points]:
            raise invalid
