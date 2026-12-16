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
The XOR is skipped (``xor_skip_reason`` says why) and the run is ``different``
when there is no such grid or a resampled coordinate would not fit the
signed 32-bit range. The default mode never normalizes the unit: there a
different ``dbu`` is itself a difference, by contract.

Pure library; the CLI adapter is :mod:`klayout_tools.cli.diff_cmd`.
"""

from __future__ import annotations

import math
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from typing import Any, NamedTuple

from ._layout import bbox_um_dict, load_layout
from .layout_diff import LayoutDiffError

LayerKey = tuple[int, int]
#: ``(string, x, y)``: integer grid coordinates, or decimal micrometres if
#: there is no grid.
LabelKey = tuple[str, int | Decimal, int | Decimal]

#: The per-layer XOR was skipped: a database unit is not a positive finite
#: number, so there is no grid to share. Earlier versions reported it for
#: every ratio that was not a whole number; the token is kept.
XOR_SKIP_NON_INTEGER_RATIO = "non_integer_dbu_ratio"

#: The per-layer XOR was skipped: a resampled coordinate would not fit the
#: signed 32-bit range.
XOR_SKIP_COORDINATE_OVERFLOW = "coordinate_overflow"

#: KLayout stores coordinates, resampled ones included, as signed 32-bit
#: integers.
_COORD_MIN, _COORD_MAX = -(2**31), 2**31 - 1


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


def _fits_coordinates(box: Any, factor: int) -> bool:
    """Whether the box's extrema, times ``factor``, stay inside the 32-bit range.

    KLayout wraps a scaled coordinate that does not fit -- silently, into a
    wrong XOR -- so a side that would not fit is not resampled at all.
    """
    if box.empty():
        return True
    return all(
        _COORD_MIN <= c * factor <= _COORD_MAX
        for c in (box.left, box.bottom, box.right, box.top)
    )


def _xor_skip_reason(
    a: dict[str, Any], b: dict[str, Any], grid: _ComparisonGrid | None
) -> str | None:
    """Why the per-layer XOR cannot be taken, or ``None`` when it can."""
    if grid is None:
        return XOR_SKIP_NON_INTEGER_RATIO
    if not (
        _fits_coordinates(a["bbox"], grid.factor_a)
        and _fits_coordinates(b["bbox"], grid.factor_b)
    ):
        return XOR_SKIP_COORDINATE_OVERFLOW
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
            bbox += region.bbox()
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
    }


def _on_grid(info: dict[str, Any], key: LayerKey, factor: int) -> Any:
    """The side's merged ``key`` region, resampled onto the comparison grid."""
    import klayout.db as kdb

    region = info["regions"].get(key)
    if region is None:
        return kdb.Region()
    # Merging rounds polygon intersections on the current grid. Transform
    # the raw polygons first so both sides round on the same grid.
    if factor != 1:
        region = region.transformed_icplx(kdb.ICplxTrans(factor, 0, False, 0, 0))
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
    if grid is None:  # the XOR is skipped: there is no grid it could be taken on
        entry.update(xor_polygon_count=None, xor_area_dbu2=None, xor_area_um2=None)
        entry["equivalent"] = False
        return entry

    xor = _on_grid(a, key, grid.factor_a) ^ _on_grid(b, key, grid.factor_b)
    xor.merge()
    area = xor.area()
    entry.update(
        xor_polygon_count=xor.count(),
        xor_area_dbu2=area,
        xor_area_um2=area * float(grid.dbu_um) ** 2,
    )
    entry["equivalent"] = xor.is_empty()
    return entry


def _scale_labels(info: dict[str, Any], factor: int | Decimal) -> None:
    """Rekey labels on the common grid or in decimal micrometres, in place."""
    info["labels"] = {
        key: Counter(
            {(text, x * factor, y * factor): n for (text, x, y), n in counter.items()}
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

    def display(value: int | Decimal) -> int | float:
        if isinstance(value, Decimal):
            return float(value)
        return float(value * grid_dbu) if grid_dbu is not None else value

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


def _bbox_tuple(info: dict[str, Any], factor: int) -> tuple[int, ...] | None:
    box = info["bbox"]
    if box.empty():
        return None
    return tuple(c * factor for c in (box.left, box.bottom, box.right, box.top))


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
    label_grid_dbu = None
    if not dbu_equal:
        if grid is not None:
            _scale_labels(a, grid.factor_a)
            _scale_labels(b, grid.factor_b)
            label_grid_dbu = grid.dbu_um
        else:
            _scale_labels(a, Decimal(str(a["dbu_um"])))
            _scale_labels(b, Decimal(str(b["dbu_um"])))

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
