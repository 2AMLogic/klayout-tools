"""Shared request validation for primitive drawing and base-layout edits."""

from __future__ import annotations

import math
from typing import Any, TypeGuard

from ._c_stdout import stream_format
from ._jsonnum import is_int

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
