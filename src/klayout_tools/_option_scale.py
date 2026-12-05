"""A SPICE netlist's own ``.option scale`` directive (issue #9069).

A PDK library's simulation SPICE states its geometry convention in the
netlist itself: sky130's standard cells write SI-scaled sizes such as
``w=420000u l=150000u`` and rely on an ambient ``.option scale=1.0u``.
ngspice multiplies every geometry value by that scale after parsing it,
whatever its spelling -- measured on ngspice-47, which read ``w=2u``,
``w=2``, ``w={2*ww}`` (``.param ww=420000u``) and a subcircuit call's
``w=420000u`` forwarded through ``{l}``/``{w}`` all as micrometre-sized
devices under ``.option scale=1u``. A reader that ignores the directive
makes every such device 1e6x too large.

:func:`bound` resolves the directive once per netlist and holds the value in
a :class:`~contextvars.ContextVar` for the duration of one
:func:`~klayout_tools.netlist_normalize.convert_reference_netlist` call, so
:func:`~klayout_tools.netlist_normalize._parse_um` and
:func:`~klayout_tools._diode_card._parse_um2` apply it without a new
parameter on every converter between them (the pattern
``synthesize_timeout.py`` uses for the same reason), and it never leaks into
a later conversion. The netlist's own statement is the only source: a scale
is never inferred from ``deck`` or from a value's magnitude, so a suffixed
literal in a netlist that declares nothing stays absolute SI.

The directive is read from the netlist's own text, wherever in it the line
appears. One inside an ``.include``d or ``.lib`` file is not seen. A value
that is not a positive SPICE number, or two declarations that disagree, is
a :class:`~klayout_tools.netlist_normalize.NormalizeError` -- never ignored.
"""

from __future__ import annotations

import contextvars
import math
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from . import _spice_number as spice_number
from ._spice_text import strip_spice_inline_comment

#: The dot-cards ngspice reads as ``.options``: the word and the
#: abbreviations that are not another card's (``.op`` is the operating point).
_OPTION_CARDS = frozenset({".opt", ".opti", ".option", ".options"})

#: ``scale=<value>`` among the card's other options.
_SCALE_RE = re.compile(r"(?<![\w.])scale\s*=\s*([^\s,;]+)", re.IGNORECASE)

_SCALE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "klt_spice_option_scale", default=None
)


def _scale_value(raw: str) -> float | None:
    """``raw`` as a positive finite SPICE number, else ``None``."""
    value = spice_number.parse(raw)
    if value is not None and math.isfinite(value) and value > 0:
        return value
    return None


def declared(lines: Iterable[str]) -> float | None:
    """The ``.option scale`` ``lines`` declare, or ``None`` when they declare
    none. Equal declarations count as one; the first spelling seen is the
    one an error names."""
    from .netlist_normalize import NormalizeError  # keeps the pair acyclic

    seen: dict[float, str] = {}
    for line in lines:
        card = strip_spice_inline_comment(line.strip())
        head = card.split(None, 1)[:1]
        match = (
            _SCALE_RE.search(card)
            if head and head[0].lower() in _OPTION_CARDS
            else None
        )
        if match is None:
            continue
        raw = match.group(1)
        value = _scale_value(raw)
        if value is None:
            raise NormalizeError(
                f"'.option scale={raw}' is not a positive SPICE number "
                "(e.g. 1.0u or 1e-6), so the device geometry of this "
                "netlist cannot be read -- write a plain value"
            )
        seen.setdefault(value, raw)
    if not seen:
        return None
    if len(seen) > 1:
        raise NormalizeError(
            "the netlist declares conflicting '.option scale' values ("
            + ", ".join(seen.values())
            + "); klt lvs applies one scale to the whole netlist"
        )
    return next(iter(seen))


@contextmanager
def bound(lines: Iterable[str]) -> Iterator[None]:
    """Hold the scale ``lines`` declare for the block (``None`` for none)."""
    token = _SCALE.set(declared(lines))
    try:
        yield
    finally:
        _SCALE.reset(token)


def current() -> float | None:
    """The scale in force: ``None`` when the netlist declares none."""
    return _SCALE.get()
