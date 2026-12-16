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

**Database units** (issue #9949). Equal units are compared as they are. When
they differ, label positions -- geometry by this mode's own definition -- are
compared in microns. Polygons and bounding boxes are resampled onto the finer
of the two units, which the coarser one must divide a whole number of times
(1 nm against 0.5 nm); any other ratio leaves no common grid, so the XOR is
skipped (``xor_skip_reason`` says why) and the run is ``different``. The
default mode never normalizes the unit: there a different ``dbu`` is itself a
difference, by contract.

**Boolean limits** (issue #9956). Before any region boolean runs, each side's
flattened bounding box is checked as drawn and on the comparison grid. Every
extreme must lie one unit inside the signed 32-bit range, and no axis may
span more than ``2**31 - 1`` units. The combined bounds of both operands on
each layer must also fit that span on the comparison grid. Beyond these
limits the XOR is skipped with its own reason and null counts, while the
drawn layers, labels and bounding box are still compared.

Pure library; the CLI adapter is :mod:`klayout_tools.cli.diff_cmd`.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import Any, NamedTuple

from ._layout import bbox_um_dict, load_layout
from .layout_diff import LayoutDiffError

LayerKey = tuple[int, int]
#: ``(string, x, y)``: positions in database units, or in micrometres when the
#: two streams' database units differ.
LabelKey = tuple[str, int, int] | tuple[str, float, float]

#: The per-layer XOR was skipped: the database units are not integer-related,
#: so there is no grid both streams land on exactly.
XOR_SKIP_NON_INTEGER_RATIO = "non_integer_dbu_ratio"

#: The per-layer XOR was skipped: the flattened geometry lies outside the
#: coordinate range KLayout's region booleans are defined on.
XOR_SKIP_BOOLEAN_RANGE = "boolean_coordinate_range"

#: A database-unit ratio this close to a whole number is taken as one: float
#: noise in the units cannot hide a whole multiple (0.001 against 0.0005),
#: while every realistic other ratio (2.5, 5/3) lies far outside it.
_RATIO_TOLERANCE = 1e-9

#: The signed 32-bit range a KLayout coordinate can hold.
_COORD_MIN, _COORD_MAX = -(2**31), 2**31 - 1

#: Limits for region booleans. A box touching ``_COORD_MAX`` can stall
#: ``merged()``, and spans beyond ``_BOOLEAN_SPAN_MAX`` can raise errors.
_BOOLEAN_COORD_MIN, _BOOLEAN_COORD_MAX = _COORD_MIN + 1, _COORD_MAX - 1
_BOOLEAN_SPAN_MAX = 2**31 - 1


class _ComparisonGrid(NamedTuple):
    """The database unit the comparison is taken on."""

    dbu_um: float
    #: Each side's integer coordinates are multiplied by this to reach it.
    factor_a: int
    factor_b: int


def _comparison_grid(dbu_a: float, dbu_b: float) -> _ComparisonGrid | None:
    """The grid both streams land on exactly, or ``None`` when there is none.

    Equal units share their own grid. Otherwise it is the finer of the two,
    provided the coarser one is a whole multiple of it.
    """
    fine = min(dbu_a, dbu_b)
    if fine <= 0:
        return None
    factors = []
    for dbu in (dbu_a, dbu_b):
        ratio = dbu / fine
        if abs(ratio - round(ratio)) > _RATIO_TOLERANCE * ratio:
            return None
        factors.append(round(ratio))
    return _ComparisonGrid(fine, *factors)


def _um(value: int, dbu: float) -> float:
    """``value`` database units of ``dbu`` micrometres, as exact micrometres.

    The product is taken in decimal arithmetic before it becomes a float, so
    one physical position reached from two grids yields the same key where
    ``value * dbu`` can differ in its last bit.
    """
    return float(Decimal(value) * Decimal(repr(dbu)))


def _scaled_bounds(box: Any, factor: int) -> tuple[int, int, int, int]:
    return box.left * factor, box.bottom * factor, box.right * factor, box.top * factor


def _fits_boolean_span(left: int, bottom: int, right: int, top: int) -> bool:
    return right - left <= _BOOLEAN_SPAN_MAX and top - bottom <= _BOOLEAN_SPAN_MAX


def _fits_boolean_limits(box: Any, factor: int = 1) -> bool:
    """Whether ``box``, scaled by ``factor``, is inside the boolean limits.

    Every extreme must lie one unit inside the signed 32-bit range and no
    axis may span more than ``_BOOLEAN_SPAN_MAX`` units. An empty box (no
    geometry) fits. Plain integer arithmetic: the decision must not come
    from the engine it guards.
    """
    if box.empty():
        return True
    bounds = _scaled_bounds(box, factor)
    return _fits_boolean_span(*bounds) and all(
        _BOOLEAN_COORD_MIN <= coord <= _BOOLEAN_COORD_MAX for coord in bounds
    )


def _xor_skip_reason(
    a: dict[str, Any], b: dict[str, Any], grid: _ComparisonGrid | None
) -> str | None:
    """Why the per-layer XOR cannot be taken, or ``None`` when it can."""
    if grid is None:
        return XOR_SKIP_NON_INTEGER_RATIO
    for info, factor in ((a, grid.factor_a), (b, grid.factor_b)):
        # each side is merged as drawn, then XOR-ed as resampled
        if not (
            _fits_boolean_limits(info["bbox"])
            and _fits_boolean_limits(info["bbox"], factor)
        ):
            return XOR_SKIP_BOOLEAN_RANGE

    # The XOR result can span both operands. Layers present on just one
    # side are already covered by that side's projected bounds above.
    boxes_a, boxes_b = a["layer_bboxes"], b["layer_bboxes"]
    for key in boxes_a.keys() & boxes_b.keys():
        left_a, bottom_a, right_a, top_a = _scaled_bounds(boxes_a[key], grid.factor_a)
        left_b, bottom_b, right_b, top_b = _scaled_bounds(boxes_b[key], grid.factor_b)
        if not _fits_boolean_span(
            min(left_a, left_b),
            min(bottom_a, bottom_b),
            max(right_a, right_b),
            max(top_a, top_b),
        ):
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


def _label_key(text: Any) -> LabelKey:
    return (text.string, text.x, text.y)


def _scan(path: str, top: str | None) -> dict[str, Any]:
    """Flattened drawn regions, bbox and labels of one stream, keyed by layer."""
    import klayout.db as kdb

    layout = load_layout(path, LayoutDiffError)
    roots = _roots(layout, top, path)
    regions: dict[LayerKey, Any] = {}
    shapes: dict[LayerKey, int] = {}
    labels: dict[LayerKey, Counter[LabelKey]] = {}
    layer_bboxes: dict[LayerKey, kdb.Box] = {}
    bbox = kdb.Box()
    for key, index in _layer_indexes(layout).items():
        region = kdb.Region()
        counter: Counter[LabelKey] = Counter()
        for root in roots:
            region += kdb.Region(root.begin_shapes_rec(index))
            for text in kdb.Texts(root.begin_shapes_rec(index)).each():
                counter[_label_key(text)] += 1
        if counter:
            labels[key] = counter
        count = region.count()  # raw polygon count: text is not a Region member
        if count:
            regions[key] = region
            shapes[key] = count
            layer_bbox = region.bbox()
            layer_bboxes[key] = layer_bbox
            bbox += layer_bbox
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
        "layer_bboxes": layer_bboxes,
    }


def _on_grid(info: dict[str, Any], key: LayerKey, factor: int) -> Any:
    """The side's merged ``key`` region, resampled onto the comparison grid."""
    import klayout.db as kdb

    region = info["regions"].get(key)
    if region is None:
        return kdb.Region()
    region = region.merged()
    if factor != 1:
        region = region.transformed_icplx(kdb.ICplxTrans(factor, 0, False, 0, 0))
    return region


def _layer_entry(
    key: LayerKey, a: dict[str, Any], b: dict[str, Any], grid: _ComparisonGrid | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "layer": key[0],
        "datatype": key[1],
        "shapes_a": a["shapes"].get(key, 0),
        "shapes_b": b["shapes"].get(key, 0),
    }
    if grid is None:  # the XOR is skipped: no grid, or geometry beyond the limits
        entry.update(xor_polygon_count=None, xor_area_dbu2=None, xor_area_um2=None)
        entry["equivalent"] = False
        return entry

    xor = _on_grid(a, key, grid.factor_a) ^ _on_grid(b, key, grid.factor_b)
    xor.merge()
    area = xor.area()
    entry.update(
        xor_polygon_count=xor.count(),
        xor_area_dbu2=area,
        xor_area_um2=area * grid.dbu_um**2,
    )
    entry["equivalent"] = xor.is_empty()
    return entry


def _labels_in_um(info: dict[str, Any], factor: int, dbu: float) -> None:
    """Rekey a side's labels from grid integers to exact micrometres, in place."""
    info["labels"] = {
        key: Counter(
            {
                (text, _um(x * factor, dbu), _um(y * factor, dbu)): n
                for (text, x, y), n in counter.items()
            }
        )
        for key, counter in info["labels"].items()
    }


def _label_entry(
    key: LayerKey, a: dict[str, Any], b: dict[str, Any], limit: int
) -> tuple[dict[str, Any], bool] | None:
    left = a["labels"].get(key, Counter())
    right = b["labels"].get(key, Counter())
    only_a = sorted((left - right).elements())
    only_b = sorted((right - left).elements())
    if not only_a and not only_b:
        return None

    def items(keys: list[LabelKey]) -> list[dict[str, Any]]:
        return [{"text": text, "x": x, "y": y} for text, x, y in keys[:limit]]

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
    return {
        "file": info["file"],
        "dbu_um": info["dbu_um"],
        "drawn_layers": [
            {"layer": k[0], "datatype": k[1]} for k in sorted(info["shapes"])
        ],
        "flattened_shapes": sum(info["shapes"].values()),
        "bbox_um": bbox_um_dict(info["bbox"], info["dbu_um"]),
        "label_count": sum(sum(c.values()) for c in info["labels"].values()),
    }


def _bbox_tuple(info: dict[str, Any], factor: int) -> tuple[int, int, int, int] | None:
    box = info["bbox"]
    if box.empty():
        return None
    return _scaled_bounds(box, factor)


def flattened_report(
    file_a: str, file_b: str, *, top: str | None, max_items: int
) -> dict[str, Any]:
    """Compare two streams on their flattened geometry; see the module docstring.

    Label ``x``/``y`` are in database units when ``dbu_equal`` is true and in
    micrometres otherwise; ``xor_area_dbu2`` is always in ``comparison_dbu_um``.
    """
    a = _scan(file_a, top)
    b = _scan(file_b, top)
    dbu_equal = a["dbu_um"] == b["dbu_um"]
    grid = _comparison_grid(a["dbu_um"], b["dbu_um"])
    skip_reason = _xor_skip_reason(a, b, grid)
    if not dbu_equal:
        if grid is not None:
            _labels_in_um(a, grid.factor_a, grid.dbu_um)
            _labels_in_um(b, grid.factor_b, grid.dbu_um)
        else:
            _labels_in_um(a, 1, a["dbu_um"])
            _labels_in_um(b, 1, b["dbu_um"])

    keys_a, keys_b = set(a["shapes"]), set(b["shapes"])
    only_a = [{"layer": k[0], "datatype": k[1]} for k in sorted(keys_a - keys_b)]
    only_b = [{"layer": k[0], "datatype": k[1]} for k in sorted(keys_b - keys_a)]

    # Union, never one side's layers: a layer only the other stream drew must
    # still get an entry. Differing layers sort first so --max-items keeps them.
    union = sorted(keys_a | keys_b)
    xor_grid = grid if skip_reason is None else None
    entries = [_layer_entry(k, a, b, xor_grid) for k in union]
    entries.sort(key=lambda e: e["equivalent"])
    different_layers = sum(1 for e in entries if not e["equivalent"])

    label_layers: list[dict[str, Any]] = []
    truncated = False
    for key in sorted(set(a["labels"]) | set(b["labels"])):
        found = _label_entry(key, a, b, max_items)
        if found is not None:
            label_layers.append(found[0])
            truncated = truncated or found[1]
    labels_equal = not label_layers

    bbox_equal = grid is not None and _bbox_tuple(a, grid.factor_a) == _bbox_tuple(
        b, grid.factor_b
    )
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
        "comparison_dbu_um": grid.dbu_um if grid is not None else None,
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
