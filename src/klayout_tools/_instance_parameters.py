"""Which instance parameters a ``subckt-call`` conversion read (issue #10538).

:mod:`~klayout_tools.netlist_normalize` turns a device subcircuit call into a
plain-element card. It carries the card's geometry, expands or checks a
multiplier, and drops every other instance parameter: the plain-element form
has nowhere to put ``par=2`` on a MIM capacitor or ``s=2`` on a poly resistor.
A compare of the converted netlist therefore says nothing about a dropped
parameter, while a simulator reading the same card sees a different device.

This module records what was dropped, so a caller can say so. Inside a
:func:`recording`, every card the converter converts hands its parameter map
to :func:`tracked`, which returns a map that remembers each value the
converter then consults. Each parameter a card states is then one of:

* **read** -- its value shaped the converted card, or it states a unit multiplier
  or repeats a multiplier the card already carries;
* **ignored** -- it is on :data:`_IGNORED`, the short list of parameters the
  conversion documents as not carried for that device kind;
* **dropped** -- anything else: the conversion never looked at it, or it
  checked the value and then left it off the card (a resistor's ``m=0.5``:
  only a multiplier above 1 is refused), which the converter states by
  calling :func:`unused`.

Outside a :func:`recording` nothing is recorded and :func:`tracked` returns
its argument, so every other caller of the converter is unaffected. The
active recording lives in a :class:`~contextvars.ContextVar`, like the
netlist scale in :mod:`~klayout_tools._option_scale`: the converter's call
chain is deep and size-ratcheted, and this keeps the record out of every
signature on it.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

#: Parameters the conversion documents as not carried, per device kind
#: (``netlist_normalize``'s module docstring; docs/cli/lvs.md, "Conversion
#: (opt-in)"). For a MOS call these are the schematic symbol's estimates of
#: layout-dependent parasitics, which ``klt extract`` does not carry either,
#: and non-unit ``mult``, which is only checked to be numeric
#: (``netlist_normalize._check_mos_mult``) because in the sky130 model it
#: feeds the mismatch expressions and never the device card. A schematic
#: exporter writes them on every MOS card, so they are reported apart from
#: the parameters the conversion drops without having a stated reason to.
_IGNORED: Mapping[str, frozenset[str]] = {
    "mos": frozenset({"ad", "as", "pd", "ps", "nrd", "nrs", "sa", "sb", "sd", "mult"})
}


class CardRef(NamedTuple):
    """One converted reference card: its instance name as the file spells it
    and the ``.subckt`` that holds it (lower-cased; ``None`` outside every
    ``.subckt``)."""

    instance: str
    circuit: str | None


class ClassParameters(NamedTuple):
    """What the conversion did with the instance parameters of one device
    class.

    ``cards`` counts the converted cards of the class. ``read`` is every
    parameter name the conversion used on at least one of them and
    ``ignored`` every name on the kind's documented not-carried list that a
    card states, both sorted. ``dropped`` maps each other parameter name the
    conversion did not use on at least one card to those cards, in
    conversion order; the names are sorted. A name can be in both ``read``
    and ``dropped``: a resistor's ``m`` when one card states 1 and another
    0.5, a diode's ``pj`` when only one of two cards also states ``perim``.
    """

    device_class: str
    kind: str
    cards: int
    read: tuple[str, ...]
    ignored: tuple[str, ...]
    dropped: dict[str, list[CardRef]]


class _Tracked(dict[str, str]):
    """A card's parameter map that remembers which values were consulted,
    and which of those the converter then declared :func:`unused`.
    A membership test consults nothing: the converters use one to ask whether
    a card states a parameter before reading its value."""

    def __init__(self, params: Mapping[str, str]) -> None:
        super().__init__(params)
        self.consulted: set[str] = set()
        self.unused: set[str] = set()

    def __getitem__(self, key: str) -> str:
        value = super().__getitem__(key)
        self.consulted.add(key)
        return value

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            self.consulted.add(key)
        return super().get(key, default)


class _Card(NamedTuple):
    device_class: str
    kind: str
    ref: CardRef
    params: _Tracked


def _represented_multiplier(card: _Card, name: str, raw: str) -> bool:
    """A unit count needs no expansion. Sky130 bipolar symbols also write
    the same emitter count twice, as ``m`` and the ``mult`` carried onto NE.
    """
    if name not in {"m", "nf", "mf", "mult", "ng"}:
        return False
    try:
        value = Decimal(raw)
        if not value.is_finite():
            return False
        if value == 1:
            return True
        return (
            card.kind == "bipolar"
            and name == "m"
            and "mult" in card.params.consulted
            and value == Decimal(card.params["mult"])
        )
    except InvalidOperation:
        return False


class InstanceParameters:
    """The cards one :func:`recording` saw converted."""

    def __init__(self) -> None:
        self._cards: list[_Card] = []

    def clear(self) -> None:
        """Forget every card recorded so far (their file is read unconverted)."""
        self._cards.clear()

    def classes(self) -> list[ClassParameters]:
        """One :class:`ClassParameters` per device class, sorted by class
        name. Read after the conversion finished: a card's record is complete
        only once its converter returned."""
        grouped: dict[str, list[_Card]] = {}
        for card in self._cards:
            grouped.setdefault(card.device_class, []).append(card)
        rows = []
        for device_class in sorted(grouped):
            cards = grouped[device_class]
            read: set[str] = set()
            ignored: set[str] = set()
            dropped: dict[str, list[CardRef]] = {}
            for card in cards:
                not_carried = _IGNORED.get(card.kind, frozenset())
                used = card.params.consulted - card.params.unused - not_carried
                for name, value in card.params.items():
                    if name in used or _represented_multiplier(card, name, value):
                        read.add(name)
                    elif name in not_carried:
                        ignored.add(name)
                    else:
                        dropped.setdefault(name, []).append(card.ref)
            rows.append(
                ClassParameters(
                    device_class,
                    cards[0].kind,
                    len(cards),
                    tuple(sorted(read)),
                    tuple(sorted(ignored)),
                    dict(sorted(dropped.items())),
                )
            )
        return rows


_RECORDING: contextvars.ContextVar[InstanceParameters | None] = contextvars.ContextVar(
    "klt_instance_parameters", default=None
)

#: The plain ``C``/``R`` card being converted, when there is one. A plain
#: ``C`` card reaches the converter rewritten as an ``X`` call, so the name
#: the converter sees is not the one in the file.
_PLAIN_CARD: contextvars.ContextVar[CardRef | None] = contextvars.ContextVar(
    "klt_instance_parameters_plain_card", default=None
)


@contextmanager
def recording() -> Iterator[InstanceParameters]:
    """Record the cards converted inside the block.

    A recording opened inside another joins it when its block ends, and is
    discarded when the block raises: a file whose conversion is refused is
    read as written, so none of its cards was converted.
    """
    recorded = InstanceParameters()
    enclosing = _RECORDING.get()
    token = _RECORDING.set(recorded)
    try:
        yield recorded
    finally:
        _RECORDING.reset(token)
    if enclosing is not None:
        enclosing._cards.extend(recorded._cards)


@contextmanager
def plain_card(name_token: str, subckt_scope: str) -> Iterator[None]:
    """Name the plain device card converted inside the block, so the record
    spells its instance as the file does."""
    if _RECORDING.get() is None:
        yield
        return
    token = _PLAIN_CARD.set(CardRef(name_token, subckt_scope or None))
    try:
        yield
    finally:
        _PLAIN_CARD.reset(token)


def tracked(
    params: dict[str, str], name_token: str, subckt_scope: str, lookup: Any
) -> dict[str, str]:
    """``params`` as the map the converter of this card reads from.

    Inside a :func:`recording` the card is recorded under ``lookup``'s device
    class and the returned map remembers each value consulted; otherwise
    ``params`` itself is returned. ``name_token`` and ``subckt_scope`` locate
    the card (a :func:`plain_card` block overrides both).
    """
    recorded = _RECORDING.get()
    if recorded is None:
        return params
    ref = _PLAIN_CARD.get() or CardRef(name_token, subckt_scope or None)
    watched = _Tracked(params)
    recorded._cards.append(_Card(lookup.device_class, lookup.kind, ref, watched))
    return watched


def unused(params: Mapping[str, str], name: str) -> None:
    """Record that the converter read ``name`` only to check it and leaves its
    value off the converted card, so the parameter is dropped, not read. Does
    nothing for a map :func:`tracked` did not wrap."""
    if isinstance(params, _Tracked):
        params.unused.add(name)


__all__ = [
    "CardRef",
    "ClassParameters",
    "InstanceParameters",
    "plain_card",
    "recording",
    "tracked",
    "unused",
]
