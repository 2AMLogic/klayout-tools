"""The density-frontier search for ``klt place-and-route`` (issue #11291).

Runs the existing single-corner flow once per trial, each into its own
``trials/<name>/`` directory under the request's stage root, and reports every
trial, each aspect ratio's highest *observed* passing utilization, and the
overall winner -- the passing trial with the smallest measured core area. The
winner's DEF, GDS and as-built Verilog are published under the stage root
(the requested ``outputs.dir``), next to the search report
(:data:`REPORT_FILENAME`). Without a winner nothing but the report is
published and ``status`` is ``"failed"``.

**Searched set and stopping rule.** For each aspect ratio the grid is
``min_pct, min_pct + step_pct, ..., max_pct`` (:func:`grid_points`), scanned
ascending and *in full* -- a soft failure (route, timing or a gate) never
stops the scan, so a failed point followed by a nearby passing one is
recovered rather than ending the search. Two things end a scan early, and
every grid point not run is reported ``outcome: "skipped"`` with its reason:

* a **hard stage failure** -- the trial raised before its ``floorplan`` or
  ``place`` checkpoint existed (a PDN that no longer fits, placement
  overflow): a denser core is strictly smaller, so the same failure recurs at
  every denser point (``skip_reason: "hard_stage_failure"``);
* the ``max_trials`` budget, counted over evaluated trials of the whole
  search (``skip_reason: "budget_exhausted"``).

When ``tolerance_pct < step_pct``, a passing grid point with an evaluated
failing one directly above it is refined by bisection inside that one-step
cliff until the bracket is within ``tolerance_pct`` or the budget runs out.
Every probe is a recorded trial; the frontier is the highest passing one.

:mod:`klayout_tools.place_and_route_search_request` validates the request;
:mod:`klayout_tools.place_and_route_search_gates` grades each report.
"""

from __future__ import annotations

import copy
import os
from typing import Any

from . import place_and_route_search_gates as gates
from . import place_and_route_search_outputs as outputs
from .pdk_io_library import physical_views
from .place_and_route_base import PlaceAndRouteError, RequestRejectedError
from .place_and_route_corner_decks import resolve_run_decks
from .place_and_route_multicycle import MulticycleConstraintError
from .place_and_route_search_outputs import REPORT_FILENAME, TRIALS_DIRNAME
from .place_and_route_search_request import (
    REQUEST_KEY,
    UtilizationSearchSpec,
    grid_points,
    round_pct,
    trial_name,
)
from .place_and_route_spef_openrcx import OpenRcxPass
from .place_and_route_stage_root import _stage_root

#: Stages whose failure is monotone in requested utilization (the core only
#: shrinks as density rises): a trial that failed there ends the scan.
_HARD_STAGES = frozenset({"floorplan", "place"})


class _Search:
    """The per-request state the trial loop shares."""

    def __init__(
        self,
        request_path: str,
        request: dict[str, Any],
        spec: UtilizationSearchSpec,
        *,
        pdk_variant: str | None,
        pdk_root: str | None,
    ) -> None:
        self.request_path = request_path
        self.request = request
        self.spec = spec
        self.pdk_variant = pdk_variant
        self.pdk_root = pdk_root
        self.hdl_toplevel = request["hdl_toplevel"]
        self.stage_root = _stage_root(
            os.path.dirname(os.path.abspath(request_path)), request
        )
        #: Every evaluated trial's single-run report in evaluation order
        #: (``{}`` for one that raised), for the aggregate engine version.
        self.reports: list[dict[str, Any]] = []
        #: The report each evaluated trial produced, by trial name.
        self.by_trial: dict[str, dict[str, Any]] = {}

    def budget_exhausted(self) -> bool:
        budget = self.spec.max_trials
        return budget is not None and len(self.reports) >= budget


def _skipped(
    aspect_index: int,
    aspect_ratio: float,
    utilization_pct: float,
    reason: str,
) -> dict[str, Any]:
    return {
        "trial": trial_name(aspect_index, utilization_pct),
        "aspect_index": aspect_index,
        "aspect_ratio": aspect_ratio,
        "requested_utilization_pct": utilization_pct,
        **gates.measurements(None),
        "verdict": None,
        "failed_gates": None,
        "unavailable_measurements": None,
        "failure_reason": None,
        "error_code": None,
        "failed_stage": None,
        "hard_stage_failure": False,
        "outcome": "skipped",
        "skip_reason": reason,
        "output_dir": None,
    }


def _trial_request(
    request: dict[str, Any], aspect_ratio: float, utilization_pct: float
) -> dict[str, Any]:
    """The request of one trial: everything the caller wrote, with only the
    floorplan's utilization and aspect ratio replaced and the search key
    removed (a trial is an ordinary single run)."""
    trial = copy.deepcopy(request)
    trial.pop(REQUEST_KEY, None)
    trial["floorplan"] = {
        **trial["floorplan"],
        "utilization_pct": utilization_pct,
        "aspect_ratio": aspect_ratio,
    }
    return trial


def evaluate(
    search: _Search,
    aspect_index: int,
    aspect_ratio: float,
    utilization_pct: float,
) -> dict[str, Any]:
    """Run one trial and grade it. A ``PlaceAndRouteError`` from a launched
    flow (or the density-dependent PDN fit) is the trial's failure; any other
    is the request's, and propagates."""
    # Deferred: `place_and_route` imports this module lazily from its entry
    # point, the same way it does the batch modules.
    from .place_and_route import _run_single_corner

    name = trial_name(aspect_index, utilization_pct)
    output_dir = os.path.join(search.stage_root, TRIALS_DIRNAME, name)
    entry: dict[str, Any] = {
        "trial": name,
        "aspect_index": aspect_index,
        "aspect_ratio": aspect_ratio,
        "requested_utilization_pct": utilization_pct,
    }
    try:
        report = _run_single_corner(
            search.request_path,
            _trial_request(search.request, aspect_ratio, utilization_pct),
            pdk_variant=search.pdk_variant,
            pdk_root=search.pdk_root,
            output_subdir=os.path.join(TRIALS_DIRNAME, name),
        )
    except (MulticycleConstraintError, RequestRejectedError):
        raise
    except PlaceAndRouteError as exc:
        if not outputs.is_trial_failure(exc, output_dir, search.hdl_toplevel):
            raise
        stage = outputs.failed_stage(output_dir, search.hdl_toplevel)
        search.reports.append({})
        return {
            **entry,
            **gates.measurements(exc.details),
            **gates.evaluate_gates(exc.details, search.spec.gates, failure=str(exc)),
            "failure_reason": str(exc),
            "error_code": exc.code,
            "failed_stage": stage,
            "hard_stage_failure": stage in _HARD_STAGES,
            "outcome": "evaluated",
            "skip_reason": None,
            "output_dir": output_dir,
        }
    search.reports.append(report)
    search.by_trial[name] = report
    return {
        **entry,
        **gates.measurements(report),
        **gates.evaluate_gates(report, search.spec.gates, failure=None),
        "failure_reason": None,
        "error_code": None,
        "failed_stage": None,
        "hard_stage_failure": False,
        "outcome": "evaluated",
        "skip_reason": None,
        "output_dir": output_dir,
    }


def _scan(
    search: _Search, aspect_index: int, aspect_ratio: float, grid: list[float]
) -> list[dict[str, Any]]:
    """The full ascending grid scan for one aspect ratio, with the two
    early stopping rules of the module docstring applied."""
    trials: list[dict[str, Any]] = []
    hard_failure: dict[str, Any] | None = None
    for point in grid:
        if search.budget_exhausted():
            trials.append(
                _skipped(aspect_index, aspect_ratio, point, "budget_exhausted")
            )
        elif hard_failure is not None:
            trials.append(
                _skipped(aspect_index, aspect_ratio, point, "hard_stage_failure")
            )
        else:
            trial = evaluate(search, aspect_index, aspect_ratio, point)
            trials.append(trial)
            hard_failure = trial if trial["hard_stage_failure"] else None
    return trials


def _refine(
    search: _Search,
    aspect_index: int,
    aspect_ratio: float,
    trials: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Bisect the one-step cliff above the aspect ratio's passing frontier.

    Only with ``tolerance_pct < step_pct``, a passing grid point and an
    evaluated failing one directly above it. A passing probe becomes the new
    lower end; a failing one the new upper end.
    """
    if search.spec.tolerance_pct >= search.spec.step_pct:
        return []
    best = gates.frontier(trials, aspect_index)
    if best is None:
        return []
    above = [
        trial
        for trial in trials
        if trial["aspect_index"] == aspect_index
        and trial["outcome"] == "evaluated"
        and trial["requested_utilization_pct"] > best["requested_utilization_pct"]
    ]
    if not above:
        return []
    low = best["requested_utilization_pct"]
    high = min(trial["requested_utilization_pct"] for trial in above)
    probes: list[dict[str, Any]] = []
    while high - low > search.spec.tolerance_pct and not search.budget_exhausted():
        middle = round_pct((low + high) / 2)
        if not low < middle < high:
            break  # no representable point left inside the bracket
        probe = evaluate(search, aspect_index, aspect_ratio, middle)
        probes.append(probe)
        if probe["verdict"] == "pass":
            low = middle
        else:
            high = middle
    return probes


def _frontier_entry(
    trials: list[dict[str, Any]],
    grid: list[float],
    aspect_index: int,
    aspect_ratio: float,
    spec: UtilizationSearchSpec,
) -> dict[str, Any]:
    """One aspect ratio's summary: its frontier (or ``None``), whether the
    frontier reached ``max_pct``, and why its scan stopped where it did."""
    mine = [trial for trial in trials if trial["aspect_index"] == aspect_index]
    skipped = [trial for trial in mine if trial["outcome"] == "skipped"]
    best = gates.frontier(mine, aspect_index)
    hard = next((trial for trial in mine if trial["hard_stage_failure"]), None)
    if skipped and skipped[0]["skip_reason"] == "budget_exhausted":
        reason, at_trial = "budget_exhausted", skipped[0]["trial"]
    elif hard is not None:
        reason, at_trial = "hard_stage_failure", hard["trial"]
    else:
        reason, at_trial = "grid_exhausted", None
    return {
        "aspect_index": aspect_index,
        "aspect_ratio": aspect_ratio,
        "frontier": None
        if best is None
        else {
            "trial": best["trial"],
            "requested_utilization_pct": best["requested_utilization_pct"],
            "at_bound": best["requested_utilization_pct"] >= spec.max_pct,
        },
        "passing_trial_count": sum(trial["verdict"] == "pass" for trial in mine),
        "evaluated_trial_count": len(mine) - len(skipped),
        "skipped_trial_count": len(skipped),
        "stopped": {
            "reason": reason,
            "at_trial": at_trial,
            "failed_stage": hard["failed_stage"] if hard else None,
        },
    }


def _search_warnings(block: dict[str, Any]) -> list[str]:
    winner = block["winner"]
    if winner is None:
        return [
            "utilization_search: no candidate passed every gate "
            f"({block['evaluated_trial_count']} evaluated, "
            f"{block['skipped_trial_count']} skipped); no candidate artifacts "
            "were published"
        ]
    warnings = []
    if winner["at_bound"]:
        warnings.append(
            f"utilization_search: the winning aspect ratio {winner['aspect_ratio']:g} "
            f"reached max_pct={block['max_pct']:g}; nothing denser was searched "
            "(raise max_pct to search further)"
        )
    if block["skipped_trial_count"]:
        warnings.append(
            f"utilization_search: {block['skipped_trial_count']} trial(s) were "
            "skipped rather than run (see trials[].skip_reason)"
        )
    return warnings


def _preflight_request(
    checks: Any, liberty_path: str, corner: str, pdk_info: dict[str, Any]
) -> OpenRcxPass | None:
    """The density-independent pre-flights of a single run, so a request
    error raises before an earlier run is cleared or any trial starts. Returns
    the OpenRCX pass, whose resolved rules file the clearing must spare."""
    from .place_and_route import (
        _resolve_lef,
        cell_exclusion_fields,
        validate_tech_lef_track_offsets,
    )

    tech_lef, _cell_lef = _resolve_lef(
        checks.cell_library, pdk_info, checks.interconnect_corner
    )
    cell_exclusion_fields(
        checks.cell_library,
        checks.library,
        liberty_path,
        error_cls=PlaceAndRouteError,
    )
    io_views = physical_views(checks.io_library, pdk_info, PlaceAndRouteError)
    resolve_run_decks(checks, pdk_info, corner, liberty_path, io_views)
    validate_tech_lef_track_offsets(checks.floorplan, tech_lef)
    return checks.spef_engine.openrcx_pass(pdk_info, tech_lef)


def run_search(
    request_path: str,
    request: dict[str, Any],
    spec: UtilizationSearchSpec,
    *,
    pdk_variant: str | None,
    pdk_root: str | None,
) -> dict[str, Any]:
    """The ``request.utilization_search`` branch of ``run_place_and_route``:
    search the grid for every requested aspect ratio and return one report.

    The caller owns the stage root's output lock. Request-level defects raise
    once, before any trial, so a broken request never burns the budget.
    """
    from .place_and_route import SCHEMA_VERSION, _finish_response, _resolve_liberty
    from .place_and_route_request_checks import _validate_request_level
    from .place_and_route_warnings import aggregate_engine_version

    request_dir = os.path.dirname(os.path.abspath(request_path))
    # Request-level defects raise once, before any trial; the resolved
    # portable-path flag and PDK root come back with the validated values.
    checks = _validate_request_level(
        request, request_dir, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    liberty_path, corner, pdk_info = _resolve_liberty(
        request["pdk"]["cell_library"],
        request["pdk"].get("corner"),
        variant=pdk_variant,
        root=pdk_root,
    )
    search = _Search(
        request_path, request, spec, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    openrcx = _preflight_request(checks, liberty_path, corner, pdk_info)
    outputs.clear_previous_run(
        search.stage_root,
        search.hdl_toplevel,
        [checks.netlist_path]
        + ([openrcx.rules] if openrcx else [])
        + [v for m in checks.macros for v in m.values() if isinstance(v, str)],
    )
    grid = grid_points(spec)
    trials: list[dict[str, Any]] = []
    for aspect_index, aspect_ratio in enumerate(spec.aspect_ratios):
        scanned = _scan(search, aspect_index, aspect_ratio, grid)
        trials.extend(
            (
                *scanned,
                *_refine(search, aspect_index, aspect_ratio, scanned),
            )
        )
    # Stable report order: aspect ratio in request order, then ascending
    # requested utilization, so a refinement probe sits among its grid points.
    trials.sort(
        key=lambda trial: (
            trial["aspect_index"],
            trial["requested_utilization_pct"],
        )
    )
    for index, trial in enumerate(trials):
        trial["index"] = index

    winner = gates.select_winner(trials)
    block: dict[str, Any] = {
        "min_pct": spec.min_pct,
        "max_pct": spec.max_pct,
        "step_pct": spec.step_pct,
        "tolerance_pct": spec.tolerance_pct,
        "aspect_ratios": list(spec.aspect_ratios),
        "gates": dict(spec.gates),
        "max_trials": spec.max_trials,
        "grid": grid,
        "trial_count": len(trials),
        "evaluated_trial_count": len(search.reports),
        "skipped_trial_count": sum(trial["outcome"] == "skipped" for trial in trials),
        "outcome": "winner" if winner is not None else "no_winner",
        "trials": trials,
        "frontiers": [
            _frontier_entry(trials, grid, index, ratio, spec)
            for index, ratio in enumerate(spec.aspect_ratios)
        ],
    }
    winner_report: dict[str, Any] = {}
    artifacts: dict[str, tuple[str, str]] = {}
    if winner is None:
        block["winner"] = None
    else:
        winner_report = search.by_trial[winner["trial"]]
        artifacts = outputs.artifact_paths(
            search.stage_root, search.hdl_toplevel, winner["output_dir"]
        )
        block["winner"] = {
            "trial": winner["trial"],
            "aspect_index": winner["aspect_index"],
            "aspect_ratio": winner["aspect_ratio"],
            "requested_utilization_pct": winner["requested_utilization_pct"],
            "at_bound": winner["requested_utilization_pct"] >= spec.max_pct,
            # The winner's own measurements, as its `trials[]` entry carries them.
            **gates.measurements(winner_report),
            "trial_output_dir": winner["output_dir"],
            "next_denser_grid_point": gates.next_denser_grid_point(
                trials, grid, winner["aspect_index"], winner
            ),
        }
    block["report_dir"] = search.stage_root
    block["report_path"] = os.path.join(search.stage_root, REPORT_FILENAME)

    response: dict[str, Any] = {
        **winner_report,
        "schema_version": SCHEMA_VERSION,
        "engine": request.get("engine", "openroad"),
        **aggregate_engine_version(search.reports),
        "hdl_toplevel": search.hdl_toplevel,
        "status": winner_report.get("status", "failed"),
        "stage_reached": "route" if winner is not None else None,
        "seed": request["seed"],
        "def_path": artifacts.get("def", (None, None))[1],
        "gds_path": artifacts.get("gds", (None, None))[1],
        "verilog_path": artifacts.get("v", (None, None))[1],
        "utilization_search": block,
    }
    if response.get("macro_views"):
        response["macro_views"] = outputs.published_macro_views(
            response["macro_views"], search.stage_root, search.hdl_toplevel
        )
    response["warnings"] = [
        *(response.get("warnings") or []),
        *_search_warnings(block),
    ]
    response = _finish_response(
        response,
        portable=checks.portable_paths,
        request_dir=request_dir,
        pdk_root=pdk_info["root"],
        output_dir=search.stage_root,
    )
    # Publication is last: the report is complete before any file is copied.
    outputs.publish(search.stage_root, artifacts, response)
    return response
