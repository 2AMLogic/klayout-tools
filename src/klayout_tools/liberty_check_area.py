"""Compare Liberty cell areas with their LEF macro dimensions."""

from __future__ import annotations

import math
from decimal import Context, Decimal, InvalidOperation, Overflow, localcontext
from typing import Any

from .liberty_check_tables import Findings, Where, finding


def check_area(
    area: str | None,
    macro: dict[str, Any],
    path: str,
    where: Where,
    lef: str,
    tolerance: Decimal,
    findings: Findings,
) -> dict[str, Any]:
    """Compare the cell's ``area`` with the MACRO's ``SIZE`` (width x
    height); the record of both, with a finding when they differ by more
    than ``tolerance`` of the LEF area.

    Liberty states no area unit; the comparison holds when ``area`` is in
    square micrometres, as a LEF ``SIZE`` is. A side that is missing -- a
    cell with no ``area``, one that is not a finite number, a MACRO with no
    ``SIZE`` or one whose product is zero or non-finite -- is recorded as
    ``None`` and is never a match.
    """
    declared, liberty_area = _finite_area(area) or (None, None)
    record = {"liberty": liberty_area, "lef": None}
    if macro["size_literals"] is None:
        return record

    try:
        width, height = map(Decimal, macro["size_literals"])
        # Reserve enough digits for the exact SIZE product and for adding
        # its tolerance margin, including the gap between their exponents.
        precision = (
            len(width.as_tuple().digits)
            + len(height.as_tuple().digits)
            + len(tolerance.as_tuple().digits)
            + abs(tolerance.adjusted())
            + 2
        )
        with localcontext(Context(prec=precision)):
            size = width * height
            lef_area = float(size)
            if not lef_area or not math.isfinite(lef_area):
                return record
            record["lef"] = lef_area
            if declared is None:
                return record
            margin = abs(size) * tolerance
            if size - margin <= declared <= size + margin:
                return record
            relative = (declared - size) / size
            difference = f"{relative:+.2%}"
            if difference in ("+0.00%", "-0.00%"):
                difference = f"{relative * 100:+.3g}%"
    except (InvalidOperation, Overflow):
        return record

    message = (
        f"{where.label}: area {declared} differs from LEF MACRO "
        f"'{macro['name']}' SIZE {width} x {height} = {size} um^2 "
        f"by {difference} (tolerance {tolerance:.2%})"
    )
    findings.append(
        finding(
            "lef_area_mismatch",
            message,
            path,
            where,
            lef=lef,
            liberty_area=liberty_area,
            lef_area=lef_area,
        )
    )
    return record


def _finite_area(declared: str | None) -> tuple[Decimal, float] | None:
    """Return the source decimal and its finite JSON number."""
    if declared is None:
        return None
    try:
        rounded = float(declared)
        value = Decimal(declared)
    except (InvalidOperation, ValueError):
        return None
    return (value, rounded) if math.isfinite(rounded) else None
