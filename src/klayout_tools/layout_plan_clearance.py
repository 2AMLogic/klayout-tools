"""The clearance a generated device group claims from its neighbours, which
``layout_plan_execute`` turns into default row spacing and inter-row margins."""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number


def group_clearance_um(generator_report: dict[str, Any]) -> float:
    """Extract the clearance a generated group claims from its neighbours:
    ``generator_report.drc_hints.foreign_clearance_um`` when the report
    declares a usable one, else ``drc_hints.min_spacing_um``.

    Mirrors ``gen_compose._parse_drc_hints`` / ``_declared_clearance_um``
    (#2638) so the gap ``layout_plan_execute`` derives is the same number
    ``gen_compose``'s own "closer than declared drc_hints.*" advisory checks
    it against, and an absent/unusable value means the same thing in both:
    "no clearance claimed" (``0.0``), never an error. The two hints differ
    for ``cap_array`` / ``res_array``, whose ``min_spacing_um`` is the
    caller-chosen intra-array pitch rather than a keep-out radius; reading it
    here would push every neighbour of a wide-pitch array that far away.
    """
    drc_hints = generator_report.get("drc_hints")
    if not isinstance(drc_hints, dict):
        return 0.0
    for hint in ("foreign_clearance_um", "min_spacing_um"):
        clearance = drc_hints.get(hint)
        if is_finite_number(clearance):
            return max(0.0, float(clearance))
    return 0.0
