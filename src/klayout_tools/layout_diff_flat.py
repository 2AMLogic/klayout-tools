"""Hierarchy-insensitive comparison for ``klt diff --flattened`` (issue #5729).

Answers "do these two streams hold the same drawn geometry, however it is
partitioned into cells?" -- the question the default cell-by-cell
:func:`klayout_tools.layout_diff.diff_report` deliberately cannot answer,
because it never ignores cell names.

Four independent checks, all taken on the instance-placed (flattened) content
under the comparison roots (``--top``, else every top cell):

* **per-layer XOR** -- each side's polygon-bearing shapes on a layer/datatype
  are merged into a ``Region``; the two regions are XOR-ed and the result's
  polygon count and area are reported (an empty XOR is ``0``, never absent);
* **drawn layer/datatype set** -- the pairs that carry polygon-bearing
  geometry on each side, reported as its own field so a layer present in one
  stream only is visible as itself and not merely as a non-empty XOR. The
  layer set is the *union* of both streams' pairs, never one side's;
* **flattened bounding box** of the drawn geometry;
* **labels** -- ``Region`` ignores text, so text is compared by its own walk,
  keyed by ``(layer, texttype)``, and never counts toward the drawn set.

**Database units** (issues #9949 and #9953). Equal units are compared as they
are. When they differ, label positions -- geometry by this mode's own
definition -- are compared in microns. Polygons and bounding boxes are
resampled onto the greatest grid both units land on exactly, each taken as a
decimal: the finer unit when the coarser one is a whole multiple of it (1 nm
against 0.5 nm), else one both share (0.001 and 0.0025 um meet at 0.0005 um).
The XOR is skipped when there is no such grid. The default mode treats a
different ``dbu`` as a difference in itself.

**Integer placements** (issue #9963). Where every instance under the roots
only translates, turns by a multiple of 90 degrees or mirrors, each shape's
placement is an integer transform. A path-free layer can use KLayout's faster
native scan when its placed source coordinates fit signed 32-bit storage.

**Boolean limits** (issue #9956). Before any region boolean runs, each side's
flattened bounding box is checked as drawn and on the comparison grid. Every
extreme must lie one unit inside the signed 32-bit range, and no axis may
span more than ``2**31 - 1`` units. The combined bounds of both operands on
each layer must also fit that span on the comparison grid. Beyond these
limits the XOR is skipped with null metrics and a skip reason. Drawn layers,
labels and bounding boxes are still compared.

Pure library; the CLI adapter is :mod:`klayout_tools.cli.diff_cmd`.
"""

from __future__ import annotations

import math
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from typing import Any, NamedTuple

from ._layout import load_layout
from ._layout_diff_gds_paths import ImplicitCaps, implicit_path_caps
from ._layout_diff_native import (
    ExactLayers,
    exact_placement_layers,
    native_layer,
    native_region,
    region_bounds,
)
from ._layout_diff_placement import (
    Bounds,
    Coordinate,
    LabelKey,
    grid_placement,
    placed_polygon,
)
from ._region_limits import BOOLEAN_COORD_MAX, BOOLEAN_COORD_MIN, BOOLEAN_SPAN_MAX
from .layout_diff import LayoutDiffError

LayerKey = tuple[int, int]

#: The per-layer XOR was skipped: a database unit is not a positive finite
#: number, so there is no grid to share. Earlier versions reported it for
#: every ratio that was not a whole number; the token is kept.
XOR_SKIP_NON_INTEGER_RATIO = "non_integer_dbu_ratio"

#: The per-layer XOR was skipped because the flattened geometry lies outside
#: the coordinate range KLayout's region booleans support.
XOR_SKIP_BOOLEAN_RANGE = "boolean_coordinate_range"


class _ComparisonGrid(NamedTuple):
    """The database unit the comparison is taken on."""

    dbu_um: Fraction
    #: Each side's integer coordinates are multiplied by this to reach it.
    factor_a: int
    factor_b: int


def _decimal_dbu(dbu: float) -> Decimal | None:
    """The exact decimal ``dbu`` stands for; ``None`` unless positive and finite."""
    if not (math.isfinite(dbu) and dbu > 0):
        return None
    # GDS readback can move a simple decimal by one float step, such as
    # 0.025 becoming 0.024999999999999998. Keep the full readback precision
    # when a shorter decimal is farther away.
    candidate = format(dbu, ".15g")
    rounded = float(candidate)
    if math.isfinite(rounded) and math.nextafter(dbu, rounded) == rounded:
        return Decimal(candidate)
    return Decimal(str(dbu))


def _comparison_grid(dbu_a: float, dbu_b: float) -> _ComparisonGrid | None:
    """The greatest grid both streams land on exactly, or ``None`` when there is none.

    Each unit is taken as a decimal; put on their least common scale as
    integers, their greatest common divisor is the grid. 0.001 and 0.0025 um
    meet at 0.0005 um, and 0.003 and 0.007 um at 0.001 um although 7/3 has no
    finite decimal form. Equal units share their own grid, as they are.
    """
    if dbu_a == dbu_b:
        if math.isfinite(dbu_a) and dbu_a > 0:
            return _ComparisonGrid(Fraction(str(dbu_a)), 1, 1)
        return None
    unit_a, unit_b = _decimal_dbu(dbu_a), _decimal_dbu(dbu_b)
    if unit_a is None or unit_b is None:
        return None
    num_a, den_a = unit_a.as_integer_ratio()
    num_b, den_b = unit_b.as_integer_ratio()
    scale = math.lcm(den_a, den_b)
    count_a, count_b = num_a * (scale // den_a), num_b * (scale // den_b)
    divisor = math.gcd(count_a, count_b)
    return _ComparisonGrid(
        Fraction(divisor, scale), count_a // divisor, count_b // divisor
    )


def _union_bounds(a: Bounds | None, b: Bounds | None) -> Bounds | None:
    if a is None or b is None:
        return a if b is None else b
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _fits_boolean_span(bounds: Bounds | None) -> bool:
    if bounds is None:
        return True
    left, bottom, right, top = bounds
    return right - left <= BOOLEAN_SPAN_MAX and top - bottom <= BOOLEAN_SPAN_MAX


def _fits_boolean_limits(bounds: Bounds | None) -> bool:
    """Check the bounds in Python integers before invoking any region boolean."""
    return bounds is None or (
        _fits_boolean_span(bounds)
        and all(BOOLEAN_COORD_MIN <= coord <= BOOLEAN_COORD_MAX for coord in bounds)
    )


def _xor_skip_reason(
    a: dict[str, Any], b: dict[str, Any], grid: _ComparisonGrid | None
) -> str | None:
    """Why the per-layer XOR cannot be taken, or ``None`` when it can."""
    if grid is None:
        return XOR_SKIP_NON_INTEGER_RATIO
    for info in (a, b):
        if not (
            _fits_boolean_limits(info["native_bbox"])
            and _fits_boolean_limits(info["bbox"])
        ):
            return XOR_SKIP_BOOLEAN_RANGE

    # The XOR result can span both operands even when each fits on its own.
    boxes_a, boxes_b = a["layer_bboxes"], b["layer_bboxes"]
    for key in boxes_a.keys() & boxes_b.keys():
        if not _fits_boolean_span(_union_bounds(boxes_a[key], boxes_b[key])):
            return XOR_SKIP_BOOLEAN_RANGE
    return None


def _roots(layout: Any, top: str | None, path: str) -> list[Any]:
    if top is None:
        return list(layout.top_cells())
    cell = layout.cell(top)
    if cell is None:
        raise LayoutDiffError(f"top cell not found in stream: {top} ({path})")
    return [cell]


def _layer_indexes(layout: Any) -> dict[LayerKey, int]:
    indexes = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        indexes[(info.layer, info.datatype)] = index
    return indexes


def _resampled_layer(
    roots: list[Any], index: int, factor: int, caps: dict[Any, ImplicitCaps]
) -> tuple[Any, int, Bounds | None, Counter[LabelKey]]:
    import klayout.db as kdb

    region = kdb.Region()
    count = 0
    bounds = None
    labels: Counter[LabelKey] = Counter()
    for root in roots:
        for item in root.begin_shapes_rec(index).each():
            shape = item.shape()
            placement = grid_placement(item, factor)
            if shape.is_text():
                text = shape.text
                x, y = placement.settled_point(text.x * factor, text.y * factor)
                labels[text.string, x, y] += 1
                continue
            drawn = placed_polygon(
                shape, placement, factor, caps.get(shape, (False, False))
            )
            if drawn is not None:
                polygon, extent = drawn
                count += 1
                bounds = _union_bounds(bounds, extent)
                if polygon is not None:
                    region.insert(polygon)
    return region, count, bounds, labels


def _layer_on_grid(
    roots: list[Any],
    index: int,
    factor: int,
    caps: dict[Any, ImplicitCaps],
    exact: ExactLayers | None,
    *,
    selected_root: bool,
) -> tuple[Any, int, Bounds | None, Counter[LabelKey], Bounds | None]:
    """One layer on the comparison grid, with its bounds in source units."""
    exact_outline = exact is None or index in exact.paths
    if exact is not None and not exact_outline and index not in exact.wide_coordinates:
        native = native_layer(roots, index, factor, selected_root=selected_root)
        if native is not None:
            return native

    region, count, bounds, labels = _resampled_layer(roots, index, factor, caps)
    if bounds is None:
        drawn = None
    elif exact_outline:
        # Paths and complex transforms can round differently in source units.
        # Source bounds only affect the report if the grid permits a boolean.
        drawn = (
            region_bounds(native_region(roots, index))
            if _fits_boolean_limits(bounds)
            else None
        )
    else:
        # Every placed vertex is an exact multiple of the scale factor.
        left, bottom, right, top = bounds
        drawn = left // factor, bottom // factor, right // factor, top // factor
    return region, count, bounds, labels, drawn


def _scan(
    layout: Any, path: str, top: str | None, resampling: tuple[int, Fraction] | None
) -> dict[str, Any]:
    """Flattened drawn regions, bounds and labels of one stream, keyed by layer."""
    roots = _roots(layout, top, path)
    regions: dict[LayerKey, Any] = {}
    shapes: dict[LayerKey, int] = {}
    labels: dict[LayerKey, Counter[LabelKey]] = {}
    layer_bboxes: dict[LayerKey, Bounds | None] = {}
    bbox = None
    native_bbox = None
    caps = implicit_path_caps(layout, path) if resampling is not None else {}
    # ``None`` sends every layer to the per-shape placement; same units never need it.
    exact = (
        ExactLayers(set(), set())
        if resampling is None
        else exact_placement_layers(layout, roots)
    )
    for key, index in _layer_indexes(layout).items():
        region, count, bounds, counter, native_bounds = _layer_on_grid(
            roots,
            index,
            resampling[0] if resampling is not None else 1,
            caps,
            exact,
            selected_root=top is not None,
        )
        if counter:
            labels[key] = counter
        if count:
            regions[key] = region
            shapes[key] = count
            layer_bboxes[key] = bounds
            bbox = _union_bounds(bbox, bounds)
            native_bbox = _union_bounds(native_bbox, native_bounds)
    return {
        "file": path,
        # The regions are lazy views over the layout's shapes: the layout must
        # outlive them or they silently read as empty.
        "layout": layout,
        "dbu_um": layout.dbu,
        "regions": regions,
        "shapes": shapes,
        "labels": labels,
        "bbox": bbox,
        "native_bbox": native_bbox,
        "layer_bboxes": layer_bboxes,
        "bbox_dbu_um": resampling[1] if resampling is not None else layout.dbu,
    }


def _merged_region(info: dict[str, Any], key: LayerKey) -> Any:
    import klayout.db as kdb

    region = info["regions"].get(key)
    if region is None:
        return kdb.Region()
    return region.merged()


def _layer_entry(
    key: LayerKey, a: dict[str, Any], b: dict[str, Any], grid: _ComparisonGrid | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "layer": key[0],
        "datatype": key[1],
        "shapes_a": a["shapes"].get(key, 0),
        "shapes_b": b["shapes"].get(key, 0),
    }
    if grid is None:  # the XOR is skipped: no grid or geometry beyond the limits
        entry.update(xor_polygon_count=None, xor_area_dbu2=None, xor_area_um2=None)
        entry["equivalent"] = False
        return entry

    xor = _merged_region(a, key) ^ _merged_region(b, key)
    xor.merge()
    area = xor.area()
    entry.update(
        xor_polygon_count=xor.count(),
        xor_area_dbu2=area,
        xor_area_um2=area * float(grid.dbu_um) ** 2,
    )
    entry["equivalent"] = xor.is_empty()
    return entry


def _labels_in_micrometres(info: dict[str, Any]) -> None:
    """Rekey labels in decimal micrometres when there is no common grid."""
    unit = Decimal(str(info["dbu_um"]))
    info["labels"] = {
        key: Counter(
            {(text, x * unit, y * unit): n for (text, x, y), n in counter.items()}
        )
        for key, counter in info["labels"].items()
    }


def _label_entry(
    key: LayerKey,
    a: dict[str, Any],
    b: dict[str, Any],
    limit: int,
    grid_dbu: Fraction | None,
) -> tuple[dict[str, Any], bool] | None:
    left = a["labels"].get(key, Counter())
    right = b["labels"].get(key, Counter())
    only_a = sorted((left - right).elements())
    only_b = sorted((right - left).elements())
    if not only_a and not only_b:
        return None

    def display(value: Coordinate | Decimal) -> int | float:
        if grid_dbu is not None and not isinstance(value, Decimal):
            return float(value * grid_dbu)
        return value if isinstance(value, int) else float(value)

    def items(keys: list[LabelKey]) -> list[dict[str, Any]]:
        return [
            {"text": text, "x": display(x), "y": display(y)}
            for text, x, y in keys[:limit]
        ]

    return (
        {
            "layer": key[0],
            "texttype": key[1],
            "only_in_a_count": len(only_a),
            "only_in_b_count": len(only_b),
            "only_in_a": items(only_a),
            "only_in_b": items(only_b),
        },
        len(only_a) > limit or len(only_b) > limit,
    )


def _side(info: dict[str, Any]) -> dict[str, Any]:
    left, bottom, right, top = info["bbox"] or (0, 0, 0, 0)
    unit = info["bbox_dbu_um"] if info["bbox"] is not None else 0.0
    return {
        "file": info["file"],
        "dbu_um": info["dbu_um"],
        "drawn_layers": [
            {"layer": k[0], "datatype": k[1]} for k in sorted(info["shapes"])
        ],
        "flattened_shapes": sum(info["shapes"].values()),
        "bbox_um": {
            "left": float(left * unit),
            "bottom": float(bottom * unit),
            "right": float(right * unit),
            "top": float(top * unit),
            "width": float((right - left) * unit),
            "height": float((top - bottom) * unit),
        },
        "label_count": sum(sum(c.values()) for c in info["labels"].values()),
    }


def flattened_report(
    file_a: str, file_b: str, *, top: str | None, max_items: int
) -> dict[str, Any]:
    """Compare two streams on their flattened geometry; see the module docstring.

    Label ``x``/``y`` are in database units when ``dbu_equal`` is true and in
    micrometres otherwise; ``xor_area_dbu2`` is always in ``comparison_dbu_um``.
    """
    left = file_a, load_layout(file_a, LayoutDiffError)
    right = file_b, load_layout(file_b, LayoutDiffError)
    return compare_flattened(left, right, top=top, max_items=max_items)


def compare_flattened(
    left: tuple[str, Any], right: tuple[str, Any], *, top: str | None, max_items: int
) -> dict[str, Any]:
    """Compare two (path, layout) pairs without rereading them for each root."""
    file_a, layout_a = left
    file_b, layout_b = right
    dbu_equal = layout_a.dbu == layout_b.dbu
    grid = _comparison_grid(layout_a.dbu, layout_b.dbu)
    if grid is not None and not dbu_equal:
        a = _scan(layout_a, file_a, top, (grid.factor_a, grid.dbu_um))
        b = _scan(layout_b, file_b, top, (grid.factor_b, grid.dbu_um))
        label_grid_dbu = grid.dbu_um
    else:
        a = _scan(layout_a, file_a, top, None)
        b = _scan(layout_b, file_b, top, None)
        label_grid_dbu = None
        if not dbu_equal:
            _labels_in_micrometres(a)
            _labels_in_micrometres(b)
    skip_reason = _xor_skip_reason(a, b, grid)

    keys_a, keys_b = set(a["shapes"]), set(b["shapes"])
    only_a = [{"layer": k[0], "datatype": k[1]} for k in sorted(keys_a - keys_b)]
    only_b = [{"layer": k[0], "datatype": k[1]} for k in sorted(keys_b - keys_a)]

    # Union, never one side's layers: a layer only the other stream drew must
    # still get an entry. Differing layers sort first so --max-items keeps them.
    union = sorted(keys_a | keys_b)
    entries = [_layer_entry(k, a, b, None if skip_reason else grid) for k in union]
    entries.sort(key=lambda e: e["equivalent"])
    different_layers = sum(1 for e in entries if not e["equivalent"])

    label_layers: list[dict[str, Any]] = []
    truncated = False
    for key in sorted(set(a["labels"]) | set(b["labels"])):
        found = _label_entry(key, a, b, max_items, label_grid_dbu)
        if found is not None:
            label_layers.append(found[0])
            truncated = truncated or found[1]
    labels_equal = not label_layers

    bbox_equal = grid is not None and a["bbox"] == b["bbox"]
    layers_equal = not only_a and not only_b
    equivalent = bbox_equal and layers_equal and labels_equal and different_layers == 0
    truncated = truncated or len(entries) > max_items or len(label_layers) > max_items
    return {
        "schema_version": 1,
        "mode": "flattened",
        "top": top,
        "status": "equivalent" if equivalent else "different",
        "equivalent": equivalent,
        "a": _side(a),
        "b": _side(b),
        "dbu_equal": dbu_equal,
        "comparison_dbu_um": float(grid.dbu_um) if grid is not None else None,
        "xor_skip_reason": skip_reason,
        "drawn_layers": {
            "equal": layers_equal,
            "only_in_a": only_a,
            "only_in_b": only_b,
        },
        "bbox": {"equal": bbox_equal},
        "layer_count": len(entries),
        "different_layer_count": different_layers,
        "layers": entries[:max_items],
        "labels": {
            "equal": labels_equal,
            "different_layer_count": len(label_layers),
            "layers": label_layers[:max_items],
        },
        "truncated": truncated,
        "max_items": max_items,
    }
