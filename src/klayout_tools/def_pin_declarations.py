"""A DEF ``PINS`` section as ``--def-pins`` reads it (issue #12590).

A pin record is ``- <pinName> [+ NET <netName>] ... ;``. The declared set has
always been the NET names (issue #961: the post-route SPEF flow names ports by
net), but the text a DEF->GDS merge draws on a port's pad is the *pin* name. So
a record whose two names differ has two spellings, and a conductor carrying
either one is that port. :class:`DefPinNames` keeps the NET names as the set
and records the other spelling beside them; the scan that builds one is
:func:`klayout_tools.place_and_route_sta.def_pin_names`.

Stdlib only, so ``place_and_route_sta`` can import it without ``extract``.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any


class DefPinNames(frozenset[str]):
    """The NET names a DEF ``PINS`` section declares, plus ``pin_names``: for
    each NET name, the record names spelled differently from it (sorted).

    It compares, hashes, sorts and serialises as the plain NET-name set, so
    every consumer that predates the second spelling is unchanged. Set
    algebra and ``frozenset(...)`` return a plain set without ``pin_names``;
    pass the object itself on to keep them.
    """

    pin_names: dict[str, tuple[str, ...]]

    def __new__(
        cls,
        nets: Iterable[str] = (),
        pin_names: Mapping[str, Iterable[str]] | None = None,
    ) -> DefPinNames:
        self = super().__new__(cls, nets)
        others = {
            net: tuple(sorted(set(pins) - {net}))
            for net, pins in sorted((pin_names or {}).items())
            if net in self
        }
        self.pin_names = {net: pins for net, pins in others.items() if pins}
        return self


def label_nets(def_pins: Collection[str]) -> dict[str, str]:
    """Each label spelling that stands for a declaration, mapped to that
    declaration's NET name. A NET name always stands for itself, so a record
    name that is also another record's NET name is not a second spelling.
    A plain set (``--pins``, a replayed echo) maps every name to itself.
    """
    nets: dict[str, str] = {}
    for net, pins in getattr(def_pins, "pin_names", {}).items():
        for pin in pins:
            nets.setdefault(pin, net)
    nets.update((net, net) for net in def_pins)
    return nets


def match_promoted(
    def_pins: Collection[str], promoted: Iterable[str]
) -> tuple[set[str], set[str]]:
    """Reconcile promoted net names against ``def_pins``.

    KLayout joins every label on one conductor into a comma-separated
    ``Net.name``, so a net is a declared port when *any* component is a
    spelling of a declaration (issues #1390, #1687). Returns ``(matched,
    undeclared)``: the NET names of the declarations found -- once each,
    whichever spellings a conductor carries -- and the promoted names
    carrying none, which the caller demotes.
    """
    nets = label_nets(def_pins)
    matched: set[str] = set()
    undeclared: set[str] = set()
    for name in promoted:
        hit = {nets[label] for label in name.split(",") if label in nets}
        if hit:
            matched |= hit
        else:
            undeclared.add(name)
    return matched, undeclared


def spellings(def_pins: Collection[str], nets: Iterable[str]) -> frozenset[str]:
    """Every label spelling of the declarations named by ``nets``."""
    pin_names = getattr(def_pins, "pin_names", {})
    return frozenset(name for net in nets for name in (net, *pin_names.get(net, ())))


def describe(def_pins: Collection[str], nets: Iterable[str]) -> str:
    """``nets`` as prose, each NET name followed by its differing record
    name(s): ``u.extra (pin extra)``."""
    pin_names = getattr(def_pins, "pin_names", {})
    return ", ".join(
        f"{net} (pin {', '.join(pin_names[net])})" if net in pin_names else net
        for net in nets
    )


def pin_names_field(def_pins: Collection[str]) -> dict[str, Any]:
    """The ``def_pin_promotion.pin_names`` field: ``{net: [record names]}``
    for the records whose two names differ, and no field at all when none
    does -- so a report on an ordinary DEF is unchanged.
    """
    pin_names = getattr(def_pins, "pin_names", {})
    if not pin_names:
        return {}
    return {"pin_names": {net: list(pins) for net, pins in pin_names.items()}}


def identity(def_pins: Collection[str] | None) -> dict[str, Any] | None:
    """What of ``def_pins`` decides which nets an extraction promotes, as
    JSON: the NET names and the record names beside them. ``None`` when no
    set was given."""
    if not def_pins:
        return None
    return {"nets": sorted(def_pins), **pin_names_field(def_pins)}


def from_report(names: Collection[str] | None, promotion: Any) -> Any:
    """Rebuild the declared set from a report's ``def_pins`` echo and its
    ``def_pin_promotion`` block, for a rerun. A block without a well-formed
    ``pin_names`` leaves ``names`` as it is."""
    pin_names = promotion.get("pin_names") if isinstance(promotion, dict) else None
    if names is None or not isinstance(pin_names, dict):
        return names
    if not all(
        isinstance(pins, list) and all(isinstance(pin, str) for pin in pins)
        for pins in pin_names.values()
    ):
        return names
    return DefPinNames(names, pin_names)
