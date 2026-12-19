"""Per-pin helpers for ``klt lef-abstract`` that work on the resolved
``pins_report`` entries alone: grouping same-named socket pins into one LEF
``PIN`` (issue #8336) and the ``unroutable_pins[]`` echo (issue #464). Kept
out of ``lef_abstract.py`` so that file, pinned by
``file-size-baseline.json``'s ratchet, does not grow.
"""

from __future__ import annotations

from typing import Any


def unroutable_pins(pins_report: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Issue #464's top-level ``unroutable_pins[]`` echo: every emitted pin
    with ``geometry_source: "none"`` (no ``PORT`` at all), paired with its
    original *declared* GDS ``(layer, datatype)`` -- the same information
    the per-pin ``warnings[]`` string already reports in prose, promoted to
    a structured, programmatically-checkable field. Name-sorted, matching
    ``pins_report``'s own sort order. Each entry's own ``gds_layer`` is used,
    so a repeated pin name reports the right layer (issue #8336)."""
    return [
        {"name": pin["name"], "layer": list(pin["gds_layer"])}
        for pin in pins_report
        if pin["geometry_source"] == "none"
    ]


def group_pins_by_name(
    pins_report: list[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """Group ``pins_report`` entries that share a name, in order (issue
    #8336): a net tied at two edges is two socket entries with one name, and
    LEF allows one ``PIN`` per name, so each group becomes one ``PIN`` with
    one ``PORT`` per entry. Entries that disagree on ``direction``/``use``
    cannot share a ``PIN`` and raise :class:`ValueError` (the caller maps it
    to ``LefAbstractError``, CLI exit 1, before any file is written)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for pin in pins_report:
        groups.setdefault(pin["name"], []).append(pin)
    for name, group in groups.items():
        for field in ("direction", "use"):
            values = list(dict.fromkeys(pin[field] for pin in group))
            if len(values) > 1:
                raise ValueError(
                    f"pin '{name}' is declared {len(group)} times with "
                    f"conflicting {field.upper()} ({', '.join(values)}); "
                    "same-named socket pins become one LEF PIN and must agree"
                )
    return list(groups.values())
