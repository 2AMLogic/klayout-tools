"""Which SPICE card a compared device was read from (issue #10568).

Two steps between a netlist file and the devices ``klt lvs`` compares lose
that: KLayout's reader drops a card's element letter (``M1`` and ``R1`` are
both ``1``), and the ``form: "subckt-call"`` conversion renames the card
(``XM1`` becomes ``M1``, or ``M1_m0``/``M1_m1`` for ``m=2``). Each records what
it did in one of the two logs here, and
:func:`~klayout_tools.lvs_device_identity.stamp_read_devices` joins them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .netlist_normalize_scan import spice_name_key

#: ``(circuit name, element letter, device name)`` of every device card a
#: SPICE reader delegate built a device from, in read order.
CardLog = list[tuple[str, str, str]]

#: ``(subckt name, emitted card name) -> source card name``, all upper-cased,
#: as :func:`record_card_sources` collects it. The subckt is ``""`` for a card
#: outside every ``.subckt`` of its file; a ``None`` value is a name two source
#: cards were converted to.
CardSources = Mapping[tuple[str, str], str | None]


def logged_delegate(delegate_class: Any, card_log: CardLog | None) -> Any:
    """An instance of the ``NetlistSpiceReaderDelegate`` subclass
    ``delegate_class`` that adds every card it reads as a device to
    ``card_log`` (``None`` logs nothing)."""
    if card_log is None:
        return delegate_class()
    log = card_log

    class _LoggedDelegate(delegate_class):
        def element(self, circuit: Any, letter: str, name: str, *card: Any) -> bool:
            is_device = bool(super().element(circuit, letter, name, *card))
            if is_device:
                log.append((circuit.name, letter, name))
            return is_device

    return _LoggedDelegate()


def record_card_sources(
    sources: dict[tuple[str, str], str | None] | None,
    subckt: str,
    card: str,
    emitted: str,
) -> None:
    """Note in ``sources`` that the card named ``card`` of ``.subckt``
    ``subckt`` was converted to the card(s) ``emitted``; an instance
    multiplier writes several. Names are upper-cased, as the reader has them."""
    if sources is None:
        return
    source = spice_name_key(card)
    for line in emitted.splitlines():
        key = (spice_name_key(subckt), spice_name_key(line.split(None, 1)[0]))
        sources[key] = source if sources.get(key, source) == source else None
