"""The equivalent rectangle of a measured area and perimeter.

:func:`equivalent_rectangle_um` recovers the two sides a bound capacitor or
diode card states from the extractor's plate area and perimeter, and the
``length / width`` a conductor fragment's square count is taken from.

A size-split of :mod:`klayout_tools.pdk_models`, which sits at its file-size
ceiling and still exports the function under its original name (issue #10526).
"""

from __future__ import annotations

import math

#: Relative tolerance under which a plate's discriminant ``(P/2)**2 - 4*A``,
#: of either sign, is the zero of an exact square. ``A`` and ``P`` reach
#: :func:`equivalent_rectangle_um` as rounded doubles -- the extractor scales
#: exact integer counts by the database unit -- so a square's discriminant
#: lands within ``2 * sys.float_info.epsilon`` of ``(P/2)**2`` from zero (190
#: extracted gf180mcu MiM squares, and every 1 nm square from 1 to 2000 um
#: under that scaling; 2026-12-22), and its square root then splits the
#: recovered sides by ~1e-6 um, right at the card's print precision (issue
#: #10526). The value keeps about two orders of magnitude from both
#: neighbours: 90x the rounding noise's worst-case bound of 5 epsilon, and a
#: tenth of the smallest legitimate discriminant worth keeping -- a 500 um
#: plate 1 nm off square, whose ``(a - b)**2 / (a + b)**2`` is ``1e-12``.
_SQUARE_DISCRIMINANT_REL_TOL = 1e-13


def equivalent_rectangle_um(
    area_um2: float, perimeter_um: float
) -> tuple[float, float] | None:
    """The ``(length, width)`` of the single rectangle with the given ``area``
    and ``perimeter`` (``length >= width``), or ``None`` when no real rectangle
    has both (the shapes are "rounder" than any rectangle -- a negative
    discriminant, e.g. a single square-ish pad seen through a fragmented
    outline, or non-positive inputs).

    The side lengths are the roots of ``t^2 - (P/2) t + A = 0``; this is the
    same first-order equivalent-rectangle model
    ``extract_parasitics.py``'s
    :func:`~klayout_tools.extract_parasitics._n_squares` uses to estimate one
    conductor *fragment*'s square count (that helper delegates here, then
    takes ``length / width``; a net's total sums over its fragments -- see
    :func:`~klayout_tools.extract_parasitics._region_n_squares`), factored
    out so the ``--pdk`` capacitor-binding path can recover a geometry-
    parameterized MiM subcircuit's ``l``/``w`` from the extracted plate
    area+perimeter without duplicating the quadratic (issue #339).

    A square's two roots coincide, so its discriminant is zero in exact
    arithmetic and whatever is computed here is the rounding ``A`` and ``P``
    already carry: a discriminant within :data:`_SQUARE_DISCRIMINANT_REL_TOL`
    of zero, of either sign, is that square and comes back as ``(P/4, P/4)``
    (issue #10526). Solved literally it split a 63.3 um plate into
    63.300001 x 63.299999 um on the bound card. A plate even one database
    unit off square lies orders of magnitude beyond the tolerance and keeps
    its two distinct sides.
    """
    if area_um2 <= 0.0 or perimeter_um <= 0.0:
        return None
    half_p = perimeter_um / 2.0
    noise = _SQUARE_DISCRIMINANT_REL_TOL * half_p * half_p
    disc = half_p * half_p - 4.0 * area_um2
    if abs(disc) <= noise:
        side = half_p / 2.0
        return (side, side)
    if disc < 0.0:
        return None
    length = (half_p + math.sqrt(disc)) / 2.0
    width = area_um2 / length
    if width <= 0.0:
        return None
    return (length, width)
