"""Validation and grading for Monte Carlo measurement dispersion bounds."""

from __future__ import annotations

import math
from typing import Any

from ._jsonnum import is_finite_number, is_number
from .sim_errors import SimError, refuse_non_finite


def validate_k_sigma(value: Any, field: str) -> float:
    """Validate a sigma-multiple (``k``) field and return it as a float.

    Shared by ``request.monte_carlo.k_sigma`` (the run-wide default) and
    ``request.measurements[].k_sigma`` (the per-measurement override) so both
    reject the same shapes with the same message style. Zero is allowed --
    ``k=0`` degenerates the limit window to the mean itself, a legitimate
    "is the *typical* part inside the window?" question. A non-finite
    multiple is not (issue #10405): ``nan < 0`` is false, so it used to pass.
    """
    refuse_non_finite(value, field)
    if not is_number(value):
        raise SimError(f"{field} must be a non-negative number (got {value!r})")
    if value < 0:
        raise SimError(f"{field} must be a non-negative number (got {value!r})")
    return float(value)


def without_population_limits(document: dict[str, Any]) -> dict[str, Any]:
    """The worker request ``document`` without ``population_limits`` when it
    carries explicit points (issue #11176).

    Such a document has no ``monte_carlo``, so the worker has no population to
    bound and would refuse the declaration; the client grades it from its own
    request. Covers ``measurements[]`` and
    ``analysis_steps[].measurements[]``. Nothing shared with the caller's
    request is edited: changed lists and entries are copies.
    """
    if "_explicit_points" not in document:
        return document

    def strip(owner: dict[str, Any]) -> dict[str, Any]:
        if not owner.get("measurements"):
            return owner
        specs = [
            {k: v for k, v in spec.items() if k != "population_limits"}
            for spec in owner["measurements"]
        ]
        return {**owner, "measurements": specs}

    stripped = strip(document)
    if document.get("analysis_steps"):
        steps = [strip(step) for step in document["analysis_steps"]]
        stripped = {**stripped, "analysis_steps": steps}
    return stripped


def _validate_non_negative_finite(value: Any, field: str) -> float:
    """``value`` as a finite non-negative ``float``, the shared shape of the
    ``population_limits`` numeric fields (issue #6967)."""
    if not is_finite_number(value) or value < 0:
        raise SimError(f"{field} must be a finite non-negative number (got {value!r})")
    return float(value)


def _validate_bounds(value: dict[str, Any], field: str) -> dict[str, float]:
    """The declared ``min_k_sigma``/``max_k_sigma`` bounds as floats, at
    least one of them and a floor below the ceiling. An explicit ``null``
    reads as undeclared and gets no key."""
    bounds = {
        key: _validate_non_negative_finite(value[key], f"{field}.{key}")
        for key in ("max_k_sigma", "min_k_sigma")
        if value.get(key) is not None
    }
    if not bounds:
        raise SimError(f"{field} requires 'max_k_sigma' and/or 'min_k_sigma'")
    if len(bounds) == 2 and bounds["min_k_sigma"] >= bounds["max_k_sigma"]:
        raise SimError(
            f"{field}.min_k_sigma ({bounds['min_k_sigma']!r}) must be below "
            f"max_k_sigma ({bounds['max_k_sigma']!r})"
        )
    return bounds


def _require_positive_k_sigma(
    field: str, mc_spec: dict[str, Any], measurement_k_sigma: Any
) -> None:
    """Refuse a floor whose resolved ``k`` is 0 (issue #11153): no sample set
    could pass it. The run-wide ``k_sigma`` is validated first, since this
    runs before the ``monte_carlo`` block's own validation."""
    k_sigma = measurement_k_sigma
    if k_sigma is None:
        k_sigma = validate_k_sigma(mc_spec["k_sigma"], "request.monte_carlo.k_sigma")
    if k_sigma == 0:
        raise SimError(
            f"{field}.min_k_sigma needs a k_sigma above 0: with k_sigma 0, "
            "k * sigma is 0 for every sample set, so none could pass"
        )


def _validate_population_limits(
    value: Any,
    field: str,
    mc_spec: Any,
    measurement_k_sigma: Any,
) -> dict[str, Any]:
    """Validate ``request.measurements[].population_limits`` (issue #6967)
    and return it normalised as ``{"max_k_sigma": float,
    "quantization_variance": float | None, "min_k_sigma": float}``, where an
    undeclared bound has no key: the normalised form is what a remote worker
    validates again, and a ceiling-only one must keep its earlier shape.

    One statistic, two optional bounds (at least one): each ``by_corner[]``
    population's ``k * sigma`` dispersion (optionally net of the declared
    quantization variance) must stay at or under ``max_k_sigma`` and strictly
    above ``min_k_sigma`` (issue #11153) -- see
    :func:`_evaluate_population_limits`. Declaring a bound requires
    ``request.monte_carlo`` (there is no sampled population to bound
    without sampling) and a sigma multiple the row can resolve: the
    measurement's own ``k_sigma`` override, else the run-wide
    ``monte_carlo.k_sigma``. A floor also needs that multiple to be above 0.
    """
    if not isinstance(value, dict):
        raise SimError(f"{field} must be an object (got {value!r})")
    unknown = sorted(
        set(value) - {"min_k_sigma", "max_k_sigma", "quantization_variance"}
    )
    if unknown:
        raise SimError(
            f"{field} has unknown key(s) {', '.join(repr(k) for k in unknown)}; "
            "expected 'max_k_sigma' and/or 'min_k_sigma', and optionally "
            "'quantization_variance'"
        )
    bounds = _validate_bounds(value, field)
    quantization_variance = value.get("quantization_variance")
    if quantization_variance is not None:
        quantization_variance = _validate_non_negative_finite(
            quantization_variance, f"{field}.quantization_variance"
        )
    if mc_spec is None:
        raise SimError(
            f"{field} requires request.monte_carlo: there is no sampled "
            "population to bound without Monte Carlo sampling"
        )
    if not isinstance(mc_spec, dict):
        raise SimError("request.monte_carlo must be an object")
    if measurement_k_sigma is None and mc_spec.get("k_sigma") is None:
        raise SimError(
            f"{field} requires a sigma multiple to resolve: declare "
            "measurements[].k_sigma or request.monte_carlo.k_sigma"
        )
    if "min_k_sigma" in bounds:
        _require_positive_k_sigma(field, mc_spec, measurement_k_sigma)
    return {**bounds, "quantization_variance": quantization_variance}


def validate_spec(spec: dict[str, Any], mc_spec: Any) -> None:
    """Validate/normalise ``spec["population_limits"]`` in place (issue
    #6967), so the rollup reads floats; an undeclared bound (or an explicit
    ``null``, the house convention for optional fields) is a no-op."""
    if spec.get("population_limits") is None:
        return
    spec["population_limits"] = _validate_population_limits(
        spec["population_limits"],
        f"request.measurements[{spec['name']!r}].population_limits",
        mc_spec,
        spec.get("k_sigma"),
    )


def _population_corner_score(
    corner: dict[str, Any],
    k_sigma: float | None,
    floor: float | None,
    ceiling: float | None,
    variance: float,
) -> dict[str, Any]:
    """One corner's ``k * sigma_net`` score against the declared bound(s)
    (issue #6967), or an all-``null`` row when the corner has no sigma to
    grade (``stddev is None``, i.e. ``n < 2`` trusted samples) or no ``k`` was
    resolvable -- the same "never grade what was never computed" stance as
    a ``sigma_window: null`` corner.

    ``margin`` is the distance to the nearest declared bound, negative past
    it. A floor is strict, so a ``margin`` of 0 against it is a ``fail``. Only
    a row graded against a floor (issue #11153) carries ``failed_bound``
    (``"min"``, ``"max"`` or ``null``); ``min < max``, so at most one fails.
    """
    stddev = corner["stddev"]
    value = margin = status = failed_bound = None
    if k_sigma is not None and stddev is not None:
        net_variance = max(stddev * stddev - variance, 0.0)
        # `stddev` is a rounded square root, so its square can land a few ULP
        # above an equal `variance`; a floor must not read that as spread.
        if floor is not None and math.isclose(stddev * stddev, variance, rel_tol=1e-12):
            net_variance = 0.0
        value = k_sigma * math.sqrt(net_variance)
        margins = []
        status = "pass"
        if floor is not None:
            margins.append(value - floor)
            if not value > floor:
                status, failed_bound = "fail", "min"
        if ceiling is not None:
            margins.append(ceiling - value)
            if not value <= ceiling:
                status, failed_bound = "fail", "max"
        margin = min(margins)
    row = {
        "corner_id": corner["corner_id"],
        "value": value,
        "margin": margin,
        "status": status,
    }
    if floor is not None:
        row["failed_bound"] = failed_bound
    return row


def _evaluate_population_limits(
    by_corner: list[dict[str, Any]],
    k_sigma: float | None,
    population_limits: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate the per-measurement dispersion bound(s) (issue #6967): whether
    every ``by_corner[]`` population's ``k * sigma`` stays at or under
    ``population_limits.max_k_sigma`` and strictly above ``min_k_sigma``,
    worst corner first.

    ``sigma`` is each corner's own Bessel-corrected sample stddev (computed
    over *trusted* samples only -- see :func:`_monte_carlo_rollup`),
    optionally net of the declared ``quantization_variance``:
    ``sqrt(max(sigma^2 - v, 0))``, a bound on the *process* dispersion
    rather than on the measurement's own quantization noise. The mean plays
    no part, and the pooled population is never graded: it is a union
    across populations, not a distribution anyone sampled (see
    docs/cli/sim.md "Pooled vs. per corner"). The worst corner is the
    graded corner with the smallest margin, a failing one ahead of a passing
    one, first in corner order on ties; ``status``/``margin``/``worst_corner``
    are ``null`` when no corner could be graded. With a floor, ``status`` is
    also ``null`` when nothing failed but some corner could not be graded:
    "every population varied" was not established.
    """
    floor = population_limits.get("min_k_sigma")
    ceiling = population_limits.get("max_k_sigma")
    variance = population_limits.get("quantization_variance")
    floor_field = {} if floor is None else {"min": floor}
    variance_field = {} if variance is None else {"quantization_variance": variance}
    scored = [
        _population_corner_score(
            corner,
            k_sigma,
            floor,
            ceiling,
            variance if variance is not None else 0.0,
        )
        for corner in by_corner
    ]
    gradable = [c for c in scored if c["status"] is not None]
    block: dict[str, Any] = {
        "statistic": "k_sigma",
        "k": k_sigma,
        **floor_field,
        "max": ceiling,
        **variance_field,
        "status": None,
        "margin": None,
        "worst_corner": None,
        "by_corner": scored,
    }
    if not gradable:
        return block
    worst = min(gradable, key=lambda c: (c["status"] != "fail", c["margin"]))
    if worst["status"] == "fail":
        block["status"] = "fail"
    elif floor is None or len(gradable) == len(scored):
        block["status"] = "pass"
    block["margin"] = worst["margin"]
    block["worst_corner"] = worst["corner_id"]
    return block


def grade(
    entry: dict[str, Any],
    mc_stats: dict[str, Any],
    spec: dict[str, Any],
    monte_carlo_stats: dict[str, Any],
) -> None:
    """Attach and enforce the measurement's declared dispersion bound (issue
    #6967) on its ``monte_carlo`` block -- a no-op when the measurement
    declared no ``population_limits``.

    The sigma multiple resolves exactly as the window's does (see
    :func:`_monte_carlo_rollup`): the measurement's own ``k_sigma``
    override, else the run-wide ``monte_carlo.k_sigma``. A population
    ``fail`` makes the entry ``fail`` with the same precedence as a window
    ``fail``: ``error`` and ``inconclusive`` still outrank it, for the same
    reason -- the per-corner sigma is computed over *trusted* samples only,
    so a measurement that also had a distrusted sample is not a clean,
    fully-trustworthy ``fail``.
    """
    population_limits = spec.get("population_limits")
    if population_limits is None:
        return
    override = spec.get("k_sigma")
    k_sigma = monte_carlo_stats["k_sigma"] if override is None else float(override)
    mc_stats["population_limits"] = _evaluate_population_limits(
        mc_stats["by_corner"], k_sigma, population_limits
    )
    if mc_stats["population_limits"]["status"] == "fail" and entry["status"] not in (
        "error",
        "inconclusive",
    ):
        entry["status"] = "fail"


def withhold_ungraded_floor_pass(
    entry: dict[str, Any], mc_stats: dict[str, Any]
) -> None:
    """Turn a ``pass`` into ``inconclusive`` when a declared ``min_k_sigma``
    could not be graded in some corner (issue #11153).

    Apply it after every other grading of ``entry``, so that a failure that
    *was* graded (this floor in another corner, a sigma window) stays
    ``fail``. A ceiling-only bound is left alone.
    """
    block = mc_stats.get("population_limits")
    if block is None or "min" not in block or entry["status"] != "pass":
        return
    if any(c["status"] is None for c in block["by_corner"]):
        entry["status"] = "inconclusive"
