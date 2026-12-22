"""Shared request validation for primitive drawing and base-layout edits."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from ._c_stdout import stream_format
from ._region_limits import BOOLEAN_COORD_MAX, BOOLEAN_COORD_MIN, BOOLEAN_SPAN_MAX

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


def _gds2_real_encodable(value: float) -> bool:
    """Match KLayout's GDS2Writer::write_double for a positive UNITS real."""
    if value < 1e-77 or not math.isfinite(value):
        return False

    # The writer takes ceil(log16) and adds one if log16 is integral.
    # Use the same log quotient: rounding near powers of 16 affects the bytes.
    exponent = math.floor(math.log(value) / math.log(16.0)) + 1
    # At 16**exponent the scaled mantissa reaches 2**56 and loses its
    # high bit on write. The preceding float still fits after rounding.
    return exponent < 64 and value < 16.0**exponent


def _require_gds2_encodable_dbu(
    params: dict[str, Any], dbu_um: float, output_path: str, kdb: Any
) -> None:
    """Validate an explicit database unit when the writer selects GDS2.

    The UNITS record stores the unit in both micrometres and metres.
    """
    if params.get("dbu_um") is None:
        return
    options = kdb.SaveLayoutOptions()
    if stream_format(output_path, options) != "GDS2":
        return
    if not (_gds2_real_encodable(dbu_um) and _gds2_real_encodable(dbu_um * 1e-6)):
        raise DrawError(
            f"params.dbu_um ({dbu_um!r}) cannot be encoded in the GDS2 UNITS record"
        )


#: The smallest resolution KLayout's OASIS reader accepts, in database units
#: per micron. The writer stores ``1 / dbu`` as the START record's real -- as
#: an integer when it is whole, otherwise as an IEEE double, bit for bit --
#: and ``OASISReader::do_read`` raises ``Invalid resolution of ...`` for one
#: below ``1e-6``: a file written with a larger unit cannot be read back
#: (issue #10325).
OASIS_RESOLUTION_MIN = 1e-6

#: The database unit in microns at :data:`OASIS_RESOLUTION_MIN`: one metre.
OASIS_DBU_UM_MAX = 1.0 / OASIS_RESOLUTION_MIN


def _require_oasis_readable_dbu(
    params: dict[str, Any], dbu_um: float, output_path: str, kdb: Any
) -> None:
    """Refuse an explicit ``params.dbu_um`` that OASIS output could not be
    read back with (issue #10325).

    KLayout's OASIS writer stores the resolution ``1 / dbu`` -- database units
    per micron -- in the START record, and its reader accepts one only from
    :data:`OASIS_RESOLUTION_MIN` up. Below one half the writer emits that
    quotient as an IEEE double bit for bit, so at the floor the reader
    compares the same ``1 / dbu_um`` this does. An infinite resolution reads
    back as a zero database unit. Only OASIS output is checked,
    since only its reader has the floor, and the format is selected from the
    output name exactly as the write selects it. An omitted ``dbu_um`` (the
    default, or a base layout's unit) is left alone.
    """
    if params.get("dbu_um") is None:
        return
    options = kdb.SaveLayoutOptions()
    if stream_format(output_path, options) != "OASIS":
        return
    resolution = 1.0 / dbu_um
    if math.isfinite(resolution) and resolution >= OASIS_RESOLUTION_MIN:
        return
    raise DrawError(
        f"params.dbu_um ({dbu_um!r}) cannot be resolved by an OASIS stream: "
        f"its resolution, 1 / dbu_um ({resolution!r}), must be finite and at "
        f"least {OASIS_RESOLUTION_MIN:g} database units per micron"
    )
