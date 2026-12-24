"""Per-pin helpers for ``klt lef-abstract`` that work on the resolved
``pins_report`` entries alone: the report's ``pins[]`` array, grouping
same-named socket pins into one LEF ``PIN`` (issue #8336) and the
``unroutable_pins[]`` echo (issue #464). Kept out of ``lef_abstract.py`` so
that file, pinned by ``file-size-baseline.json``'s ratchet, does not grow.
"""

from __future__ import annotations

from typing import Any


def report_pins(pins_report: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The report's ``pins[]`` array: the public subset of each resolved pin
    entry, in ``pins_report``'s own (name-sorted) order. Moved here unchanged
    from ``lef_abstract.py`` (issue #10902) so that file does not grow;
    ``obs_covering_layers`` is set on each entry beforehand by
    :func:`~klayout_tools.lef_abstract_obs_access.report_obs_coverage`."""
    return [
        {
            "name": pin["name"],
            "direction": pin["direction"],
            "use": pin["use"],
            "layer": pin["lef_layer"],
            # Issue #2839: the descriptor's declared GDS (layer,
            # datatype), so a consumer can match this PIN against the
            # same pin's `klt socket-check` port facts.
            "gds_layer": pin["gds_layer"],
            "geometry_source": pin["geometry_source"],
            "rects_um": pin["rects_um"],
            "obs_covering_layers": pin["obs_covering_layers"],
        }
        for pin in pins_report
    ]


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
