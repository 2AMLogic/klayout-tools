"""Verify direct-attach settings absent from individual report rows."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Collection
from itertools import islice, product
from operator import attrgetter
from typing import TYPE_CHECKING, Any

from . import sim_injected, sim_mismatch_scale
from ._digest import sha256_file_required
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
from .sim_batch_pdk import (
    _compare_staged_model_inputs,
    _differing_staged_model_inputs,
)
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

#: A directive naming another staged file, in the stager's quoted spelling.
_STAGED_TARGET_RE = re.compile(
    r'^([ \t]*\.(?:include|inc|lib)\b[^"\n]*")([^"\n]+)(")', re.I | re.M
)
#: Name choices tried per file when the worker holds identical copies.
_RENAMINGS_MAX = 64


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
    else:
        # Expand what the worker ran, exclusions included: the process axis
        # alone can collide where no surviving points do.
        ran = expand_corners(corners, submitted.get("exclude") or [])
        key = _unit_id if "units" in corners else attrgetter("process")
    worker_models = submitted.get("models") or {}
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
) -> dict[str, set[str]]:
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
    pairs += [(models.get(key), job_models.get(key)) for key in ("lib", "param_file")]
    preload, job_preload = (
        (document.get("options") or {}).get("osdi_preload") or []
        for document in (requested, submitted)
    )
    pairs += zip(preload, job_preload, strict=True)
    names: dict[str, set[str]] = {}
    for mine, theirs in pairs:
        if isinstance(mine, str) and isinstance(theirs, str):
            names.setdefault(mine, set()).add(theirs)
    return names


def _respelled(text: str, files: Collection[str], choice: tuple[str, ...]) -> str:
    """``text`` with its includes of ``files`` naming ``choice``, in order."""
    names = iter(choice)
    return _STAGED_TARGET_RE.sub(
        lambda m: m[1] + next(names) + m[3] if m[2] in files else m[0], text
    )


def _held_under_other_names(
    staged: StagedSimJob,
    names: dict[str, set[str]],
    sample: list[dict[str, str | None]],
) -> bool:
    """Whether the worker holds ``staged``'s libraries with only the names of
    their dependencies changed. A dependency's staged name depends on which
    other libraries the job staged, and its includer spells that name. So
    respell each include with a name the worker holds those contents under and
    require the includer's digest, up to each declared input's submitted name."""
    files = {file.staged_name: file for file in staged.model_files}
    captured: dict[str | None, set[str]] = {}
    for entry in sample:
        if name := entry.get("name"):
            captured.setdefault(entry.get("sha256"), set()).add(name)
    held: dict[str, set[str]] = {}

    def holding(name: str) -> set[str]:
        """The worker's names for a file with ``name``'s contents."""
        if name not in held:
            held[name] = set()  # an include cycle proves nothing
            file = files[name]
            text = file.content
            if text is None:
                assert file.local_path is not None
                with open(file.local_path, "rb") as handle:
                    text = handle.read().decode("utf-8", "surrogateescape")
            children = [m[2] for m in _STAGED_TARGET_RE.finditer(text) if m[2] in files]
            choices = product(*(sorted(holding(child)) for child in children))
            for choice in islice(choices, _RENAMINGS_MAX):
                body = _respelled(text, files, choice)
                digest = hashlib.sha256(body.encode("utf-8", "surrogateescape"))
                held[name] |= captured.get(digest.hexdigest(), set())
        return held[name]

    return all(
        theirs <= holding(mine) for mine, theirs in names.items() if mine in files
    )


def _require_param_file(
    job_id: str, points: list[CornerPoint], environment: Any
) -> None:
    """Raise unless an unstaged worker read this request's parameter file byte
    for byte, or neither has one. A receipt or map fingerprints only its path,
    and no row reports it."""
    path = points[0].param_file if points else None
    ran = (
        environment.get("models_param_file_sha256")
        if isinstance(environment, dict)
        else None
    )
    if ran != (None if path is None else sha256_file_required(path)):
        raise BatchError(
            f"job {job_id!r} does not confirm the requested models.param_file",
            code=BATCH_REPORT_INVALID_CODE,
        )


def _staged_inputs_match(
    config: BatchConfig,
    job_id: str,
    staged: StagedSimJob,
    names: dict[str, set[str]],
) -> bool:
    """Whether the worker read the bytes of every file ``staged`` holds. The
    job may hold more, such as the library of an excluded or another unit, and
    so have named a dependency differently."""
    capture = _read_document(
        config, job_id, f"outputs/{BATCH_WORKER_ENVIRONMENT_FILENAME}"
    )
    selected = [
        {"name": name, "sha256": asset.sha256}
        for asset in staged.model_assets
        for name in names.get(asset.name, {asset.name})
    ]
    sample = _bounded_model_inputs(capture)
    closure = _bounded_model_inputs_closure(capture)
    comparison = _compare_staged_model_inputs(
        selected, sample, None, worker_closure=closure
    )
    # The closure digest covers the whole job. A part of it is proven file by
    # file, which the worker's bounded sample limits to the files it lists.
    return (
        comparison["status"] == "match"
        or not _differing_staged_model_inputs(selected, sample or [], require_all=True)
        or _held_under_other_names(staged, names, sample or [])
    )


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
        _require_param_file(job_id, points, environment)
    needs_submitted = (stage_models and bool(points)) or (
        not tied
        and (
            (bool(scaled) and worker_monte_carlo is None)
            or any(p.process is not None or p.mc_injected for p in points)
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
    if staged.model_assets and not _staged_inputs_match(config, job_id, staged, names):
        raise BatchError(
            f"job {job_id!r}'s staged libraries do not match the requested "
            "process selection",
            code=BATCH_REPORT_INVALID_CODE,
        )
