"""Per-pin helpers for ``klt lef-abstract``: the report's ``pins[]`` array,
grouping resolved ``pins_report`` entries that share a name into one LEF
``PIN`` (issue #8336), the ``unroutable_pins[]`` echo over them (issue #464),
and the oversize-port warning a matched drawn shape raises (issue #4283).
Kept out of ``lef_abstract.py`` so that file, pinned by
``file-size-baseline.json``'s ratchet, does not grow.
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
            "polygons_um": pin["polygons_um"],
            "obs_covering_layers": pin["obs_covering_layers"],
        }
        for pin in pins_report
    ]


def warn_oversize_pin_shapes(
    pin: dict[str, Any],
    extents_dbu: list[tuple[int, int, int, int]],
    dbu_um: float,
    warnings: list[str],
) -> None:
    """Warn (never drop) when a matched drawn shape's extent exceeds the
    pin's declared ``width_um``/``height_um`` (issue #4283). Each entry of
    ``extents_dbu`` is one whole matched shape's ``(left, bottom, right,
    top)``, not a piece of its PORT: splitting a shape into PORT rectangles
    must not silence the warning (issue #10897)."""
    width_um = pin.get("width_um")
    height_um = pin.get("height_um")
    if width_um is None and height_um is None:
        return
    tol_um = dbu_um
    for x0, y0, x1, y1 in extents_dbu:
        w_um = (x1 - x0) * dbu_um
        h_um = (y1 - y0) * dbu_um
        if (width_um is not None and w_um > width_um + tol_um) or (
            height_um is not None and h_um > height_um + tol_um
        ):
            warnings.append(
                f"pin '{pin['name']}': PORT rectangle "
                f"({round(x0 * dbu_um, 6)}, {round(y0 * dbu_um, 6)}, "
                f"{round(x1 * dbu_um, 6)}, {round(y1 * dbu_um, 6)}) um is larger "
                f"than the declared {width_um} x {height_um} um pin size"
            )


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
