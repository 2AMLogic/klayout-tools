"""Per-leg `klt sim` evidence projected into the ``klt pex`` report.

Split out of ``pex.py`` (file-size ratchet, #2766): the ``testbenches[].sides``
execution evidence (issues #2872 / #2876) and the ``unfinished[]`` shard-loss
and still-running-job entries (issues #5282 / #10811). Both transport the
``klt sim`` response unchanged.
Also home to the ``delta[]`` row-label fields (:func:`delta_labels`, issue
#5681), kept here so ``pex.py`` does not grow, and to the record a leg's
:class:`~klayout_tools.sim.SimError` leaves in the report (:func:`leg_failure`,
issues #2990 / #10787).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from . import sim_cause
from .pex_async import DEVICE_ONLY_SIDE
from .pex_errors import PexError
from .sim_errors import SimError

# Only keys `klt sim` actually emits in its `environment` (see sim.py's
# `run_sim`): which engine/build ran, and -- for an off-host backend that
# fills it -- the `remote` block carrying the job identity, plus the model
# files the client staged for that job (issue #10713).
SIDE_ENVIRONMENT_KEYS = (
    "engine",
    "engine_version",
    "ngspice_binary",
    "engine_host",
    "client_ngspice_binary",
    "remote",
    "staged_model_inputs",
)


def project_side_evidence(
    sim_report: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Issue #2872 / #2876: the per-side execution evidence of one `klt sim`
    response, transported unchanged (diagnostics are never re-classified or
    filtered here -- `sim.py` owns that vocabulary). ``None`` when that side
    was never simulated. ``produced_value`` is derived from the source
    corner's own measurements (any non-null ``value``), never from
    ``delta[]``. Keyed by ``corner_id`` within its testbench entry."""
    if sim_report is None:
        return None
    environment = sim_report.get("environment") or {}
    corners = []
    for corner in sim_report.get("corners", []):
        corners.append(
            {
                "corner_id": corner["corner_id"],
                "status": corner.get("status"),
                "diagnostics": copy.deepcopy(corner.get("diagnostics") or []),
                "produced_value": any(
                    m.get("value") is not None for m in corner.get("measurements", [])
                ),
            }
        )
    return {
        "environment": {
            key: copy.deepcopy(environment[key])
            for key in SIDE_ENVIRONMENT_KEYS
            if key in environment
        },
        "corners": corners,
    }


def leg_failure(testbench: str, side: str, exc: SimError) -> dict[str, Any]:
    """The ``backend_failure`` record (issue #2990) of a leg's
    :class:`SimError`: ``{testbench, side, message, code}``, ``code`` being
    ``SimError.code`` (``None`` when it has none)."""
    return {
        "testbench": testbench,
        "side": side,
        "message": str(exc),
        "code": exc.code,
    }


def device_only_failure(testbench: str, exc: SimError) -> dict[str, Any]:
    """The ``backend_failure`` record of a device-only leg's
    :class:`SimError` (issue #10787)."""
    return leg_failure(testbench, DEVICE_ONLY_SIDE, exc)


def project_testbench_sides(
    schematic_report: Mapping[str, Any],
    extracted_report: Mapping[str, Any] | None,
    device_only_report: Mapping[str, Any] | None = None,
    *,
    device_only_leg: bool = False,
) -> dict[str, Any]:
    """``sides`` block of one ``testbenches[]`` entry, plus
    ``nothing_simulated_corners``: corner ids where *neither* side produced
    any non-null measurement (an execution failure), as opposed to a
    one-sided failure (a real pex finding). Requires both sides to have run.

    ``device_only_leg`` (issue #10787) adds a ``device_only`` side carrying
    the same evidence, ``None`` when that leg returned no report; without the
    flag the key is absent. The device-only leg never takes part in
    ``nothing_simulated_corners``."""
    schematic = project_side_evidence(schematic_report)
    extracted = project_side_evidence(extracted_report)
    sides: dict[str, Any] = {"schematic": schematic, "extracted": extracted}
    if device_only_leg:
        sides["device_only"] = project_side_evidence(device_only_report)
    nothing: list[str] = []
    if schematic is not None and extracted is not None:
        produced = {c["corner_id"]: c["produced_value"] for c in schematic["corners"]}
        for corner in extracted["corners"]:
            cid = corner["corner_id"]
            if not corner["produced_value"] and not produced.get(cid, False):
                nothing.append(cid)
    return {"sides": sides, "nothing_simulated_corners": nothing}


def _usable_job_id(record: Any) -> str | None:
    """A job record's ``job_id`` when it is a nonempty string, else ``None``."""
    if not isinstance(record, Mapping):
        return None
    job_id = record.get("job_id")
    return job_id if isinstance(job_id, str) and job_id else None


def job_reference(remote: Any) -> dict[str, Any] | None:
    """Issue #9142: the ``remote`` an errored ``delta[]`` row carries -- a
    reference to the blamed leg's job(s), never a copy of its whole
    ``environment.remote`` (that record appears once per leg, at
    ``testbenches[].sides.<side>.environment.remote``). A single job is
    ``{"job_id": ...}``; a sharded ``fleet`` is ``{"job_ids": [...]}`` in fleet
    order with one slot per shard, ``None`` where the shard was lost or reports
    no usable job id. ``None`` when no usable id remains, so the row omits
    the key."""
    if not isinstance(remote, Mapping):
        return None
    if "fleet" in remote:
        fleet = remote["fleet"]
        if not isinstance(fleet, list):
            return None
        job_ids = [_usable_job_id(shard) for shard in fleet]
        return {"job_ids": job_ids} if any(i is not None for i in job_ids) else None
    job_id = _usable_job_id(remote)
    return None if job_id is None else {"job_id": job_id}


#: Diagnostic codes that put a corner in an ``unfinished[]`` entry's
#: ``corner_ids``: a shard that was lost or never dispatched (issue #5282),
#: or a batch job that may still be running (issue #10811) -- the poll gave
#: up (``batch_poll_timeout``) or a Spot interruption left it unobserved
#: (``batch_job_interrupted``) -- for which `klt sim` returns error corners
#: instead of raising. The terminal ``batch_job_failed`` / ``batch_job_timeout``,
#: which ``sim_batch_resume.UNRUN_BATCH_CODES`` counts with these, are
#: deliberately not here: that work is gone and nothing is left to collect.
UNFINISHED_CORNER_CODES = frozenset(
    {
        "lost_shard",
        "batch_launch_credentials",
        "batch_poll_timeout",
        "batch_job_interrupted",
    }
)


def unfinished_leg(
    testbench: str, side: str, sim_report: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """One ``unfinished[]`` entry for a sim leg whose work can be collected
    again: lost shards, credential failures, corners whose batch job may
    still be running (issue #10811), or shards listed in
    ``environment.remote.unfinished_shards``. ``corner_ids`` names exactly
    the affected corners; the ``resumable`` / ``shard_map`` /
    ``unfinished_shards`` data comes from `klt sim`'s own environment,
    transported unchanged. A single-job leg with no retained state reports
    ``false`` / ``null`` although its job id, in
    ``testbenches[].sides.<side>.environment.remote`` (``<side>`` spelled
    ``device_only`` there), can still be collected with ``klt sim --attach``;
    under ``--resume`` its ``shard_map`` is a ``checkpoint.json``, which only
    ``--resume`` reads."""
    if sim_report is None:
        return None
    environment = sim_report.get("environment") or {}
    remote = environment.get("remote") or {}

    def _find(key: str) -> Any:
        return remote.get(key, environment.get(key))

    unfinished = [
        corner["corner_id"]
        for corner in sim_report.get("corners", [])
        if any(
            d.get("code") in UNFINISHED_CORNER_CODES
            for d in corner.get("diagnostics") or []
        )
    ]
    shards = copy.deepcopy(_find("unfinished_shards") or [])
    if not unfinished and not shards:
        return None
    return {
        "testbench": testbench,
        "side": side,
        "corner_ids": unfinished,
        "unfinished_shards": shards,
        "resumable": bool(_find("resumable")),
        "shard_map": _find("shard_map"),
    }


def unfinished_legs(
    testbench: str,
    schematic_report: Mapping[str, Any] | None,
    extracted_report: Mapping[str, Any] | None,
    device_only_report: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """``unfinished[]`` entries (schematic leg first, device-only last, issue
    #10787) for one testbench."""
    legs: tuple[tuple[str, Mapping[str, Any] | None], ...] = (
        ("schematic", schematic_report),
        ("extracted", extracted_report),
    )
    if device_only_report is not None:
        legs += ((DEVICE_ONLY_SIDE, device_only_report),)
    entries = (unfinished_leg(testbench, side, report) for side, report in legs)
    return [entry for entry in entries if entry is not None]


def delta_labels(
    testbench: str | None, spec_row_prefix: str | None, name: str
) -> dict[str, Any]:
    """Issue #5681: the identity fields every ``delta[]`` row leads with.

    ``spec_row`` is the display label -- ``<stem>.<name>`` only when the run
    had several testbenches (``spec_row_prefix`` set), else the bare name -- so
    it depends on invocation shape. ``testbench`` (the request's filename
    stem; ``None`` in ``--measure-command`` mode, which has no testbench file)
    and ``measurement`` (the bare ``measurements[].name``) do not, so
    ``(testbench, measurement)`` is a stable key for a row.
    """
    return {
        "spec_row": name if spec_row_prefix is None else f"{spec_row_prefix}.{name}",
        "testbench": testbench,
        "measurement": name,
    }


def _selected_probes(group: dict[str, Any], prefix: str, *, omit: bool) -> list[str]:
    specs = group.get("measurements")
    if not isinstance(specs, list):
        return []  # sim validates the container itself
    selected = []
    portable = []
    for index, spec in enumerate(specs):
        if not isinstance(spec, dict) or "sides" not in spec:
            portable.append(spec)
            continue
        name = spec.get("name")
        if spec["sides"] != "schematic" or not isinstance(name, str) or not name:
            raise PexError(
                f"measurement {name!r} (measurements[{index}].sides) needs a "
                "name and the side selection 'schematic'"
            )
        if spec.get("intermediate"):
            raise PexError(
                f"measurement {name!r} (measurements[{index}]) is 'intermediate' "
                "(never reported or graded), so it cannot declare 'sides'"
            )
        selected.append(prefix + name)
    if omit and len(portable) != len(specs):
        group["measurements"] = portable
    return selected


def schematic_probes(request: dict[str, Any], *, omit: bool = False) -> tuple[str, ...]:
    """List schematic probes and optionally remove them from a leg request copy."""
    selected = []
    steps = request.get("analysis_steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                selected.extend(
                    _selected_probes(step, f"{step.get('name')}.", omit=omit)
                )
    selected.extend(_selected_probes(request, "", omit=omit))
    return tuple(selected)


def schematic_probe_rows(
    names: tuple[str, ...],
    schematic: dict[str, Any],
    extracted: dict[str, Any] | None,
    *,
    testbench: str,
    prefix: str | None,
    device_only_leg: bool,
) -> list[dict[str, Any]]:
    """Record the requested schematic observation without grading an extracted value."""
    from .pex import _device_only_fields, _index_corner_measurements, _side_error

    if not names:
        return []
    by_corner = _index_corner_measurements(schematic)
    corners = dict.fromkeys(
        [*by_corner, *(c["corner_id"] for c in (extracted or {}).get("corners", []))]
    )
    rows = []
    for corner_id in corners:
        for name in names:
            measurement = by_corner.get(corner_id, {}).get(name)
            status = measurement["status"] if measurement else "error"
            value = measurement["value"] if measurement else None
            row = {
                **delta_labels(testbench, prefix, name),
                "corner_id": corner_id,
                "schematic_value": value,
                "schematic_status": status,
                "extracted_value": None,
                "extracted_status": "skipped",
                "delta_pct": None,
                "status": "error" if status == "error" else "skipped",
            }
            if status == "error":
                row["error"] = _side_error(
                    "schematic", schematic, corner_id, measurement=measurement
                )
            if device_only_leg:
                row.update(
                    _device_only_fields(value, None, None), device_only_status="skipped"
                )
            rows.append(row)
    return rows


def explaining_diagnostic(
    diagnostics: Sequence[Mapping[str, Any]],
    measurement: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Choose this row’s diagnostic, preserving the first error on a solver abort."""
    errors = [d for d in diagnostics if d.get("severity") == "error"]
    if any(
        d.get("code") not in ("measurement", "singular_matrix", "nonconvergence")
        for d in errors
    ):
        return errors[0]

    # An optional value missing on just one side is a PEX error. Its own
    # klt sim diagnostic is informational, even beside a required window miss.
    if measurement is not None and measurement.get("status") == "absent":
        prefix = f"optional measurement '{measurement['name']}' "
        for diagnostic in diagnostics:
            if diagnostic.get("code") == "measurement_absent" and str(
                diagnostic.get("message") or ""
            ).startswith(prefix):
                return diagnostic
    if not errors:
        return diagnostics[0] if diagnostics else None

    # An engine-confirmed window miss can explain a missing value beside
    # recovered stepping narration. Each .meas card has its own diagnostic.
    measurements = [d for d in errors if d.get("code") == "measurement"]
    window_miss = next(
        (
            d
            for d in measurements
            if sim_cause.reports_window_miss(str(d.get("message") or ""))
        ),
        None,
    )
    if window_miss is None:
        return errors[0]
    if measurement is not None and measurement.get("name"):
        prefix = f"measurement '{measurement['name']}' "
        for diagnostic in measurements:
            if str(diagnostic.get("message") or "").startswith(prefix):
                return diagnostic
    return window_miss
