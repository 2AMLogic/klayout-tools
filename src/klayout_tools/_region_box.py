"""A CLI window -- ``--region`` and every flag shaped like it -- from its
inline JSON to the integer-dbu ``kdb.Box`` a verb clips with, refused at
either end through that verb's own error class.

:func:`load_region` is the parser the region flags share; it lived in
``cli/_parsing.py`` until issue #11240 moved it here, beside
:func:`region_box`. That wraps the conversion
:func:`~klayout_tools._layout.clip_box` makes, raising ``error_cls``: a
``NaN``/``Infinity`` edge, or a finite one the layout's database cannot
hold, used to surface as the ``ValueError``/``TypeError``/``RuntimeError`` of
the conversion -- a traceback where ``docs/json-contract.md`` promises the
error envelope. ERC keeps its own wrapper, ``erc_spec_boxes.grid_box``, for
its spec-key wording.

Private to the :mod:`klayout_tools` package -- not part of its public API.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from ._jsonnum import is_finite_number, is_number
from ._layout import clip_box


def load_region(
    value: str | None,
    error_cls: type[Exception],
    flag: str = "--region",
    *,
    parse_int: Callable[[str], int | float] = int,
    require_finite: bool = True,
) -> tuple[float, float, float, float] | None:
    """Resolve an optional inline-JSON ``--region``-style value into a
    micrometre ``(left, bottom, right, top)`` tuple, or ``None`` if omitted.

    A ``NaN`` or ``Infinity`` edge is refused (issue #11240): ``json`` accepts
    both bare, no comparison orders them, and neither can become a database
    coordinate. With ``parse_int=float``, overflowing integer literals decode
    as infinity just like overflowing exponents. ``require_finite=False``
    leaves the check to the caller, which then wants both: ``klt economy
    --footprint-boundary`` reports a non-finite boundary against the
    layout's dbu in its engine, as a run failure rather than a usage error.
    A non-finite edge is then not ordered here either, in any position:
    only a finite rectangle is refused for its ``right``/``top``.
    """
    if value is None:
        return None

    try:
        data = json.loads(value, parse_int=parse_int)
    except (ValueError, RecursionError) as exc:
        raise error_cls(
            f"{flag} must be an inline JSON array of four numbers "
            f"[left, bottom, right, top] in micrometres: {exc}"
        ) from exc

    if (
        not isinstance(data, list)
        or len(data) != 4
        or not all(is_number(v) for v in data)
    ):
        raise error_cls(
            f"{flag} must be a JSON array of four numbers "
            f"[left, bottom, right, top] in micrometres, got {data!r}"
        )

    try:
        left, bottom, right, top = (float(v) for v in data)
    except OverflowError as exc:  # an integer literal past float's range
        raise error_cls(f"{flag} has an edge that is too large: {exc}") from exc
    finite = all(map(is_finite_number, data))
    if require_finite and not finite:
        raise error_cls(
            f"{flag} must be a JSON array of four finite numbers "
            f"[left, bottom, right, top] in micrometres, got {data!r}"
        )
    if finite and (right <= left or top <= bottom):
        raise error_cls(
            f"{flag} must have right > left and top > bottom, got "
            f"[{left}, {bottom}, {right}, {top}]"
        )

    return (left, bottom, right, top)


def region_box(
    kdb_module: Any,
    region_um: tuple[float, float, float, float] | None,
    dbu: float,
    error_cls: type[Exception],
    flag: str = "--region",
) -> Any:
    """The integer-dbu ``kdb.Box`` for the ``region_um`` window, or ``None``
    when there is none -- :func:`~klayout_tools._layout.clip_box` raising
    ``error_cls``, so a verb reports a window its layout cannot hold through
    its own error envelope, naming ``flag``.

    The finiteness check covers a library caller that skips
    :func:`load_region`. A finite coordinate past KLayout's 32-bit range
    leaves the conversion as a ``TypeError`` (``1e7`` um at a 0.001 um dbu),
    a ``RuntimeError`` wrapping an ``OverflowError`` (``1e300`` um), or an
    ``OverflowError`` from ``round`` once ``coordinate / dbu`` is itself
    infinite.
    """
    if region_um is None:
        return None
    if not all(map(is_finite_number, region_um)):
        raise error_cls(
            f"{flag} must be four finite numbers [left, bottom, right, top] "
            f"in micrometres, got {list(region_um)}"
        )
    try:
        return clip_box(kdb_module, region_um, dbu)
    except (OverflowError, RuntimeError, TypeError) as exc:
        left, bottom, right, top = region_um
        raise error_cls(
            f"{flag} [{left}, {bottom}, {right}, {top}] um exceeds the layout "
            f"grid range (dbu {dbu:g} um); shrink it to coordinates the layout "
            "can hold"
        ) from exc
