"""Database units a stream format can carry (issues #10312, #10325, #10381).

A layout's database unit is a float, each stream format stores it in a fixed
encoding, and KLayout's writers do not refuse one that does not fit:

- **GDS2** stores the unit twice in the ``UNITS`` record -- in micrometres
  and in metres -- as 8-byte excess-64 base-16 reals. Below ``1e-77`` the
  writer emits a silent zero, at ``16**63`` and above it asserts, and near a
  power of 16 inside that range a mantissa can overflow, so the unit reads
  back as zero.
- **OASIS** stores the resolution ``1 / dbu`` in the START record, and its
  reader raises ``Invalid resolution of ...`` for one below ``1e-6``. An
  infinite one reads back as a zero unit.

:func:`stream_dbu_problem` states both rules once. ``klt draw`` applies it to
an explicit ``params.dbu_um`` and ``klt rescale`` to its target, each before
doing any work, and :func:`klayout_tools._c_stdout.write_stream` applies it
to the unit it is about to write, so every verb that writes through
:func:`klayout_tools._layout.write_layout` refuses such a unit instead of
leaving a stream that cannot be read back.
"""

from __future__ import annotations

import math

#: The smallest resolution KLayout's OASIS reader accepts, in database units
#: per micron. The writer stores ``1 / dbu`` as the START record's real -- as
#: an integer when it is whole, otherwise as an IEEE double, bit for bit --
#: and ``OASISReader::do_read`` raises ``Invalid resolution of ...`` for one
#: below ``1e-6``: a file written with a larger unit cannot be read back
#: (issue #10325).
OASIS_RESOLUTION_MIN = 1e-6

#: The database unit in microns at :data:`OASIS_RESOLUTION_MIN`: one metre.
OASIS_DBU_UM_MAX = 1.0 / OASIS_RESOLUTION_MIN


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


def stream_dbu_problem(dbu_um: float, stream_format: str) -> str | None:
    """Why a ``stream_format`` stream cannot carry the database unit
    ``dbu_um`` (micrometres), or ``None`` when it can.

    ``stream_format`` is KLayout's own name for the format, as
    :func:`klayout_tools._c_stdout.stream_format` returns it. Only ``"GDS2"``
    and ``"OASIS"`` have a limit; every other format passes.

    The reason is a predicate for the caller's own name of the unit, as in
    ``f"params.dbu_um ({dbu_um!r}) {problem}"``, so each verb keeps naming
    the field its caller set.

    GDS2 needs both ``UNITS`` reals, the unit in micrometres and in metres,
    to be encodable. OASIS needs the resolution ``1 / dbu_um`` to be finite
    and at least :data:`OASIS_RESOLUTION_MIN`: below one half the writer
    emits that quotient as an IEEE double bit for bit, so at the floor the
    reader compares the same ``1 / dbu_um`` this does. A zero unit -- what
    KLayout reads back from a GDS2 stream written below the range -- has no
    resolution and is refused like an infinite one.
    """
    if stream_format == "GDS2":
        if _gds2_real_encodable(dbu_um) and _gds2_real_encodable(dbu_um * 1e-6):
            return None
        return "cannot be encoded in the GDS2 UNITS record"
    if stream_format == "OASIS":
        resolution = 1.0 / dbu_um if dbu_um else math.inf
        if math.isfinite(resolution) and resolution >= OASIS_RESOLUTION_MIN:
            return None
        return (
            "cannot be resolved by an OASIS stream: its resolution, "
            f"1 / dbu_um ({resolution!r}), must be finite and at least "
            f"{OASIS_RESOLUTION_MIN:g} database units per micron"
        )
    return None
