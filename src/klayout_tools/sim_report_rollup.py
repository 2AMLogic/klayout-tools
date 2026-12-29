"""Grade and roll up simulation reports from collected corner results."""

from __future__ import annotations

from typing import Any

from . import (
    sim_corner_extremes,
    sim_derive,
    sim_derive_rollup,
    sim_on_absent,
    sim_population_limits,
    sim_probit_sigma,
    sim_steps,
    sim_supply_relative,
)
from .coverage import (
    REASON_EMPTY_CORNER_MATRIX,
    REASON_UNRECOGNIZED_LIMIT_KEYS,
    build_check_coverage,
    coverage_rollup,
    rollup_status,
    work_id,
)
from .metrics import is_registered
from .sim_measurement_grading import (
    _ABSENT_STATUS,
    _INCONCLUSIVE_STATUS,
    _RECOGNISED_LIMIT_KEYS,
    IMPLAUSIBLE_DIAGNOSTIC_CODE,
    NOT_REACHED_STATUS,
)
from .sim_measurement_results import MARGIN_AMBIGUOUS_DIAGNOSTIC_CODE
from .sim_monte_carlo_rollup import _monte_carlo_rollup

# These registered count metrics supplement the individual report fields.
# Measurement names remain request-defined. See docs/design/metric-namespace.md.
_CORNER_COUNT_METRIC_NAME = "sim__corner__count"
_CORNER_PASSED_COUNT_METRIC_NAME = "sim__corner__passed_count"
_CORNER_FAILED_COUNT_METRIC_NAME = "sim__corner__failed_count"
_CORNER_ERRORED_COUNT_METRIC_NAME = "sim__corner__errored_count"
_CORNER_INCONCLUSIVE_COUNT_METRIC_NAME = "sim__corner__inconclusive_count"

assert is_registered(_CORNER_COUNT_METRIC_NAME)
assert is_registered(_CORNER_PASSED_COUNT_METRIC_NAME)
assert is_registered(_CORNER_FAILED_COUNT_METRIC_NAME)
assert is_registered(_CORNER_ERRORED_COUNT_METRIC_NAME)
assert is_registered(_CORNER_INCONCLUSIVE_COUNT_METRIC_NAME)


def corner_metrics(corner_count: int, graded: dict[str, Any]) -> dict[str, int]:
    """Return registered corner-count metrics from the common grading result."""
    return {
        _CORNER_COUNT_METRIC_NAME: corner_count,
        _CORNER_PASSED_COUNT_METRIC_NAME: graded["passed"],
        _CORNER_FAILED_COUNT_METRIC_NAME: graded["failed"],
        _CORNER_ERRORED_COUNT_METRIC_NAME: graded["errored"],
        _CORNER_INCONCLUSIVE_COUNT_METRIC_NAME: graded["inconclusive"],
    }


def diagnostic_counts(corners: list[dict[str, Any]]) -> dict[str, Any]:
    """Issue #2491 rollup of ``corners[].diagnostics[]`` across the grid.

    Shared by :func:`~klayout_tools.sim.run_sim` and :mod:`klayout_tools.sim_merge`.
    """
    by_code: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    corners_with_diagnostics = 0
    for corner in corners:
        corner_diagnostics = corner["diagnostics"]
        if corner_diagnostics:
            corners_with_diagnostics += 1
        for diag in corner_diagnostics:
            by_code[diag["code"]] = by_code.get(diag["code"], 0) + 1
            by_severity[diag["severity"]] = by_severity.get(diag["severity"], 0) + 1
    return {
        "by_code": by_code,
        "by_severity": by_severity,
        "corners_with_diagnostics": corners_with_diagnostics,
    }


def grade_corners(
    corners: list[dict[str, Any]],
    measurements_rollup: list[dict[str, Any]],
    coverage: dict[str, Any],
) -> dict[str, Any]:
    """The per-corner status counts and the report-level ``status``.

    Shared by :func:`~klayout_tools.sim.run_sim` and :mod:`klayout_tools.sim_merge`.
    A merged report uses the same grading rule as a single request.
    """
    passed = sum(1 for c in corners if c["status"] == "pass")
    failed = sum(1 for c in corners if c["status"] == "fail")
    errored = sum(1 for c in corners if c["status"] == "error")
    # Count distrusted corners separately from report-wide population verdicts.
    inconclusive = sum(1 for c in corners if c["status"] == _INCONCLUSIVE_STATUS)
    # Sigma windows, probit estimates and derived measurements can fail across
    # the grid even when all individual corners pass.
    rollup_statuses = {m["status"] for m in measurements_rollup}
    # Issue #2109: the common rollup rule is the single decision table for
    # real failures/errors, zero/partial/unknown/malformed coverage and full
    # success -- see `docs/coverage-contract.md`'s "The common rollup rule"
    # and this module's own coverage-adapter row in its producer/
    # compatibility table. `failed`/`errored` are this run's own outcome,
    # decided before coverage is consulted at all; coverage is read from the
    # `coverage` block this function already built. `rollup_status` reports
    # `"pass_partial"` (the token #1997 already shipped for `klt power`) for
    # successful checks alongside a nonempty skip list -- e.g. an
    # unrecognised `limits` key beside a recognised one, or a corner with no
    # requested measurements -- rather than the unconditional `"pass"` a
    # nonempty skip list must never be reported as.
    rollup = coverage_rollup(
        {"coverage": coverage},
        failed=bool(failed) or "fail" in rollup_statuses,
        errored=bool(errored) or "error" in rollup_statuses,
    )
    status = rollup_status(rollup, success="pass", failure="fail", errored="error")
    # Issues #2492 + #2493: `inconclusive` outranks every non-`"error"`
    # verdict token (`"fail"`, `"pass"`, `"pass_partial"`, `"not_checked"`).
    # The common rollup rule has no vocabulary for "at least one result
    # cannot be trusted enough to grade", so this is applied here as a
    # final, narrowly-scoped override rather than folded into
    # `coverage_rollup` itself -- `rollup`/`coverage` keep describing what
    # was *covered*, which is a separate question from whether the covered
    # results are trustworthy. `"error"` still wins: a corner that produced
    # no number at all is strictly less information than a number the run
    # declines to trust.
    #
    if status != "error" and (inconclusive or _INCONCLUSIVE_STATUS in rollup_statuses):
        status = _INCONCLUSIVE_STATUS
    return {
        "passed": passed,
        "failed": failed,
        "errored": errored,
        "inconclusive": inconclusive,
        "status": status,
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

    Returns ``(checked, skipped)``. Under ``capture_only`` (issue #3158) a corner that
    ran clean counts its waveform capture as checked work; any other corner is a
    ``no_requested_measurements`` skip."""
    corner_work = work_id("corner", corner_index, corner["corner_id"])
    if capture_only and corner["status"] == "pass":
        return [corner_work + "/waveform_capture"], []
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
) -> dict[str, Any]:
    """Build checked-work coverage from rolled-up measurements and their corners.

    ``capture_only`` (issue #3158) is the request's declared intent to capture waveforms
    with no measurements: each corner that ran clean then counts its capture as the
    checked work, and ``capture_only: true`` is recorded on the block. A corner that did
    not pass stays a skip, so a run failure is never waived.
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
    reasons = []
    if not corners:
        reasons.append(REASON_EMPTY_CORNER_MATRIX)
        skipped.append(
            {"id": "simulation:corner_matrix", "reason": REASON_EMPTY_CORNER_MATRIX}
        )
    if limits_declared and not measurements_with_limits and unrecognized:
        reasons.append(REASON_UNRECOGNIZED_LIMIT_KEYS)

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
    return block


def _aggregate_measurement_status(
    entries: list[tuple[dict[str, Any], dict[str, Any]]],
    opted: bool = False,
) -> str:
    """One measurement's aggregate status across every corner that reported
    it: ``error > inconclusive > fail > pass``.

    On the plausibility route (issue #2493) a measurement carries
    ``inconclusive`` on its own, so the plain ``m["status"]`` scan already
    catches it. On the ``options.fail_on_diagnostic`` route (issue #2492) it
    does not: the disqualification applies to the whole corner, while the
    measurement's own status is still whatever ``limits`` said -- so the
    corner's status is substituted for it here. Without that, a measurement
    whose only data came from distrusted corners would roll up as a confident
    ``pass``, or as a ``fail`` asserting a spec miss the run cannot actually
    vouch for.

    The substitution is deliberately asymmetric: only ``inconclusive`` is
    pulled down from the corner, not ``error``. An errored corner's
    measurements are themselves ``error`` (``_run_corner`` writes that status
    on every measurement it could not extract), so ``error`` already
    propagates through ``m["status"]`` and a second path would be redundant.
    An ``absent`` entry of a measurement that opted into ``on_absent:
    "inconclusive"`` (``opted``, issue #11903) counts as ``inconclusive``; a
    corner inconclusive only because other measurements were absent under that
    opt-in lends its siblings nothing (:func:`sim_on_absent.rollup_pair_status`).
    """
    statuses = {
        sim_on_absent.rollup_pair_status(corner, m, opted=opted)
        for corner, m in entries
    }
    if "error" in statuses:
        return "error"
    if _INCONCLUSIVE_STATUS in statuses:
        return _INCONCLUSIVE_STATUS
    if "fail" in statuses:
        return "fail"
    if statuses == {NOT_REACHED_STATUS}:
        return NOT_REACHED_STATUS
    if statuses == {_ABSENT_STATUS}:
        return _ABSENT_STATUS
    return "pass"


def rollup_measurements(
    measurements_spec: list[dict[str, Any]],
    corners: list[dict[str, Any]],
    monte_carlo: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Per-measurement rollup across all corners: aggregate status and the
    worst-case corner (smallest/most-negative margin; ``None`` margins --
    unextractable values, and plausibility-disqualified ones whose ``limits``
    comparison never ran -- are treated as worst of all).

    Aggregate status follows the same ``error > inconclusive > fail > pass``
    precedence :func:`~klayout_tools.sim._run_corner` applies per corner (issues #2492 +
    #2493) -- see :func:`_aggregate_measurement_status`;
    ``inconclusive`` is unreachable unless the request declared
    ``options.fail_on_diagnostic`` or a plausibility bound.

    ``monte_carlo`` (the validated ``{quantiles, k_sigma}`` statistics config,
    ``None`` when the request declared no ``monte_carlo`` block) additively
    attaches a ``monte_carlo`` statistics block to each entry that had
    sampled corners -- see :func:`_monte_carlo_rollup`. A declared sigma
    window that the sample set violates makes the entry's aggregate
    ``status`` ``"fail"``, exactly as a single corner missing its limits
    does (except when the entry is already ``"error"``/``"inconclusive"``,
    both of which outrank it); without a declared ``k_sigma`` nothing about
    the existing rollup changes.

    A corner graded ``inconclusive`` contributes ``inconclusive`` to the aggregate
    regardless of what its own measurement-vs-``limits`` comparison said -- so one
    distrusted corner masks a concurrent clean ``fail`` at *this* aggregate, exactly as
    one errored corner already does. That is deliberate (the aggregate reports the
    strongest claim about trustworthiness, not the union of every corner's verdict);
    ``corners[]`` and the top-level ``failed``/``inconclusive`` counts retain the
    per-corner detail. ``worst_case`` still scans every corner, distrusted ones
    included: it is a pointer to the corner worth looking at, and hiding the worst
    margin would make an inconclusive rollup harder to debug, not easier.
    """
    rollup: list[dict[str, Any]] = []
    for spec in measurements_spec:
        name = spec["name"]
        entries = sim_corner_extremes.corner_entries(name, corners)

        agg_status = _aggregate_measurement_status(entries, sim_on_absent.opted(spec))

        worst_case = None
        worst_margin = None
        for corner, m in entries:
            if m["status"] == _ABSENT_STATUS:
                continue
            margin = m["margin"]
            sort_key = margin if margin is not None else float("-inf")
            if worst_margin is None or sort_key < worst_margin:
                worst_margin = sort_key
                worst_case = {
                    "corner_id": corner["corner_id"],
                    "value": m["value"],
                    "margin": margin,
                }

        entry: dict[str, Any] = {
            "name": name,
            "unit": spec.get("unit"),
            "limits": spec.get("limits"),
            "status": agg_status,
            "worst_case": worst_case,
            **sim_corner_extremes.corner_extremes(entries),  # issue #5221
            # Additive/optional (issue #2482): `step`/`derived_from` for an
            # `analysis_steps[]` measurement; nothing for any other one.
            **sim_steps.measurement_provenance(spec),
            **sim_derive_rollup.rollup_fields(spec, corners),
        }
        plausible_range = spec.get("plausible_range")
        if plausible_range is not None:
            # Additive/optional (issue #2493): only present when this
            # measurement declared (or inherited from
            # `options.node_voltage_bounds`) a plausibility bound -- echoes
            # the resolved, normalised bound so a caller can see why an
            # entry graded `"inconclusive"` with an `implausible_solution`
            # diagnostic, without re-deriving the default-vs-override
            # resolution itself.
            entry["plausible_range"] = plausible_range
        if spec.get("spec_row") is not None:
            # Additive/optional (issue #3778): the spec row this measurement
            # grades, echoed only when declared so `klt signoff` can derive
            # row coverage from the envelope.
            entry["spec_row"] = spec["spec_row"]

        if monte_carlo is not None:
            mc_stats = _monte_carlo_rollup(
                entries,
                spec,
                monte_carlo["quantiles"],
                monte_carlo["k_sigma"],
            )
            if mc_stats is not None:
                # Additive: the key only exists for a measurement that
                # actually ran under `request.monte_carlo`, so a plain corner
                # matrix keeps today's exact entry shape.
                entry["monte_carlo"] = mc_stats
                # Issue #6967: the declared dispersion bound, graded on the
                # same `by_corner[]` populations (a no-op when undeclared).
                sim_population_limits.grade(entry, mc_stats, spec, monte_carlo)
                window = mc_stats["sigma_window"]
                if monte_carlo.get("window_scope") == "per_corner":
                    # Issue #2960: every corner's own population is graded;
                    # the pooled window is still reported but no longer
                    # gates. A corner without a window (`null`) is skipped.
                    failing_corners = [
                        c["corner_id"]
                        for c in mc_stats["by_corner"]
                        if c["sigma_window"] is not None
                        and c["sigma_window"]["status"] == "fail"
                    ]
                    mc_stats["failing_corners"] = failing_corners
                    window_failed = bool(failing_corners)
                else:
                    window_failed = window is not None and window["status"] == "fail"
                if window_failed:
                    # `error` still outranks a limit violation, per the
                    # response's aggregate precedence -- and so does
                    # `inconclusive` (issues #2492 + #2493), for the same
                    # reason: the window is computed only over this
                    # measurement's *trusted* samples (see
                    # `_monte_carlo_rollup`'s `_stats`), so a measurement
                    # that also had a distrusted sample is still not a clean,
                    # fully-trustworthy `fail` and the window verdict must
                    # not overwrite that stronger claim.
                    if entry["status"] not in ("error", _INCONCLUSIVE_STATUS):
                        entry["status"] = "fail"
                # Issue #11153: last, so a graded window failure stays `fail`.
                sim_population_limits.withhold_ungraded_floor_pass(entry, mc_stats)

        rollup.append(entry)
    return rollup
