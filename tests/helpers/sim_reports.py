"""Minimal reports for simulated fleet jobs."""

import json
import re

from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_corner_report import monte_carlo_report, unit_report_fields


def _fixture_point(label: str) -> CornerPoint:
    """Only the no-corners default and the old process_vdd_temperature fixtures
    can be built by label alone. A request ID can omit rails and other axes.
    """
    if label == "default/novdd/27C":
        return CornerPoint(None, {}, 27)
    match = re.fullmatch(r"([a-zA-Z0-9]+)_([0-9]+\.[0-9]+)_(-?[0-9]+)", label)
    if match is None:
        raise ValueError(f"pass points= for worker label {label!r}")
    process, vdd, temperature = match.groups()
    return CornerPoint(process, {"vdd": float(vdd)}, int(temperature))


def _point_result(point: CornerPoint) -> dict:
    row = {
        "corner_id": point.corner_id,
        "process": point.process,
        "supply_v": point.supply_v,
        "temperature_c": point.temperature_c,
        **unit_report_fields(point),
        "status": "pass",
        "runtime_s": 1.0,
        "measurements": [],
        "diagnostics": [],
        "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
        "monte_carlo": monte_carlo_report(point),
    }
    if point.variant is not None:
        row["variant"] = point.variant
    if point.supply_waveforms:
        row["supply_waveforms"] = {rail: {} for rail in point.supply_waveforms}
    return row


def sim_report(corner_ids=None, *, points=None, **environment) -> str:
    """Render submitted points, optionally under the worker's own labels."""
    if points is None:
        corner_ids = ("tt_1.800_27",) if corner_ids is None else tuple(corner_ids)
        points = [_fixture_point(label) for label in corner_ids]
    rows = [_point_result(point) for point in points]
    if corner_ids is not None:
        for row, label in zip(rows, corner_ids, strict=True):
            row["corner_id"] = label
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
