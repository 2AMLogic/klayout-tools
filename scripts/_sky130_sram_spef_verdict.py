"""The acceptance verdict of the sky130 SRAM `post_route_spef` live benchmark
(#9372).

Companion of ``scripts/sky130_sram_spef_live_bench.py``: the before/after
comparison over the two recorded legs and the job's exit verdict. Each is a
pure function of what the driver recorded, so every way the job can fail is
unit-tested offline -- through ``main()`` as well -- without a ``klt``, a PDK
or the fleet (``tests/test_sky130_sram_spef_job_verdict.py``). A leg that was
requested but did not complete, or whose timing was never captured, is a
failure here: the exit code must never say less than the record does.
"""

from __future__ import annotations

from typing import Any

from _sky130_sram_spef_checks import (
    BASELINE_PARASITICS_COMPUTE_S,
    WELL_BELOW,
    WINDOWED_MODULE,
    speedup,
)

#: The stages a resumed control leg must have reused: the whole flow, so its
#: merge reads the after leg's routed DEF and nothing was placed again.
ALL_STAGES = ["floorplan", "place", "cts", "route"]


def stage_seconds(leg: dict[str, Any], stage: str) -> float | None:
    """Wall seconds a leg's captured ``run_extract`` spent in ``stage``, or
    ``None`` when no timing was captured or the stage did not run."""
    timing = ((leg.get("extraction") or {}).get("timing")) or {}
    value = (timing.get("stages") or {}).get(stage)
    return float(value) if isinstance(value, int | float) else None


def _ratio(over: float | None, under: float | None) -> float | None:
    if over is None or not under:
        return None
    return round(over / under, 4)


def _same_file(after: dict[str, Any], control: dict[str, Any], name: str) -> bool:
    """Both legs recorded ``name`` with one sha256. A file either did not
    write is not "the same"."""
    mine = (after.get("files") or {}).get(name)
    theirs = (control.get("files") or {}).get(name)
    return bool(mine) and mine == theirs


def compare_legs(after: dict[str, Any], control: dict[str, Any]) -> dict[str, Any]:
    """The before/after comparison over two completed legs: the
    ``parasitics_compute`` seconds of each against each other and the issue's
    baseline, whether both ran on one routed design and wrote one SPEF, and
    whether that is enough to say the fix made the stage well below the
    baseline."""
    after_s = stage_seconds(after, "parasitics_compute")
    control_s = stage_seconds(control, "parasitics_compute")
    resumed = ((control.get("response") or {}).get("resume") or {}).get(
        "resumed_stages"
    )
    checks = {
        "both_legs_completed": after.get("outcome") == "completed"
        and control.get("outcome") == "completed",
        "parasitics_compute_captured": after_s is not None and control_s is not None,
        "control_reused_the_route": resumed == ALL_STAGES,
        "same_merged_gds": _same_file(after, control, "top.gds"),
        "same_spef_body": _same_file(after, control, "spef_body"),
        "same_parasitics_report": _same_file(after, control, "parasitics"),
    }
    ratio_to_control = _ratio(after_s, control_s)
    ratio_to_baseline = _ratio(after_s, BASELINE_PARASITICS_COMPUTE_S)
    return {
        "parasitics_compute_s": {"after": after_s, "control": control_s},
        "baseline_parasitics_compute_s": BASELINE_PARASITICS_COMPUTE_S,
        "speedup": speedup(control_s, after_s),
        "after_over_control": ratio_to_control,
        "after_over_baseline": ratio_to_baseline,
        "stages": {
            name: ((leg.get("extraction") or {}).get("timing") or {}).get("stages")
            for name, leg in (("after", after), ("control", control))
        },
        "extraction_wall_s": {
            name: (leg.get("extraction") or {}).get("wall_s")
            for name, leg in (("after", after), ("control", control))
        },
        "spef": {
            name: leg.get("spef")
            for name, leg in (("after", after), ("control", control))
        },
        "control_resumed_stages": resumed,
        "well_below": WELL_BELOW,
        "checks": checks,
        "passed": all(checks.values())
        and ratio_to_control is not None
        and ratio_to_baseline is not None
        and ratio_to_control <= WELL_BELOW
        and ratio_to_baseline <= WELL_BELOW,
    }


def route_only_verdict(
    record: dict[str, Any], *, failure: str | None
) -> dict[str, Any]:
    """``--route-only``: the run asks only that the shape places, routes and
    merges on the fleet. Exit 0 iff the after leg did and nothing raised; no
    speedup is claimed."""
    after = (record.get("legs") or {}).get("after") or {}
    response = after.get("response") or {}
    routed = (
        after.get("outcome") == "completed"
        and response.get("status") == "ok"
        and response.get("stage_reached") == "route"
        and bool((after.get("files") or {}).get("top.gds"))
    )
    return {
        "mode": "route_only",
        "routed": routed,
        "exit_code": 0 if routed and failure is None else 1,
    }


def job_verdict(record: dict[str, Any], *, failure: str | None) -> dict[str, Any]:
    """The job's verdict and exit code from the finished record.

    Passes only when both legs completed, the control reused the after leg's
    route, the two wheels differ in the fixed module alone, the two legs
    wrote the same SPEF and parasitics report, ``parasitics_compute`` of the
    after leg is at most ``WELL_BELOW`` of the control's and of the issue's
    baseline, and nothing raised."""
    if record.get("route_only"):
        return route_only_verdict(record, failure=failure)
    legs = record.get("legs") or {}
    comparison = compare_legs(legs.get("after") or {}, legs.get("control") or {})
    wheel_diff = record.get("wheel_diff")
    checks = dict(comparison["checks"])
    checks["only_the_fixed_module_differs"] = wheel_diff == [WINDOWED_MODULE]
    passed = all(checks.values()) and comparison["passed"] and failure is None
    return {
        "mode": "benchmark",
        "checks": checks,
        "parasitics_compute_s": comparison["parasitics_compute_s"],
        "speedup": comparison["speedup"],
        "after_over_baseline": comparison["after_over_baseline"],
        "exit_code": 0 if passed else 1,
    }
