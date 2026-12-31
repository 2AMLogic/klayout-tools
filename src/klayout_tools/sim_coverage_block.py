"""The ``klt sim`` report's checked-work ``coverage`` block.

Split out of :mod:`klayout_tools.sim_report_rollup` (issue #11820) to keep
that file under its size ceiling. The block builder, its per-corner helpers,
the two request options that shape it (``capture_only``, issue #3158, and
``summarise_coverage``, issue #11820) and the opt-in summary that keeps a
large Monte Carlo run's block from growing with every sample live here;
:mod:`klayout_tools.sim_report_rollup` keeps the grading and rollup code
that consumes the block.
"""

from __future__ import annotations

import json
from typing import Any, TypedDict

from . import (
    sim_derive,
    sim_derive_rollup,
    sim_probit_sigma,
    sim_supply_relative,
    sim_terminal_voltage,
)
from .coverage import (
    REASON_EMPTY_CORNER_MATRIX,
    REASON_UNRECOGNIZED_LIMIT_KEYS,
    build_check_coverage,
    work_id,
)
from .sim_errors import SimError
from .sim_measurement_grading import (
    _INCONCLUSIVE_STATUS,
    _RECOGNISED_LIMIT_KEYS,
    IMPLAUSIBLE_DIAGNOSTIC_CODE,
    NOT_REACHED_STATUS,
)
from .sim_measurement_results import MARGIN_AMBIGUOUS_DIAGNOSTIC_CODE


def capture_only_requested(
    options: dict[str, Any],
    *,
    want_waveforms: bool,
    measurements_spec: list[dict[str, Any]],
) -> bool:
    """Validate and return ``request.options.capture_only`` (issue #3158).

    Absent means ``False``. ``true`` declares "capture the waveforms, check
    nothing", so it only makes sense for a request that does capture them
    (``options.waveforms`` or ``--plot``) and declares no measurements --
    anything else would turn the flag into a general "suppress exit 4"
    switch for a genuinely unchecked run, so it is a request error.
    """
    value = options.get("capture_only", False)
    if not isinstance(value, bool):
        raise SimError(
            f"request.options.capture_only must be a boolean (got {value!r})"
        )
    if not value:
        return False
    if not want_waveforms:
        raise SimError(
            "request.options.capture_only requires options.waveforms: true "
            "(or --plot): there is nothing to capture otherwise"
        )
    if measurements_spec:
        raise SimError(
            "request.options.capture_only conflicts with a non-empty "
            "`measurements` list: declare measurements to be checked, or "
            "none to capture waveforms only"
        )
    return True


def summarise_coverage_requested(options: dict[str, Any]) -> bool:
    """Validate and return ``request.options.summarise_coverage`` (issue #11820).

    Absent means ``False``. ``true`` folds the report's per-corner checked-work
    rows into one group row per ``(measurement, bound, outcome)`` so a large
    Monte Carlo run's ``coverage`` block stops growing with ``n`` -- see
    ``docs/cli/sim.md``, "Summarised coverage". Any corner request may set it:
    the block is built client-side after the corners are collected, so it
    behaves the same on every backend. Deck-list and command-list requests
    build no per-corner block and never reach this check.
    """
    value = options.get("summarise_coverage", False)
    if not isinstance(value, bool):
        raise SimError(
            f"request.options.summarise_coverage must be a boolean (got {value!r})"
        )
    return value


class _BlockOptions(TypedDict):
    capture_only: bool
    summarise: bool


def block_options(block: dict[str, Any] | None) -> _BlockOptions:
    """The :func:`build_coverage` options an emitted block records, so a
    rebuild from a saved report keeps its intent and form."""
    block = block or {}
    return {
        "capture_only": block.get("capture_only") is True,
        "summarise": "summary" in block,
    }


def _measurement_coverage(
    spec: dict[str, Any], corner: dict[str, Any], corner_index: int
) -> tuple[list[str], list[dict[str, str]], list[dict[str, str]]]:
    """Count actual observations or applied bounds, never corner declarations.

    ``corner_index`` (this corner's position in the report's own ``corners`` list)
    scopes every identity built here -- ``corner_id`` alone is a *display* label (e.g.
    supply voltage rounded to 3 decimals) and distinct corners can legitimately round to
    the same one, which would otherwise collide as the same "unique" work identity and
    make :func:`~klayout_tools.coverage.build_check_coverage` reject two genuinely
    separate checks as a duplicate.
    """
    name = spec["name"]
    identity = work_id("measurement", corner_index, corner["corner_id"], name)
    limits = sim_supply_relative.coverage_bounds(spec.get("limits"))
    measurement: dict[str, Any] = next(
        (m for m in corner.get("measurements", []) if m["name"] == name), {}
    )
    has_value = measurement.get("value") is not None
    # Issue #2493: a measurement graded `_INCONCLUSIVE_STATUS` is a real
    # observation (a value was produced) that the plausibility pre-check
    # deliberately kept out of the `limits` comparison -- distinct from
    # `measured` below, which is specifically "produced a value *and* was
    # actually graded against `limits`". Such an observation still counts
    # for the `/observation` row (something was measured), but never for a
    # `/limit/...` row (that bound was never applied to it).
    #
    # Only the plausibility route reaches this: issue #2492's
    # `options.fail_on_diagnostic` disqualifies the *corner*, leaving each
    # measurement's own `pass`/`fail` (and so its coverage rows) intact --
    # correctly, since coverage answers "was this bound evaluated?", which
    # it was. Whether the evaluated result is trustworthy is what `status`
    # and the top-level `inconclusive` count report, and conflating the two
    # would make a distrusted corner look uncovered instead.
    implausible = measurement.get("status") == _INCONCLUSIVE_STATUS
    measured = has_value and measurement.get("status") in {"pass", "fail"}
    # Issue #3108: an unreached target is an answered question (an
    # observation) but no bound was applied to it, like `implausible`.
    not_reached = measurement.get("status") == NOT_REACHED_STATUS
    checked = []
    skipped = []
    inapplicable = []
    if not limits:
        inapplicable.append(
            {"id": identity + "/limits", "reason": "characterization_without_limits"}
        )
        if measured or implausible or not_reached:
            checked.append(identity + "/observation")
        else:
            skipped.append(
                {"id": identity + "/observation", "reason": "unavailable_measurement"}
            )
    for key, value in limits.items():
        bound_id = work_id("limit", corner_index, corner["corner_id"], name, key)
        if key not in _RECOGNISED_LIMIT_KEYS:
            skipped.append({"id": bound_id, "reason": "unrecognized_limit_key"})
        elif value is None:
            skipped.append({"id": bound_id, "reason": "missing_limit_value"})
        elif implausible:
            # The skip *reason* keeps naming the plausibility violation
            # specifically (not the merged `inconclusive` status), because
            # that is the question a coverage reader is asking: which bound
            # was never applied, and why.
            # Issue #3088: an ambiguous AC band (not a plausibility bound) is
            # the other route here, and its skip names the real cause.
            detail = measurement.get("transfer") or measurement.get("tian") or {}
            reason = (
                MARGIN_AMBIGUOUS_DIAGNOSTIC_CODE
                if detail.get("verdict") == "ambiguous"
                else IMPLAUSIBLE_DIAGNOSTIC_CODE
            )
            skipped.append({"id": bound_id, "reason": reason})
        elif not_reached:
            skipped.append({"id": bound_id, "reason": NOT_REACHED_STATUS})
        elif not measured:
            skipped.append({"id": bound_id, "reason": "unavailable_measurement"})
        else:
            checked.append(bound_id)
    return checked, skipped, inapplicable


def _corner_without_measurements(
    corner: dict[str, Any], corner_index: int, capture_only: bool
) -> tuple[list[str], list[dict[str, Any]]]:
    """Coverage for one corner of a request that declares no measurements.

    A clean simulation counts its requested waveform capture even when a
    terminal-voltage check changes the corner verdict. The check records
    its own coverage separately."""
    corner_work = work_id("corner", corner_index, corner["corner_id"])
    block = corner.get(sim_terminal_voltage.CHECK_KEY)
    if capture_only:
        run_status = corner["status"] if block is None else block["simulation_status"]
        if run_status == "pass":
            return [corner_work + "/waveform_capture"], []
    elif block is not None:
        return [], []  # its own row is this corner's requested work (#12146)
    return [], [{"id": corner_work, "reason": "no_requested_measurements"}]


def _summarise_limits(
    measurements_spec: list[dict[str, Any]],
) -> tuple[int, int, list[dict[str, Any]]]:
    """Count declared limits and collect unrecognised limit keys per measurement.
    Returns ``(limits_declared, measurements_with_limits, unrecognized)``."""
    unrecognized: list[dict[str, Any]] = []
    limits_declared = 0
    measurements_with_limits = 0
    for spec in measurements_spec:
        limits = sim_supply_relative.coverage_bounds(spec.get("limits"))
        if not limits:
            continue
        limits_declared += 1
        unknown = sorted(limits.keys() - _RECOGNISED_LIMIT_KEYS)
        if unknown:
            unrecognized.append({"measurement": spec.get("name"), "keys": unknown})
        if any(limits.get(k) is not None for k in _RECOGNISED_LIMIT_KEYS):
            measurements_with_limits += 1

    return limits_declared, measurements_with_limits, unrecognized


def build_coverage(
    measurements: list[dict[str, Any]],
    corners: list[dict[str, Any]],
    *,
    capture_only: bool = False,
    grid_stats: list[dict[str, Any]] | None = None,
    summarise: bool = False,
) -> dict[str, Any]:
    """Build checked-work coverage from rolled-up measurements and their corners.

    ``capture_only`` (issue #3158) is the request's declared intent to capture waveforms
    with no measurements: each corner that ran clean then counts its capture as the
    checked work, and ``capture_only: true`` is recorded on the block. A corner that did
    not pass stays a skip, so a run failure is never waived.

    ``summarise`` (issue #11820, ``options.summarise_coverage``) folds the per-corner
    work rows into one group row per ``(measurement, bound, outcome)`` before the
    block is built and records the unit totals they stand for under ``summary`` --
    see :func:`_fold_corner_rows`. Grid-wide rows and every field the common
    rollup rule reads are unchanged, so the report's status and exit code are
    exactly those of the unsummarised block.
    """
    limits_declared, measurements_with_limits, unrecognized = _summarise_limits(
        measurements
    )

    grid_stats = grid_stats or []
    checked: list[str] = []
    skipped: list[dict[str, str]] = []
    sim_probit_sigma.coverage(grid_stats, checked, skipped)
    inapplicable = []
    for corner_index, corner in enumerate(corners):
        if not measurements:
            corner_checked, corner_skipped = _corner_without_measurements(
                corner, corner_index, capture_only
            )
            checked.extend(corner_checked)
            skipped.extend(corner_skipped)
        for entry in sim_derive.per_corner_measurements(measurements):
            actual, missing, irrelevant = _measurement_coverage(
                entry, corner, corner_index
            )
            checked.extend(actual)
            skipped.extend(missing)
            inapplicable.extend(irrelevant)
    sim_derive_rollup.attach_coverage(measurements, checked, skipped, inapplicable)
    sim_terminal_voltage.coverage(corners, checked, skipped)
    reasons = []
    if not corners:
        reasons.append(REASON_EMPTY_CORNER_MATRIX)
        skipped.append(
            {"id": "simulation:corner_matrix", "reason": REASON_EMPTY_CORNER_MATRIX}
        )
    if limits_declared and not measurements_with_limits and unrecognized:
        reasons.append(REASON_UNRECOGNIZED_LIMIT_KEYS)
    summary = _fold_corner_rows(checked, skipped, inapplicable) if summarise else None

    block = {
        "corners_simulated": len(corners),
        "measurements_declared": len(measurements) + len(grid_stats),
        "measurements_with_limits": measurements_with_limits + len(grid_stats),
        "unrecognized_limit_keys": unrecognized,
        **build_check_coverage(
            checked=checked,
            skipped=skipped,
            inapplicable=inapplicable,
            nothing_checked_reasons=reasons,
        ),
    }
    if capture_only:
        block["capture_only"] = True
    if summary is not None:
        block["summary"] = summary
    return block


#: Work-id domains whose rows are per corner -- ``domain:[corner_index,
#: corner_id, *rest]`` plus an optional ``/suffix``. Every other identity a sim
#: block lists (a ``derive`` group's, a grid statistic's, the empty matrix's)
#: is already grid-wide and passes through the summary unchanged.
_PER_CORNER_DOMAINS = ("corner", "limit", "measurement")


def _corner_group(raw: str) -> tuple[str, list[Any], str] | None:
    """``(group domain, parts after the corner, suffix)`` of a per-corner work
    id, or ``None`` for a grid-wide one."""
    domain, sep, payload = raw.partition(":")
    if not sep or domain not in _PER_CORNER_DOMAINS:
        return None
    # The array's closing bracket is always the last ``]``: no suffix has one.
    end = payload.rfind("]")
    return domain + "_group", json.loads(payload[: end + 1])[2:], payload[end + 1 :]


def _fold_corner_rows(
    checked: list[str],
    skipped: list[dict[str, Any]],
    inapplicable: list[dict[str, Any]],
) -> dict[str, int]:
    """Replace the per-corner work rows, in place, with their group rows.

    Issue #11820. ``checked`` ids collapse to one identity per group
    (``limit_group:[name, key]``, ``measurement_group:[name]/observation``) and
    each ``skipped``/``inapplicable`` ``(group, reason)`` pair to one record
    whose ``count`` is the number of corners that produced it -- the id ends in
    the reason so two reasons on one group stay distinct identities, as the
    v1 contract requires. The checked group carries no count (the common
    contract does not allow one there), so the totals the groups stand for
    are returned as the ``summary`` sub-block instead. Grid-wide rows are left
    exactly as the unsummarised block has them.
    """
    summary = {
        "checked_units": len(checked),
        "skipped_units": len(skipped),
        "inapplicable_units": len(inapplicable),
    }
    checked[:] = sorted({_group_id(raw) for raw in checked})
    for records in (skipped, inapplicable):
        folded: dict[str, dict[str, Any]] = {}
        for record in records:
            key = _group_id(record["id"], record["reason"])
            if key == record["id"]:
                folded[key] = record
            elif key in folded:
                folded[key]["count"] += 1
            else:
                folded[key] = {**record, "id": key, "count": 1}
        records[:] = list(folded.values())
    return summary


def _group_id(raw: str, reason: str | None = None) -> str:
    """The group identity a per-corner work id folds into, with ``reason``
    appended for a skip record; a grid-wide id is returned unchanged."""
    group = _corner_group(raw)
    if group is None:
        return raw
    domain, rest, suffix = group
    return work_id(domain, *rest, *([reason] if reason else [])) + suffix
