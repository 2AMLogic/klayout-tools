"""Expected ``environment.sdf`` receipts for report assertions."""

from __future__ import annotations

from typing import Any

from helpers.artifact_envelope import env as _envelope


def annotated_1ns(total: int, non_zero: int) -> dict[str, Any]:
    """``environment.sdf`` of a clean 1 ns annotation: nothing dropped, and
    (issue #7983) the SDF's ``TIMESCALE`` equal to the unit its delays were
    applied in. ``total``/``non_zero`` are the fixture's ``INTERCONNECT``
    entries and how many of them carry a delay (issue #11383)."""
    return {
        "file": _envelope(None, "external"),
        "corner": "typ",
        "entries": "all",
        "annotated": True,
        "partial": False,
        "dropped": {},
        "interconnect_delays": {
            "total": total,
            "non_zero": non_zero,
            "unclassified": 0,
        },
        "model_path_delays_in_force": None,
        "timescale": "1ns",
        "time_unit": "1ns",
    }
