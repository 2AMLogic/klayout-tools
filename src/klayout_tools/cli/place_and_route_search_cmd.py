"""``--format text`` rendering of a ``request.utilization_search`` report
(issue #11291), split out of ``cli/place_and_route_cmd.py`` to keep that
module under the file-size ceiling. Text is a courtesy; the JSON envelope is
the contract (``docs/cli/place-and-route.md``, "Density-frontier search").
"""

from __future__ import annotations

from typing import Any


def _trial_line(trial: dict[str, Any]) -> str:
    head = (
        f"  [{trial['index']}] ar={trial['aspect_ratio']:g} "
        f"{trial['requested_utilization_pct']:g}%: "
    )
    if trial["outcome"] == "skipped":
        return f"{head}skipped ({trial['skip_reason']})"
    if trial["verdict"] != "pass":
        reason = trial["failure_reason"] or ", ".join(trial["failed_gates"])
        return f"{head}fail ({reason})"
    return (
        f"{head}pass, utilization_pct={trial['utilization_pct']}, "
        f"core_area_um2={trial['core_area_um2']}, "
        f"die_area_um2={trial['die_area_um2']}, "
        f"wirelength_um={trial['wirelength_um']}, "
        f"worst_setup_slack_ns={trial['worst_setup_slack_ns']}, "
        f"worst_hold_slack_ns={trial['worst_hold_slack_ns']}, "
        f"route_drc_violation_count={trial['route_drc_violation_count']}, "
        f"global_route_overflow={trial['global_route_overflow']}"
    )


def _frontier_line(entry: dict[str, Any]) -> str:
    frontier = entry["frontier"]
    top = "no passing trial"
    if frontier is not None:
        top = f"passing through {frontier['requested_utilization_pct']:g}%"
        if frontier["at_bound"]:
            top += " (at the max_pct bound)"
    stopped = entry["stopped"]
    line = f"  ar={entry['aspect_ratio']:g}: {top}; stopped: {stopped['reason']}"
    if stopped["at_trial"] is not None:
        line += f" at {stopped['at_trial']} ({stopped['failed_stage']} stage)"
    return line


def _print_winner(report: dict[str, Any], winner: dict[str, Any]) -> None:
    denser = winner["next_denser_grid_point"]
    print(
        f"winner: {winner['trial']} (aspect ratio {winner['aspect_ratio']:g}, "
        f"requested {winner['requested_utilization_pct']:g}%, realized "
        f"{report.get('utilization_pct')}%)"
    )
    line = f"  next denser grid point: {denser['status']}"
    if denser["requested_utilization_pct"] is not None:
        line += f" at {denser['requested_utilization_pct']:g}%"
    if denser["first_failed_gate"] is not None:
        line += f", first failed gate: {denser['first_failed_gate']}"
    if denser["skip_reason"] is not None:
        line += f", reason: {denser['skip_reason']}"
    print(line)
    for key in (
        "core_area_um2",
        "die_area_um2",
        "wirelength_um",
        "worst_setup_slack_ns",
        "worst_hold_slack_ns",
    ):
        print(f"{key}: {report.get(key)}")


def print_search_text(report: dict[str, Any]) -> None:
    """One line per trial in report order, then each aspect ratio's frontier,
    the winner and the artifacts published for it."""
    search = report["utilization_search"]
    print(f"engine: {report['engine']} {report['engine_version'] or ''}".rstrip())
    print(f"hdl_toplevel: {report['hdl_toplevel']}")
    print(f"status: {report['status']}")
    print(f"seed: {report['seed']}")
    print()
    print(
        f"utilization_search: {search['min_pct']:g}..{search['max_pct']:g}% "
        f"step {search['step_pct']:g} (tolerance {search['tolerance_pct']:g}), "
        "aspect ratios " + ", ".join(f"{ratio:g}" for ratio in search["aspect_ratios"])
    )
    gates = ", ".join(f"{key}={value:g}" for key, value in search["gates"].items())
    print(f"gates: {gates}")
    print(
        f"trials: {search['evaluated_trial_count']} evaluated, "
        f"{search['skipped_trial_count']} skipped"
    )
    print()
    print("trials:")
    for trial in search["trials"]:
        print(_trial_line(trial))
    print()
    print("frontiers:")
    for entry in search["frontiers"]:
        print(_frontier_line(entry))
    print()
    winner = search["winner"]
    if winner is None:
        print("winner: none -- no candidate passed every gate")
    else:
        _print_winner(report, winner)
    print()
    print(f"def_path: {report['def_path']}")
    print(f"gds_path: {report['gds_path']}")
    print(f"verilog_path: {report['verilog_path']}")
