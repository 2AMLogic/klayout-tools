"""Gate evaluation, trial measurement and selection for the density-frontier
search (issue #11291).

Pure functions over one single-run ``klt place-and-route`` report: no engine,
no filesystem. A trial *passes* only when the flow reached ``route`` with
a successful status, timing was constrained, and every gate limit in
:data:`GATE_ORDER` is met on a measurement the report actually carries -- a
``null`` is "unavailable" and fails its gate, never passes it. The winner is
the passing trial with the smallest measured core area (then die area, then
the :func:`winner_key` tie-break); each aspect ratio's *frontier* is its
highest observed passing requested utilization. Nothing is extrapolated past
a trial that ran.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ._jsonnum import is_number
from .place_and_route_lef_warnings import SUCCESS_STATUSES

#: The documented gate order: the first entry that fails is a trial's
#: "first failed gate" (``failed_gates[0]``). ``route_completed`` and
#: ``timing_constrained`` read the run's verdict; each remaining gate reads
#: one report field against its ``utilization_search.gates`` limit.
GATE_ORDER = (
    "route_completed",
    "timing_constrained",
    "route_drc",
    "global_route_overflow",
    "setup_slack",
    "hold_slack",
    "max_transition",
    "max_capacitance",
)

#: ``gate -> (limit key, comparison, report path)`` for the measured gates.
_MEASURED_GATES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "route_drc": ("max_route_drc_violations", "<=", ("route_drc_violation_count",)),
    "global_route_overflow": (
        "max_global_route_overflow",
        "<=",
        ("congestion", "global_route", "total_overflow"),
    ),
    "setup_slack": ("min_setup_slack_ns", ">=", ("worst_setup_slack_ns",)),
    "hold_slack": ("min_hold_slack_ns", ">=", ("worst_hold_slack_ns",)),
    "max_transition": (
        "max_transition_violations",
        "<=",
        ("max_transition_violation_count",),
    ),
    "max_capacitance": (
        "max_capacitance_violations",
        "<=",
        ("max_capacitance_violation_count",),
    ),
}

#: Gate fields each ``corners[]`` entry must also carry.
_PER_CORNER_COUNTS = frozenset(
    {"max_transition_violation_count", "max_capacitance_violation_count"}
)

#: The report path of ``congestion.global_route.total_overflow`` -- the
#: documented global-route overflow value ("Congestion and Routability" in
#: ``docs/cli/place-and-route.md``). Distinct from ``route_drc_violation_count``,
#: which counts the router's own detailed-route DRC report, not a standalone
#: layout DRC deck run on the GDS.
OVERFLOW_PATH = _MEASURED_GATES["global_route_overflow"][2]

#: Trial fields restated from a single-run report, in report order.
MEASURED_KEYS = (
    "utilization_pct",
    "core_area_um2",
    "die_area_um2",
    "wirelength_um",
    "worst_setup_slack_ns",
    "worst_hold_slack_ns",
    "route_drc_violation_count",
    "max_transition_violation_count",
    "max_capacitance_violation_count",
    "timing_status",
)


def get_path(report: Any, path: Sequence[str]) -> Any:
    """``report[a][b][c]`` as ``None`` for any missing or non-object step."""
    node: Any = report
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def evaluate_gates(
    report: Mapping[str, Any] | None,
    gates: Mapping[str, float],
    *,
    failure: str | None,
) -> dict[str, Any]:
    """Grade one trial's single-run report against the gate limits.

    ``failure`` is the ``PlaceAndRouteError`` a trial raised instead of a
    report; ``report`` is then whatever measurements its ``details`` carry,
    which are graded as measured while the run's verdict gates fail. Timing
    and electrical gates need evidence from *every* swept corner. Returns
    ``verdict`` (``"pass"``/``"fail"``), ``failed_gates`` in :data:`GATE_ORDER`
    and ``unavailable_measurements`` -- the report fields a failed gate needed
    and did not find.
    """
    graded: Mapping[str, Any] = report or {}
    ran = report is not None and failure is None
    corners = [c for c in graded.get("corners") or [] if isinstance(c, Mapping)]
    failed: list[str] = []
    unavailable: list[str] = []
    if (
        not ran
        or graded.get("stage_reached") != "route"
        or graded.get("status") not in SUCCESS_STATUSES
    ):
        failed.append("route_completed")
    untimed = [c for c in corners if c.get("timing_status") != "constrained"]
    if not ran or graded.get("timing_status") != "constrained" or untimed:
        failed.append("timing_constrained")
        unavailable.extend(f"corners[{c.get('name')}].timing_status" for c in untimed)
    for gate in GATE_ORDER[2:]:
        limit_key, sense, path = _MEASURED_GATES[gate]
        value = get_path(graded, path)
        unmeasured = [
            f"corners[{c.get('name')}].{path[-1]}"
            for c in corners
            if path[-1] in _PER_CORNER_COUNTS and not is_number(c.get(path[-1]))
        ]
        if not is_number(value) or unmeasured:
            unavailable.extend([path[-1]] if not is_number(value) else unmeasured)
            failed.append(gate)
        elif sense == "<=":
            failed.extend([] if value <= gates[limit_key] else [gate])
        else:
            failed.extend([] if value >= gates[limit_key] else [gate])
    return {
        "verdict": "fail" if failed else "pass",
        "failed_gates": failed,
        "unavailable_measurements": unavailable,
    }


def measurements(report: Mapping[str, Any] | None) -> dict[str, Any]:
    """A trial's measurements from its report; every field ``null`` without one."""
    if report is None:
        return {key: None for key in (*MEASURED_KEYS, "global_route_overflow")}
    trial = {key: report.get(key) for key in MEASURED_KEYS}
    trial["global_route_overflow"] = get_path(report, OVERFLOW_PATH)
    return trial


def winner_key(trial: Mapping[str, Any]) -> tuple[float, float, float, int] | None:
    """The overall winner's sort key: smallest measured core area, then
    smallest measured die area, then lowest requested utilization (the more
    conservative of two equal-area points), then the earliest aspect ratio in
    request order. ``None`` for a trial that did not pass or lacks an area."""
    core, die = trial.get("core_area_um2"), trial.get("die_area_um2")
    if trial.get("verdict") != "pass" or not is_number(core) or not is_number(die):
        return None
    return (
        core,
        die,
        trial["requested_utilization_pct"],
        trial["aspect_index"],
    )


def select_winner(trials: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The passing trial with the smallest :func:`winner_key`, or ``None``."""
    keyed = [(key, trial) for trial in trials if (key := winner_key(trial))]
    return min(keyed, key=lambda pair: pair[0])[1] if keyed else None


def frontier(
    trials: Sequence[Mapping[str, Any]], aspect_index: int
) -> Mapping[str, Any] | None:
    """One aspect ratio's highest *observed* passing trial, or ``None``."""
    passing = [
        trial
        for trial in trials
        if trial["aspect_index"] == aspect_index and trial["verdict"] == "pass"
    ]
    if not passing:
        return None
    return max(passing, key=lambda trial: trial["requested_utilization_pct"])


def next_denser_grid_point(
    trials: Sequence[Mapping[str, Any]],
    grid: Sequence[float],
    aspect_index: int,
    best: Mapping[str, Any],
) -> dict[str, Any]:
    """The grid point one step denser than ``best`` for its aspect ratio.

    ``status`` is ``"evaluated"`` (with the trial's ``first_failed_gate`` in
    :data:`GATE_ORDER`, ``None`` when it passed -- a denser point can pass
    only when ``best`` is a refinement probe), ``"skipped"`` (with the
    trial's ``skip_reason``), ``"not_evaluated"`` or ``"out_of_bounds"``
    when no grid point lies between ``best`` and ``max_pct``.
    """
    denser = [point for point in grid if point > best["requested_utilization_pct"]]
    if not denser:
        return {
            "requested_utilization_pct": None,
            "status": "out_of_bounds",
            "first_failed_gate": None,
            "skip_reason": None,
        }
    point = denser[0]
    trial = next(
        (
            trial
            for trial in trials
            if trial["aspect_index"] == aspect_index
            and trial["requested_utilization_pct"] == point
        ),
        None,
    )
    if trial is None:
        return {
            "requested_utilization_pct": point,
            "status": "not_evaluated",
            "first_failed_gate": None,
            "skip_reason": None,
        }
    evaluated = trial["outcome"] == "evaluated"
    return {
        "requested_utilization_pct": point,
        "status": "evaluated" if evaluated else "skipped",
        # A passing denser point (a tie, or above a probe) failed no gate.
        "first_failed_gate": (
            next(iter(trial["failed_gates"]), None) if evaluated else None
        ),
        "skip_reason": None if evaluated else trial["skip_reason"],
    }
