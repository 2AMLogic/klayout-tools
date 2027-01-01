"""LEF text emission for ``klt lef-abstract`` (:mod:`klayout_tools.lef_abstract`):
:func:`_polygon_to_um_shape` (merged region polygon -> the writer's shape
dict), :func:`_decompose_pin_polygon` (a matched drawn pin polygon -> the
exact PORT geometry, issue #10897), :func:`_write_lef`, the coordinate
formatters it uses, :func:`dedupe_emission`, which reduces the candidate
shapes to one statement per distinct shape before they are written and
counted (issue #10113), and :func:`antenna_statements`, the ``ANTENNA*``
lines a pin's resolved ``antenna`` block writes (issue #11330).

Extracted as pure moves from ``lef_abstract.py`` (issues #9153, #10113) so
that file, pinned by ``file-size-baseline.json``'s ratchet, does not grow.
``lef_abstract`` imports ``_write_lef`` and ``_polygon_to_um_shape`` back by
name, so tests that monkeypatch ``lef_abstract._write_lef`` or import
``lef_abstract._polygon_to_um_shape`` are unaffected. The writer takes the verb's
``error`` exception class as a parameter (mirroring
:func:`klayout_tools._layout.load_layout` and the sibling
``lef_abstract_no_layout`` helpers) so this module never imports
``lef_abstract`` -- no import cycle.

The ``FOREIGN <macro> <x> <y>`` statement carries the macro's frame shift
(issue #9153): the point in the source GDS cell that the macro-local origin
(the lower-left corner of the ``SIZE`` box) sits on -- the same shift every
emitted ``PIN``/``OBS`` coordinate already received. A reader that honours
``FOREIGN`` lands the GDS content on the placed ``SIZE`` box; the ``0 0`` the
writer used to emit unconditionally lands a block drawn away from the origin
``(x, y)`` off it, silently. See ``docs/cli/lef-abstract.md``, "GDS frame
alignment".
"""

from __future__ import annotations

from typing import Any


def _rect_line(x0: float, y0: float, x1: float, y1: float) -> str:
    coords = " ".join(_fmt_num(v) for v in (x0, y0, x1, y1))
    return f"        RECT {coords} ;"


def _fmt_num(value: float) -> str:
    """Format a micrometre coordinate for LEF text: fixed 4-decimal
    precision -- e.g. ``1.5`` -> ``"1.5000"``, ``0.375`` -> ``"0.3750"``.
    A trailing run of zeros is harmless LEF syntax; fixed precision (rather
    than trimming) keeps every emitted coordinate the same width and avoids
    ever emitting a bare integer token some LEF readers are stricter about."""
    return f"{value:.4f}"


def _polygon_points_um(polygon: Any, dbu_um: float) -> list[list[float]]:
    """Convert one ``kdb.Polygon`` into its ``[[x, y], ...]`` micrometre
    point list, using :meth:`kdb.Polygon.to_simple_polygon` to resolve any
    hole into a single, self-touching point list."""
    simple = polygon.to_simple_polygon()
    return [
        [round(pt.x * dbu_um, 6), round(pt.y * dbu_um, 6)] for pt in simple.each_point()
    ]


def written_units(value_um: float) -> int:
    """``value_um`` as the LEF states it: the four decimals :func:`_fmt_num`
    writes, as a whole number of 0.0001 um."""
    return int(_fmt_num(value_um).replace(".", ""))


def _polygon_to_um_shape(polygon: Any, dbu_um: float) -> dict[str, Any]:
    """Convert one merged (dbu-space) ``kdb.Polygon`` into a plain,
    um-scaled shape dict -- ``rect`` for a simple axis-aligned box, else
    ``polygon`` (using :meth:`kdb.Polygon.to_simple_polygon` to resolve any
    hole left by a pin-port subtraction into a single, self-touching point
    list -- an acceptable simplification for an *abstract* view, see
    ``docs/cli/lef-abstract.md``, "Obstructions"). Moved here unchanged from
    ``lef_abstract.py`` (issue #10113) so that file does not grow;
    ``lef_abstract`` imports it back by name."""
    if polygon.is_box():
        bbox = polygon.bbox()
        return {
            "kind": "rect",
            "rect_um": [
                round(bbox.left * dbu_um, 6),
                round(bbox.bottom * dbu_um, 6),
                round(bbox.right * dbu_um, 6),
                round(bbox.top * dbu_um, 6),
            ],
        }
    return {"kind": "polygon", "points_um": _polygon_points_um(polygon, dbu_um)}


def _rect_tuple(box: Any) -> tuple[int, int, int, int]:
    """``(left, bottom, right, top)`` of a dbu ``kdb.Box`` -- the pin
    report's rectangle form (``rects_dbu``)."""
    return (box.left, box.bottom, box.right, box.top)


def _decompose_pin_polygon(
    polygon: Any,
) -> tuple[list[tuple[int, int, int, int]], list[Any]]:
    """Split one placed, macro-local drawn pin polygon into the geometry
    that represents it exactly (issue #10897): ``(rects, polygons)``.

    When every piece of the polygon's horizontal-trapezoid decomposition is
    a rectangle, the polygon *is* those rectangles -- a box, an L, a
    notched shape, a guard ring (hole included: the pieces never cover it)
    -- so the ``PORT`` and the OBS subtraction use the same drawn metal and
    ``rects_um`` / ``rects_dbu`` keep their shape. Any other polygon
    (45-degree metal) has no exact rectangular decomposition and is returned
    whole, to be emitted as one ``POLYGON``. Neither path ever returns the
    bounding box, which would offer the router metal that is not drawn.
    """
    import klayout.db as kdb

    pieces = list(polygon.decompose_trapezoids(kdb.Polygon.TD_htrapezoids))
    if all(piece.is_box() for piece in pieces):
        return [_rect_tuple(piece.bbox()) for piece in pieces], []
    return [], [polygon]


def _shape_statement(shape: dict[str, Any]) -> str:
    """The line ``_write_lef`` emits for one OBS ``shape`` -- ``RECT`` for
    the ``rect`` kind, ``POLYGON`` otherwise. :func:`dedupe_emission` keys
    on this text, so two shapes are the same statement exactly when they
    would be written as the same line."""
    if shape["kind"] == "rect":
        return _rect_line(*shape["rect_um"])
    coords = " ".join(f"{_fmt_num(x)} {_fmt_num(y)}" for x, y in shape["points_um"])
    return f"        POLYGON {coords} ;"


def _polygon_statement(points_um: list[list[float]]) -> str:
    """The ``POLYGON`` line ``_write_lef`` emits for one PORT polygon."""
    return _shape_statement({"kind": "polygon", "points_um": points_um})


def _first_occurrences(statements: list[str]) -> list[int]:
    """Indices of each distinct statement's first occurrence, in order."""
    seen: set[str] = set()
    kept: list[int] = []
    for index, statement in enumerate(statements):
        if statement not in seen:
            seen.add(statement)
            kept.append(index)
    return kept


#: Decimals every ``ANTENNA*`` area is written with, matching the shipped
#: sky130 and gf180mcu LEFs (``ANTENNAGATEAREA 0.247500 ;``).
ANTENNA_AREA_DECIMALS = 6


def antenna_statements(block: dict[str, Any] | None) -> list[str]:
    """The ``ANTENNA*`` statements of one resolved pin's ``antenna`` block
    (issue #11330), without indentation or the terminating ``;`` -- the form
    :func:`_write_lef` emits inside the ``PIN``. A zero area writes nothing
    (a reader treats an absent statement as zero), as in the shipped LEFs;
    a block that was not computed writes nothing."""
    if not block or block.get("status") != "computed":
        return []
    statements: list[str] = []
    for keyword, total, by_layer in (
        ("ANTENNAGATEAREA", "gate_area_um2", "gate_area_by_layer"),
        ("ANTENNADIFFAREA", "diff_area_um2", "diff_area_by_layer"),
    ):
        # An empty per-layer list: one unqualified value for every layer.
        for entry in block[by_layer] or [{"area_um2": block[total]}]:
            statements.extend(_antenna_statement(keyword, entry))
    for entry in block["partial_metal_area_um2"]:
        statements.extend(_antenna_statement("ANTENNAPARTIALMETALAREA", entry))
    for entry in block.get("partial_metal_side_area_um2", []):
        if entry["area_um2"] is not None:
            statements.extend(_antenna_statement("ANTENNAPARTIALMETALSIDEAREA", entry))
    return statements


def _antenna_statement(keyword: str, entry: dict[str, Any]) -> list[str]:
    """``[statement]`` for one area entry, ``LAYER``-qualified when the entry
    names a layer; ``[]`` for an area that rounds to zero."""
    text = f"{entry['area_um2']:.{ANTENNA_AREA_DECIMALS}f}"
    if float(text) <= 0:
        return []
    layer = f" LAYER {entry['layer']}" if "layer" in entry else ""
    return [f"{keyword} {text}{layer}"]


def dedupe_emission(
    pins_report: list[dict[str, Any]],
    obs_report: list[tuple[str, list[dict[str, Any]]]],
) -> tuple[list[dict[str, Any]], list[tuple[str, list[dict[str, Any]]]], int]:
    """Issue #10113: reduce the candidate emission to one statement per
    distinct shape, and count what was dropped.

    A port's metal is often drawn on several GDS datatypes that map to one
    LEF layer, so the pin search matches the same box once per datatype; and
    two shapes whose coordinates differ in the database can agree at the
    writer's four-decimal precision. Both used to be written -- and counted
    -- once per copy. Identity is the emitted statement itself
    (:func:`_rect_line` for a pin rectangle, :func:`_shape_statement` for an
    OBS shape, so the shape kind is part of it), scoped to one ``PORT`` (one
    ``pins_report`` entry) or one OBS layer: an equal statement on another
    port or layer is independently meaningful and is kept. First-occurrence
    order is preserved.

    Returns ``(pins_report, obs_report, duplicate_shapes_dropped)`` -- new
    lists; each pin entry is a copy whose parallel ``rects_um`` /
    ``rects_dbu`` hold the retained rectangles and whose ``polygons_um`` (when
    present) holds the retained polygons; the count is the number of repeated
    PIN and OBS statements suppressed. Shapes the OBS region union already
    combined never reach this function and are not counted.
    """
    kept_pins: list[dict[str, Any]] = []
    dropped = 0
    for pin in pins_report:
        rects_um = pin["rects_um"]
        keep = _first_occurrences([_rect_line(*rect) for rect in rects_um])
        dropped += len(rects_um) - len(keep)
        kept_pin = {
            **pin,
            "rects_um": [rects_um[index] for index in keep],
            "rects_dbu": [pin["rects_dbu"][index] for index in keep],
        }
        if "polygons_um" in pin:
            polygons_um = pin["polygons_um"]
            keep_polygons = _first_occurrences(
                [_polygon_statement(points) for points in polygons_um]
            )
            dropped += len(polygons_um) - len(keep_polygons)
            kept_pin["polygons_um"] = [polygons_um[index] for index in keep_polygons]
        kept_pins.append(kept_pin)
    kept_obs: list[tuple[str, list[dict[str, Any]]]] = []
    for lef_layer, shapes in obs_report:
        keep = _first_occurrences([_shape_statement(shape) for shape in shapes])
        dropped += len(shapes) - len(keep)
        kept_obs.append((lef_layer, [shapes[index] for index in keep]))
    return kept_pins, kept_obs, dropped


def _write_lef(
    *,
    output_path: str,
    macro_name: str,
    macro_class: str,
    symmetry: list[str],
    width_um: float,
    height_um: float,
    foreign_um: tuple[float, float],
    pin_groups: list[list[dict[str, Any]]],
    obs: list[tuple[str, list[dict[str, Any]]]],
    error: type[Exception],
) -> None:
    """Write the ``MACRO`` abstract as LEF text to ``output_path``.

    ``foreign_um`` is the ``FOREIGN`` point in micrometres. Raises ``error``
    (the caller's exception class) when the file cannot be written. Every
    supplied shape is written as given: the caller passes the output of
    :func:`dedupe_emission`, so what the file carries is what the report
    counts."""
    lines: list[str] = [
        "VERSION 5.7 ;",
        'BUSBITCHARS "[]" ;',
        'DIVIDERCHAR "/" ;',
        "",
        f"MACRO {macro_name}",
        f"  CLASS {macro_class} ;",
        f"  FOREIGN {macro_name} {_fmt_num(foreign_um[0])} {_fmt_num(foreign_um[1])} ;",
        "  ORIGIN 0 0 ;",
        f"  SIZE {_fmt_num(width_um)} BY {_fmt_num(height_um)} ;",
    ]
    if symmetry:
        lines.append(f"  SYMMETRY {' '.join(symmetry)} ;")

    for group in pin_groups:
        name = group[0]["name"]
        lines.append(f"  PIN {name}")
        lines.append(f"    DIRECTION {group[0]['direction']} ;")
        lines.append(f"    USE {group[0]['use']} ;")
        # Issue #11330: the PIN's antenna areas, where `--antenna` computed
        # them -- one statement per line, after USE and before the PORTs,
        # where the shipped sky130 and gf180mcu LEFs carry theirs.
        for statement in antenna_statements(group[0].get("antenna")):
            lines.append(f"    {statement} ;")
        for pin in (pin for pin in group if pin["rects_um"] or pin.get("polygons_um")):
            lines += ["    PORT", f"      LAYER {pin['lef_layer']} ;"]
            lines += [_rect_line(*rect) for rect in pin["rects_um"]]
            lines += [
                _polygon_statement(points) for points in pin.get("polygons_um", [])
            ]
            lines.append("    END")
        lines.append(f"  END {name}")

    for lef_layer, shapes in obs:
        if not shapes:
            continue
        lines.append("  OBS")
        lines.append(f"    LAYER {lef_layer} ;")
        for shape in shapes:
            lines.append(_shape_statement(shape))
        lines.append("  END")

    lines.append(f"END {macro_name}")
    lines.append("END LIBRARY")

    try:
        with open(output_path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError as exc:
        raise error(f"could not write LEF abstract '{output_path}': {exc}") from exc
