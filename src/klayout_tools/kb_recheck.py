"""Re-run testbenches for the opt-in knowledge-base measurement check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .sim_errors import SimError

#: Relative tolerance :func:`recheck_measured_errors` allows between a
#: recorded ``measured.figures[].value`` and the closest value a fresh
#: `klt sim` run of its ``testbench`` produces, per issue #1726's "a fixed
#: relative tolerance, e.g. 1%, is a reasonable starting point". Exact
#: floating-point equality is not the bar: re-running ngspice on a different
#: machine/version can perturb the last few significant digits without the
#: underlying circuit having drifted at all.
_RECHECK_RELATIVE_TOLERANCE = 0.01


def _sim_candidate_values(report: dict[str, Any]) -> set[float]:
    """Every numeric value a fresh :func:`~klayout_tools.sim.run_sim` report
    could plausibly correspond to a recorded ``measured.figures[].value``.

    A KB figure's recorded value is not necessarily *the* raw value of a
    same-named measurement -- e.g. ``vref_min_v``/``vref_max_v`` are the
    min/max of one measurement's value across a corner sweep, and a
    ``freq_hz`` figure alongside a ``period_s`` one is its reciprocal, not a
    distinct measurement (see ``kb/entries/rc-relaxation-oscillator.json`` /
    ``sky130-bandgap-reference.json`` for real examples of both). Rather than
    require a schema change linking each figure to the exact
    measurement/aggregation that produced it, the candidate pool is every
    individual per-corner measurement value, every measurement's rolled-up
    ``worst_case.value``, and the reciprocal of each of those (covering the
    period/frequency duality) -- a figure "matches" this run when its
    recorded value is within tolerance of *any* candidate.
    """
    values: set[float] = set()
    for corner in report.get("corners") or []:
        for measurement in corner.get("measurements") or []:
            value = measurement.get("value")
            if value is not None:
                values.add(float(value))
    for measurement in report.get("measurements") or []:
        worst_case = measurement.get("worst_case")
        if worst_case is not None and worst_case.get("value") is not None:
            values.add(float(worst_case["value"]))
    values |= {1.0 / value for value in values if value != 0.0}
    return values


def _sim_error_diagnostics(report: dict[str, Any], *, limit: int = 3) -> str:
    """A short, human-readable summary of why a fresh
    :func:`~klayout_tools.sim.run_sim` report carries no usable values --
    the ``severity == "error"`` diagnostics its corners recorded, as
    ``"<code>: <message>"``, at most ``limit`` of them.

    ``run_sim`` does not raise for a corner that times out or whose
    ``.meas`` statements produce nothing: it returns a report with
    ``status == "error"`` and the reason in ``corners[].diagnostics``. Without
    surfacing that reason, a nightly ``--recheck-measured`` failure reads only
    as "no values to compare against", which is true but not actionable -- the
    operator still has to re-run the testbench by hand to learn that (say) the
    request's own ``options.timeout_s`` is smaller than the analysis takes on
    the runner.
    """
    messages: list[str] = []
    for corner in report.get("corners") or []:
        for diagnostic in corner.get("diagnostics") or []:
            if diagnostic.get("severity") != "error":
                continue
            code = diagnostic.get("code", "error")
            message = diagnostic.get("message", "")
            entry = f"{code}: {message}" if message else str(code)
            if entry not in messages:
                messages.append(entry)
    if not messages:
        return ""
    shown = messages[:limit]
    suffix = (
        f" (+{len(messages) - len(shown)} more)" if len(messages) > len(shown) else ""
    )
    return "; ".join(shown) + suffix


def _closest_relative_diff(value: float, candidates: set[float]) -> float | None:
    """The smallest relative difference between ``value`` and any of
    ``candidates``, or ``None`` when ``candidates`` is empty (nothing to
    compare against)."""
    if not candidates:
        return None
    if value == 0.0:
        return min(abs(candidate) for candidate in candidates)
    return min(abs(candidate - value) / abs(value) for candidate in candidates)


def recheck_measured_errors(
    entry: dict[str, Any],
    repo_root: Path,
    *,
    tolerance: float = _RECHECK_RELATIVE_TOLERANCE,
    sim_cache: dict[str, dict[str, Any] | SimError] | None = None,
) -> list[str]:
    """Re-run every distinct ``measured.figures[].testbench`` referenced by
    ``entry`` via :func:`~klayout_tools.sim.run_sim` and flag any figure
    whose recorded ``value`` no longer matches the fresh run within
    ``tolerance`` (see :func:`_sim_candidate_values` for what "matches"
    means) -- the ``--recheck-measured`` extension of ``klt kb validate``
    (issue #1726), which otherwise only checks that the ``testbench`` path
    exists (:func:`~klayout_tools.kb._measured_errors`).

    A figure whose ``testbench`` is missing, absolute, or escapes the repo is
    skipped here because the path check already reports it as an error.
    ``sim_cache`` -- keyed by testbench path across the whole ``validate_entries`` run
    when passed in -- avoids re-running the same testbench once per figure
    (e.g. ``period_s``/``freq_hz`` sharing one testbench) or once per entry
    when more than one entry happens to reference the same testbench.
    """
    if sim_cache is None:
        sim_cache = {}

    errors: list[str] = []
    measured = entry.get("measured") or {}
    for index, figure in enumerate(measured.get("figures") or []):
        rel_path = figure.get("testbench")
        if not rel_path:
            continue
        path = Path(rel_path)
        abs_path = repo_root / path
        if path.is_absolute() or ".." in path.parts or not abs_path.is_file():
            continue
        label = f"measured/figures/{index}/{figure.get('name', '?')}"
        error = _recheck_figure(figure, label, rel_path, abs_path, sim_cache, tolerance)
        if error is not None:
            errors.append(error)
    return errors


def _recheck_figure(
    figure: dict[str, Any],
    label: str,
    rel_path: str,
    abs_path: Path,
    sim_cache: dict[str, dict[str, Any] | SimError],
    tolerance: float,
) -> str | None:
    if rel_path not in sim_cache:
        from .sim import run_sim

        try:
            sim_cache[rel_path] = run_sim(str(abs_path))
        except SimError as exc:
            sim_cache[rel_path] = exc
    result = sim_cache[rel_path]

    if isinstance(result, SimError):
        return (
            f"{label}: klt sim {rel_path} failed to reproduce this testbench: {result}"
        )

    candidates = _sim_candidate_values(result)
    diff = _closest_relative_diff(float(figure["value"]), candidates)
    if diff is None:
        diagnostics = _sim_error_diagnostics(result)
        detail = f" ({diagnostics})" if diagnostics else ""
        return (
            f"{label}: klt sim {rel_path} produced no measurement "
            f"values to recheck this figure against{detail}"
        )
    if diff > tolerance:
        return (
            f"{label}: recorded value {figure['value']!r} has drifted "
            f"{diff:.2%} from the closest value klt sim {rel_path} "
            f"produces now (tolerance {tolerance:.0%})"
        )
    return None
