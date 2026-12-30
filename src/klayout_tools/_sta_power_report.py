"""``klt sta``'s power fields: the total, its internal / switching / leakage
terms and the by-group split (issues #3744 and #11113).

The four terms come from the session's own ``-metrics`` file, written by
``report_power_metric`` -- the same ``power__total`` that
``estimated_power_mw`` rounds. The by-group split is not among those metrics,
so it is read from ``report_power -format json`` on stdout, between two
markers. Both sources are in watts (measured on OpenROAD 26Q3-1510, where
``set_cmd_units -power mW`` leaves the JSON unchanged); the response is in mW.
"""

from __future__ import annotations

import json
from typing import Any

from ._jsonnum import is_finite_number
from ._power_activity import power_basis_block
from ._sta_activity_file import activity_file_basis
from ._sta_request_diag import extract_block

POWER_GROUPS_BEGIN = "===KLT_STA_POWER_GROUPS_BEGIN==="
POWER_GROUPS_END = "===KLT_STA_POWER_GROUPS_END==="

_TERMS = ("internal", "switching", "leakage", "total")
#: The rows ``report_power`` prints besides ``Total``, which is not repeated
#: in ``by_group``: the ``-metrics`` terms carry it at higher precision.
_GROUPS = ("Sequential", "Combinational", "Clock", "Macro", "Pad")


def report_lines() -> list[str]:
    """The session's power reports: the ``-metrics`` terms, then the
    marker-delimited by-group report. The latter is ``catch``-wrapped: an
    engine without ``report_power -format json`` leaves an empty block
    (``by_group: null``) instead of failing the run."""
    return [
        "report_power_metric",
        f'puts "{POWER_GROUPS_BEGIN}"',
        "catch {report_power -format json} klt_group_report_error",
        f'puts "{POWER_GROUPS_END}"',
    ]


def response_fields(
    metrics: dict[str, Any],
    stdout: str,
    power_activity: dict[str, Any] | None,
    has_spef: bool,
    clock_period_ns: float | None = None,
) -> dict[str, Any]:
    """One corner session's ``estimated_power_mw``, ``power_basis`` and
    ``power_breakdown_mw``, in response order."""
    total_w = metrics.get("power__total")
    breakdown: dict[str, Any] = {
        term: _milliwatts(
            metrics.get("power__total" if term == "total" else f"power__{term}__total")
        )
        for term in _TERMS
    }
    breakdown["by_group"] = _parse_groups(stdout)
    basis = power_basis_block(power_activity, has_spef)
    if power_activity and "file" in power_activity:  # issue #12032
        assert clock_period_ns is not None
        basis.update(
            activity_file_basis(power_activity["file"], stdout, clock_period_ns)
        )
    return {
        "estimated_power_mw": (
            round(total_w * 1000, 4) if total_w is not None else None
        ),
        # Issue #3744: the assumptions behind that figure.
        "power_basis": basis,
        # Issue #11113: what it consists of.
        "power_breakdown_mw": breakdown,
    }


def _milliwatts(watts: Any) -> float | None:
    """``watts`` in mW, or ``None`` when the engine gave no finite number.

    Kept to 12 significant digits, which drops the float noise of the
    multiplication and no digit the engine printed. Never rounded to fixed
    decimals: a leakage of 1e-8 mW would then read ``0.0``."""
    if not is_finite_number(watts):
        return None
    return float(f"{watts * 1000:.12g}")


def _parse_groups(stdout: str) -> dict[str, dict[str, float | None]] | None:
    """The ``by_group`` object from the marked block, or ``None`` when the
    block is absent or does not hold a JSON object with all five groups.
    Engine warnings may precede the object inside the block."""
    block = extract_block(stdout, POWER_GROUPS_BEGIN, POWER_GROUPS_END)
    if block is None:
        return None
    lines = [line.strip() for line in block.splitlines()]
    if "{" not in lines:
        return None
    text = "\n".join(lines[lines.index("{") :])
    try:
        report, _ = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return None
    if not all(isinstance(report.get(group), dict) for group in _GROUPS):
        return None
    return {
        group.lower(): {term: _milliwatts(report[group].get(term)) for term in _TERMS}
        for group in _GROUPS
    }
