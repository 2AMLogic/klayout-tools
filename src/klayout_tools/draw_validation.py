"""Shared request validation for primitive drawing and base-layout edits.

The OASIS coordinate-span rule here (:class:`_OasisBounds`,
:func:`_oasis_cell_extent`, limit :data:`_OASIS_MAX_SPAN`) is also the one
``klt rescale`` holds every cell of an OASIS copy to (issue #10534) and the
one the shared writer holds every OASIS stream of every other ``klt`` verb
to (issue #10539), so all of them refuse the same streams.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, TypeGuard

from ._jsonnum import is_int
from ._region_limits import BOOLEAN_COORD_MAX, BOOLEAN_COORD_MIN, BOOLEAN_SPAN_MAX
from ._stream_dbu import stream_dbu_problem

#: Prefix reserved for caller annotations. JSON has no comment syntax, so a
#: request file checked into a repository (the motivating case: a known-bad DRC
#: fixture whose dimensions must stay "wrong") has nowhere to record *why* it is
#: shaped the way it is. Any key beginning with this prefix -- ``_purpose``,
#: ``_expected_rules``, a per-shape ``_rule`` note -- is accepted and ignored
#: everywhere in the request, at every nesting level, and is guaranteed never to
#: be given meaning by a future version. Every *other* unrecognised key is an
#: application error (issue #950), so a typo in a real key (``rect_nm`` for
#: ``rect_um``) is caught instead of silently dropped. Same posture as
#: ``klt gen-compose``'s ``request.pdk`` (``gen_compose._ALLOWED_PDK_KEYS``).
ANNOTATION_KEY_PREFIX = "_"

#: Inclusive ceiling on ``nx * ny`` for one ``shapes[].array``. ``draw`` inserts
#: one shape per placement, so the product bounds its time and memory whatever
#: area the array covers: a zero pitch stacks every placement on one spot.
#: Sized to leave the documented 71 x 71 via farm far inside it (issue #10412).
MAX_ARRAY_PLACEMENTS = 1_000_000


class DrawError(Exception):
    """A ``klt draw`` request could not be satisfied.

    Raised for a malformed request (bad shape/label description, empty
    ``shapes``, an unwritable output path, ...). The CLI layer turns it into
    the documented error envelope; it is importable so callers embedding the
    library can ``except DrawError``.
    """


def _is_annotation_key(key: Any) -> bool:
    """True for a reserved caller-annotation key (see :data:`ANNOTATION_KEY_PREFIX`)."""
    return isinstance(key, str) and key.startswith(ANNOTATION_KEY_PREFIX)


def _reject_unknown_keys(
    mapping: dict[Any, Any], allowed: frozenset[str], context: str
) -> None:
    """Raise :class:`DrawError` if ``mapping`` carries an unrecognised key.

    Keys beginning with :data:`ANNOTATION_KEY_PREFIX` are the documented escape
    hatch and are always accepted. Everything else must be in ``allowed``.
    """
    unknown = [k for k in mapping if k not in allowed and not _is_annotation_key(k)]
    if not unknown:
        return
    raise DrawError(
        f"{context} has unknown key(s): {', '.join(sorted(str(k) for k in unknown))}"
        f" -- allowed: {', '.join(sorted(allowed))}"
        f" (keys beginning with '{ANNOTATION_KEY_PREFIX}' are reserved for "
        "caller annotations and ignored)"
    )


def _is_array_count(count: Any) -> TypeGuard[list[int]]:
    """True for a well-formed ``array.count``: ``[nx, ny]`` of positive integers."""
    return (
        isinstance(count, list)
        and len(count) == 2
        and all(is_int(v) and v > 0 for v in count)
    )


def _require_array_counts_within_limit(shapes: list[Any]) -> None:
    """Refuse an ``array.count`` above :data:`MAX_ARRAY_PLACEMENTS`.

    Runs over every shape before any layout exists, so an oversized array is
    refused without expanding the valid shapes ahead of it. An absent or
    malformed ``array`` is skipped: the per-shape validation reports it, in
    request order. The message carries the limit but not the product, which a
    caller can make too large to print.
    """
    for index, shape in enumerate(shapes):
        array = shape.get("array") if isinstance(shape, dict) else None
        count = array.get("count") if isinstance(array, dict) else None
        if _is_array_count(count) and count[0] * count[1] > MAX_ARRAY_PLACEMENTS:
            raise DrawError(
                f"shape[{index}].array.count must satisfy nx * ny <= "
                f"{MAX_ARRAY_PLACEMENTS} (the per-array placement limit)"
            )


_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1
_INT32_RANGE = f"signed 32-bit database-unit range [{_INT32_MIN}, {_INT32_MAX}]"
_ERASE_RANGE = (
    f"coordinate range [{BOOLEAN_COORD_MIN}, {BOOLEAN_COORD_MAX}] an erase "
    "window's region boolean supports"
)


def _make_to_dbu(
    dbu_um: float, low: int, high: int, limit: str
) -> Callable[[float, str], int]:
    """Return ``to_dbu(value_um, field)``: microns rounded to a database unit.

    KLayout keeps a coordinate as a signed 32-bit integer: a constructor
    refuses one outside that range, and ``moved`` wraps it silently. The
    rounded quotient is therefore bounded to ``[low, high]`` before it reaches
    either. The quotient is checked for finiteness first, since dividing by a
    tiny unit overflows to infinity, which ``round`` cannot convert. Either
    refusal is a :class:`DrawError` naming ``field``.
    """

    def to_dbu(value_um: float, field: str) -> int:
        quotient = value_um / dbu_um
        if math.isfinite(quotient):
            value = int(round(quotient))
            if low <= value <= high:
                return value
        raise DrawError(
            f"{field} = {value_um!r} is outside the {limit} at dbu_um {dbu_um!r}"
        )

    return to_dbu


def _require_array_within_int32(geom: Any, array_spec: Any, index: int) -> None:
    """Refuse an array whose instance offsets or placed geometry leave int32.

    Only the extremes are computed, in Python integers: on each axis the last
    offset is ``(count - 1) * pitch`` and the placed geometry spans the unit
    geometry shifted by the first and last offsets. Visiting every instance
    would be too slow for the counts this refuses.
    """
    (pitch_x, pitch_y), (count_x, count_y) = array_spec
    box = geom.bbox()
    for axis, low, high, pitch, count in (
        ("x", box.left, box.right, pitch_x, count_x),
        ("y", box.bottom, box.top, pitch_y, count_y),
    ):
        reach = (count - 1) * pitch
        first, last = min(0, reach), max(0, reach)
        for what, value in (
            ("offset", first),
            ("offset", last),
            ("geometry coordinate", low + first),
            ("geometry coordinate", high + last),
        ):
            if not _INT32_MIN <= value <= _INT32_MAX:
                raise DrawError(
                    f"shape[{index}].array places an instance {what} of {value} "
                    f"dbu on the {axis} axis, outside the {_INT32_RANGE}"
                )


def _erase_window_box(
    window: tuple[tuple[float, float, float, float], Any, int],
    dbu_um: float,
    kdb: Any,
) -> tuple[Any, Any]:
    """Convert one ``erase_um`` window to ``(Box, layer_or_None)``.

    A window feeds ``each_touching`` and a region boolean, which stall on a
    box that touches either end of the signed 32-bit range and fail past a
    span of ``BOOLEAN_SPAN_MAX``. These limits also apply to flattened XOR. The
    corners are taken in request order, so a refusal names ``rect_um[k]`` as
    the request wrote it, including for a reversed window.
    """
    rect, scope, index = window
    field = f"erase_um[{index}].rect_um"
    to_dbu = _make_to_dbu(dbu_um, BOOLEAN_COORD_MIN, BOOLEAN_COORD_MAX, _ERASE_RANGE)
    x0, y0, x1, y1 = (to_dbu(v, f"{field}[{k}]") for k, v in enumerate(rect))
    box = kdb.Box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    for axis, span in (("x", box.right - box.left), ("y", box.top - box.bottom)):
        if span > BOOLEAN_SPAN_MAX:
            raise DrawError(
                f"{field} spans {span} dbu on the {axis} axis, above the "
                f"{BOOLEAN_SPAN_MAX} an erase window's region boolean supports"
            )
    return box, scope


def _require_writable_dbu(
    params: dict[str, Any], dbu_um: float, output_format: str
) -> None:
    """Refuse an explicit ``params.dbu_um`` the output's stream format cannot
    carry: one the GDS2 ``UNITS`` record cannot encode (issue #10312), or one
    OASIS output could not be read back with (issue #10325).

    The limits are :func:`klayout_tools._stream_dbu.stream_dbu_problem`'s,
    for the format selected from the output name exactly as the write
    selects it. Checking here, at field validation, names ``params.dbu_um``
    before anything is built. An omitted ``dbu_um`` (the default, or a base
    layout's unit) is left to the shared writer, which checks the unit it
    is about to write.
    """
    if params.get("dbu_um") is None:
        return
    problem = stream_dbu_problem(dbu_um, output_format)
    if problem:
        raise DrawError(f"params.dbu_um ({dbu_um!r}) {problem}")


#: Per cell and axis, the largest span OASIS carries. KLayout writes a cell
#: whose span, the cell origin included, exceeds it as a rectangle with the
#: wrong corners or as a stream it cannot read back, and reports neither
#: (issues #10531, #10534).
_OASIS_MAX_SPAN = 2**31 - 1


class _OasisBounds:
    """Keep absolute positions, dimensions and relative offsets within INT_MAX.

    A span past the limit raises ``error_cls``. ``refusal`` closes the
    message, so each verb reports a span in its own error and words.
    """

    def __init__(
        self, error_cls: type[Exception] = DrawError, refusal: str = ""
    ) -> None:
        self._error_cls = error_cls
        self._refusal = refusal
        # OASIS can encode the first position relative to the cell origin.
        self.left = self.bottom = self.right = self.top = 0

    def include(
        self, left: int, bottom: int, right: int, top: int, source: str
    ) -> None:
        self.left = min(self.left, left)
        self.bottom = min(self.bottom, bottom)
        self.right = max(self.right, right)
        self.top = max(self.top, top)
        # KLayout Box.width()/height() would wrap here. Subtract Python ints.
        for axis, span in (
            ("x", self.right - self.left),
            ("y", self.top - self.bottom),
        ):
            if span > _OASIS_MAX_SPAN:
                raise self._error_cls(
                    f"{source} makes the OASIS {axis} span {span} database units "
                    f"(maximum {_OASIS_MAX_SPAN}, including the cell origin)"
                    f"{self._refusal}"
                )

    def include_geometry(self, box, source: str, dx: int = 0, dy: int = 0) -> None:
        """Include every copy in an axis-aligned array, before native translation."""
        if not box.empty():
            self.include(
                box.left + min(0, dx),
                box.bottom + min(0, dy),
                box.right + max(0, dx),
                box.top + max(0, dy),
                source,
            )


def _oasis_cell_extent(bounds: _OasisBounds, layout, cell, source: str) -> None:
    """Include in ``bounds`` every shape and placement origin ``cell`` holds."""
    for layer in layout.layer_indexes():
        layer_source = f"{source} layer {layout.get_info(layer)}"
        for i, shape in enumerate(cell.shapes(layer).each()):
            shape_source = f"{layer_source} shape[{i}]"
            if shape.is_path():
                # OASIS stores centerline points. A negative end extension
                # puts the end point outside the physical bounding box.
                for point in shape.each_point():
                    bounds.include(point.x, point.y, point.x, point.y, shape_source)
            box = shape.bbox()
            if box.empty() and shape.is_polygon():
                # Once read from GDS2, a polygon whose box is too wide or tall
                # for int32 reports an empty box; its own box holds its extent.
                box = shape.polygon.bbox()
            bounds.include_geometry(box, shape_source)
    for i, inst in enumerate(cell.each_inst()):
        # Placement records encode origins, even for an off-centre child.
        anchor = inst.cplx_trans.disp
        ax, ay = inst.a.x * (inst.na - 1), inst.a.y * (inst.na - 1)
        bx, by = inst.b.x * (inst.nb - 1), inst.b.y * (inst.nb - 1)
        bounds.include(
            anchor.x + min(0, ax) + min(0, bx),
            anchor.y + min(0, ay) + min(0, by),
            anchor.x + max(0, ax) + max(0, bx),
            anchor.y + max(0, ay) + max(0, by),
            f"{source} instance[{i}]",
        )


def require_oasis_span(
    layout, output_format: str, error_cls: type[Exception], refusal: str = ""
) -> None:
    """Hold every cell of ``layout`` to :data:`_OASIS_MAX_SPAN` when the stream
    is written as OASIS; any other format is not checked, since it carries
    every coordinate KLayout's reader held.

    Each cell is measured in its own coordinates. ``refusal`` closes each
    message, as it does for :class:`_OasisBounds`.
    """
    if output_format != "OASIS":
        return
    for cell in layout.each_cell():
        _oasis_cell_extent(
            _OasisBounds(error_cls, refusal), layout, cell, f"cell '{cell.name}'"
        )


def _oasis_bounds(output_format: str, layout, top) -> _OasisBounds | None:
    """Seed cell-local span checks from the surviving base geometry."""
    if output_format != "OASIS":
        return None
    top_bounds = _OasisBounds()
    for cell in layout.each_cell():
        bounds = top_bounds if cell == top else _OasisBounds()
        _oasis_cell_extent(bounds, layout, cell, f"base cell '{cell.name}'")
    return top_bounds


def _insert_shape(target, geom, array_spec, index, bounds, kdb) -> int:
    """Check one shape's placed extent, then insert it; return the copy count.

    Every refusal comes first: the int32 range of an array's instances, then
    the OASIS span when ``bounds`` is set.
    """
    if array_spec is not None:
        _require_array_within_int32(geom, array_spec, index)
    (pitch_x, pitch_y), (count_x, count_y) = array_spec or ((0, 0), (1, 1))
    if bounds is not None:
        bounds.include_geometry(
            geom.bbox(),
            f"shape[{index}]",
            (count_x - 1) * pitch_x,
            (count_y - 1) * pitch_y,
        )
    if array_spec is None:
        target.insert(geom)
        return 1
    for xi in range(count_x):
        for yi in range(count_y):
            offset = kdb.Vector(xi * pitch_x, yi * pitch_y)
            target.insert(geom.moved(offset))
    return count_x * count_y
