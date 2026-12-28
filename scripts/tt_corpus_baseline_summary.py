"""Summarize the Tiny Tapeout Phase 2 and wide synthesis baselines."""

from __future__ import annotations

import math
from collections import Counter
from decimal import Decimal
from fractions import Fraction

# A reason is filed under the first category whose prefix it starts with.
EXCLUSION_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("analog pins declared", "analog pins declared"),
    ("source fetch failed", "pinned archive unavailable"),
    ("no readable license", "no readable license"),
    ("no license at the pinned commit", "no readable license"),
    ("missing Phase 1 manifest", "manifest not ingested"),
    ("manifest identity", "manifest mismatch"),
    ("expected one project info.yaml", "no project info.yaml"),
    ("info.yaml must contain a project mapping", "invalid project metadata"),
    ("info.yaml must declare top_module", "no top module in project metadata"),
    ("info.yaml must declare source_files", "no source files in project metadata"),
    ("declared source missing from archive", "declared source missing from archive"),
    ("incomplete area_um2", "mapped cell without Liberty area"),
    ("klt synthesize exit", "synthesis failed"),
)


def distribution(values: list[float]) -> dict[str, float | int] | None:
    """Min, quartiles, median and max of the measured values.

    A quartile at probability p is read at position p x (N - 1) of the sorted
    values, interpolated linearly over the decimal values as they are
    published, so the result is the number a reader computes from the file
    and carries no binary rounding noise. ``None`` when nothing was measured.
    """
    ordered = sorted(values)
    if not ordered:
        return None

    def quantile(p: Fraction) -> float:
        position = p * (len(ordered) - 1)
        low = math.floor(position)
        high = low + (position > low)
        weight = position - low
        lower, upper = Decimal(repr(ordered[low])), Decimal(repr(ordered[high]))
        return float(lower + (upper - lower) * weight.numerator / weight.denominator)

    return {
        "n": len(ordered),
        "min": ordered[0],
        "q1": quantile(Fraction(1, 4)),
        "median": quantile(Fraction(1, 2)),
        "q3": quantile(Fraction(3, 4)),
        "max": ordered[-1],
    }


def exclusion_category(reason: str) -> str:
    for prefix, category in EXCLUSION_CATEGORIES:
        if reason.startswith(prefix):
            return category
    return "other"


def exclusions_by_reason(rows: list[dict]) -> dict[str, int]:
    counts = Counter(
        exclusion_category(row["exclusion_reason"])
        for row in rows
        if "exclusion_reason" in row
    )
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def summarize(
    sample: dict, rows: list[dict], pins: dict | None, openroad: str | None = None
) -> dict:
    """The report: the published Phase 2 shape, or the wide shape for a sample
    that lists ``shuttles``."""
    measured = sum("instance_count" in row for row in rows)
    if "shuttles" not in sample:
        timed = sum("worst_slack_ns" in row for row in rows)
        return {
            "schema_version": 1,
            "shuttle": sample["id"],
            "total": len(rows),
            "measured": measured,
            "excluded": len(rows) - measured,
            "timing_measured": timed,
            "timing_excluded": measured - timed,
            "pins": {**pins, "openroad": openroad} if openroad else pins,
            "designs": rows,
        }
    proven = [row for row in rows if "instance_count" in row]
    return {
        "schema_version": 1,
        "shuttles": list(
            dict.fromkeys(row.get("shuttle", sample["id"]) for row in rows)
        ),
        "total": len(rows),
        "measured": measured,
        "excluded": len(rows) - measured,
        "distribution": {
            "instance_count": distribution([row["instance_count"] for row in proven]),
            "area_um2": distribution([row["area_um2"] for row in proven]),
        },
        "exclusions_by_reason": exclusions_by_reason(rows),
        "pins": pins,
        "designs": rows,
    }
