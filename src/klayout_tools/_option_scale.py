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

The converted netlist carries the scale in its sizes, so :func:`applied`
drops the directive from it: KLayout 0.30.14's own reader applies
``.option scale`` too, and would otherwise scale every size twice.

The directive is read from the netlist's own text, wherever in it the line
appears. One inside a ``.lib`` file is not seen. For a netlist split over
``.include`` files the caller that converts each file
(:func:`~klayout_tools.netlist_normalize_includes.convert_subckt_call_closure`)
reads the directive from the whole closure and binds the one scale with
:func:`netlist_scale`; a file's own declaration still wins. A value that is
not a positive SPICE number, or two declarations that disagree, is a
:class:`~klayout_tools.netlist_normalize.NormalizeError` -- never ignored.
"""

from __future__ import annotations

import contextvars
import math
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from . import _spice_number as spice_number
from ._spice_text import strip_spice_inline_comment
from ._spice_tokens import split_spice_tokens

#: The dot-cards ngspice reads as ``.options``: the word and the
#: abbreviations that are not another card's (``.op`` is the operating point).
_OPTION_CARDS = frozenset({".opt", ".opti", ".option", ".options"})

#: ``scale=<value>`` among the card's other options.
_SCALE_RE = re.compile(r"(?<![^\s,])scale\s*=\s*([^\s,;]*)", re.IGNORECASE)

_SCALE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "klt_spice_option_scale", default=None
)


def _scale_value(raw: str) -> float | None:
    """``raw`` as a positive finite SPICE number, else ``None``."""
    value = spice_number.parse(raw)
    if value is not None and math.isfinite(value) and value > 0:
        return value
    return None


def spellings(lines: Iterable[str]) -> Iterator[str]:
    """The value of every ``scale=`` on an options card of ``lines``, as
    written: for a reader that needs the decimal, not :func:`declared`'s
    float."""
    for line in lines:
        card = strip_spice_inline_comment(line.strip())
        head = card.split(None, 1)[:1]
        if head and head[0].lower() in _OPTION_CARDS:
            yield from (match.group(1) for match in _SCALE_RE.finditer(card))


def declared(lines: Iterable[str]) -> float | None:
    """The ``.option scale`` ``lines`` declare, or ``None`` when they declare
    none. Equal declarations count as one; the first spelling seen is the
    one an error names."""
    from .netlist_normalize import NormalizeError  # keeps the pair acyclic

    seen: dict[float, str] = {}
    for raw in spellings(lines):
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


def _consume(line: str) -> str | None:
    """``line`` rewritten for a netlist whose geometry already carries the
    scale, or ``None`` when ``line`` is not an options card with one.

    The converted netlist spells every size in absolute SI, so the directive
    must not reach the reader: KLayout 0.30.14 honours ``.option(s) scale``
    itself (0.30.13 skipped the card), which would scale every size a second
    time. The card's other options stay; a card with nothing else left becomes
    a comment, so the output's line numbering is unchanged."""
    card = strip_spice_inline_comment(line.strip())
    head = card.split(None, 1)[:1]
    match = _SCALE_RE.search(card)
    if match is None or not head or head[0].lower() not in _OPTION_CARDS:
        return None
    rest = _SCALE_RE.sub("", card.split(None, 1)[1])
    rest = re.sub(r",(?:\s*,)+", ",", rest).strip(" \t,")
    rest = re.sub(r"[ \t]+", " ", rest)
    if not rest:
        return f"* klt: {head[0]} scale={match.group(1)} applied to the device sizes"
    return f"{head[0]} {rest}"


def applied(lines: Iterable[str]) -> Iterator[str]:
    """``lines`` with the scale each options card declares consumed: the
    lines the converter reads once the sizes carry the scale (see
    :func:`_consume`)."""
    for line in lines:
        yield _consume(line) or line


# Powers of the length scale for native SPICE device parameters. Electrical
# values (including L on an inductor) and instance counts are dimensionless
# with respect to this scale.
_GEOMETRY = {
    "m": {"l": 1, "w": 1, "ps": 1, "pd": 1, "as": 2, "ad": 2},
    "r": {"l": 1, "w": 1, "p": 1, "a": 2},
    "c": {"p": 1, "a": 2},
    "d": {"p": 1, "a": 2},
    "q": {"pe": 1, "pb": 1, "pc": 1, "ae": 2, "ab": 2, "ac": 2},
}


def _end_of_primitive(tokens: list[str]) -> int:
    """Locate KLayout's trailing * comment outside an assignment expression."""
    operators = tuple("+-*/^&|!<>=?:")
    unquoted_expr = needs_operand = False
    for index, token in enumerate(tokens):
        if unquoted_expr and (needs_operand or token.startswith(operators)):
            needs_operand = token.endswith(operators)
            continue
        if token.startswith("*"):
            return index
        _, equals, value = token.partition("=")
        unquoted_expr = bool(equals) and not value.startswith(("{", "'", '"'))
        needs_operand = unquoted_expr and value.endswith(operators)
    return len(tokens)


def plain_card(line: str) -> str:
    """Bake the consumed scale into a native primitive's geometry.

    Let the SPICE reader evaluate the original assignments first. In
    particular, expressions can depend on subcircuit arguments or earlier
    parameters on the same card. Its MOS L/W and diffusion area defaults
    also participate in scaling when omitted from the instance.
    """
    scale = current()
    if scale is None or scale == 1:
        return line
    card = strip_spice_inline_comment(line)
    kind = card.lstrip()[:1].lower()
    dimensions = _GEOMETRY.get(kind)
    if dimensions is None:
        return line
    tokens = split_spice_tokens(card)
    end = _end_of_primitive(tokens)
    names = {token.partition("=")[0].lower() for token in tokens[1:end] if "=" in token}
    if kind == "m":
        names.update(("l", "w", "ad", "as"))
    multipliers = {1: f"*{scale!r}", 2: f"*{scale!r}*{scale!r}"}
    overrides = [
        f"{key}={{{key}{multipliers[power]}}}"
        for key, power in dimensions.items()
        if key in names
    ]
    if not overrides:
        return line
    return " ".join([*tokens[:end], *overrides, *tokens[end:]]) + line[len(card) :]


@contextmanager
def netlist_scale(scale: float | None) -> Iterator[None]:
    """Hold ``scale`` as the netlist's own for the block: a file converted
    inside it that declares no ``.option scale`` takes it (issue #9542).

    A netlist split over ``.include`` files is one netlist, and KLayout's
    reader applies the directive to every file of it, so
    :func:`~klayout_tools.netlist_normalize_includes.convert_subckt_call_closure`
    reads the declaration from the whole closure and binds the one scale
    here before converting each file. ``None`` binds no scale."""
    token = _SCALE.set(scale)
    try:
        yield
    finally:
        _SCALE.reset(token)


@contextmanager
def bound(lines: Iterable[str]) -> Iterator[None]:
    """Hold the scale ``lines`` declare for the block -- or the netlist's
    (:func:`netlist_scale`) when they declare none; ``None`` for no scale."""
    own = declared(lines)
    token = _SCALE.set(own if own is not None else _SCALE.get())
    try:
        yield
    finally:
        _SCALE.reset(token)


def current() -> float | None:
    """The scale in force: ``None`` when the netlist declares none."""
    return _SCALE.get()
