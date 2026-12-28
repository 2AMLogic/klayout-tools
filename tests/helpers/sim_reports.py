"""Minimal reports for simulated fleet jobs."""

import json

from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_corner_report import monte_carlo_report, unit_report_fields


def _result_row(corner_id):
    default_unit = corner_id == "default/novdd/27C"
    return {
        "corner_id": corner_id,
        "process": None if default_unit else "tt",
        "supply_v": {} if default_unit else {"vdd": 1.8},
        "temperature_c": 27,
        "status": "pass",
        "runtime_s": 1.0,
        "measurements": [],
        "diagnostics": [],
        "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
        "monte_carlo": None,
    }


def _point_result(point: CornerPoint) -> dict:
    row = _result_row(point.corner_id)
    row.update(
        process=point.process,
        supply_v=point.supply_v,
        temperature_c=point.temperature_c,
    )
    row.update(unit_report_fields(point))
    row["monte_carlo"] = monte_carlo_report(point)
    if point.variant is not None:
        row["variant"] = point.variant
    if point.supply_waveforms:
        row["supply_waveforms"] = {rail: {} for rail in point.supply_waveforms}
    return row


def sim_report(corner_ids=("tt_1.800_27",), *, points=None, **environment) -> str:
    """Build worker JSON using explicit points or legacy fixture IDs."""
    rows = (
        [_result_row(corner_id) for corner_id in corner_ids]
        if points is None
        else [_point_result(point) for point in points]
    )
    return json.dumps(
        {
            "schema_version": 2,
            "status": "pass",
            "corner_count": len(rows),
            "passed": len(rows),
            "failed": 0,
            "errored": 0,
            "environment": {"engine": "ngspice", "engine_version": "46", **environment},
            "measurements": [],
            "corners": rows,
        }
    )
