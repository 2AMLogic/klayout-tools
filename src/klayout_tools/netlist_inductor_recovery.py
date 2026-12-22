"""Reference-side recovery of a deck's spiral-inductor classes (issues #6726,
#10071).

``klt extract`` writes an extracted ``inductor`` as an ``X`` subcircuit-call
card (``XD_$1 a b vsubs inductor PARAMS:``) and a centre-tapped ``inductor3``
as a four-net one (``XD_$1 a b c vsubs inductor3 PARAMS:``): neither has a
native SPICE element letter, and the last terminal is the substrate or well.
Read back through a plain ``kdb.NetlistSpiceReader`` such a card degrades to
an abstract circuit compared by name, invisible to the device census -- the
same gap #1942 closed for MoM capacitors. :func:`inductor_classes_for_deck`
reads the owning deck's ``inductors`` table and :func:`recover_inductor_x_card`
turns a card naming one of those classes, with the class's own count of nets,
back into a real device of
:func:`klayout_tools.extract_inductor_device.inductor_device_class` -- the class
the extraction side registers -- so both sides of a compare agree on the
shape.

IHP's own reference CDL writes the same devices as model-bearing ``L`` cards
with three or four nodes, which ``kdb.NetlistSpiceReader`` rejects before any
delegate runs; that spelling is not recovered here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from ._spice_text import strip_spice_inline_comment
from .netlist_class_registry import shared_device_class
from .netlist_normalize_scan import recovery_subckt_names

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, InductorDevice


def inductor_classes_for_deck(
    deck: ExtractionDeck | None,
) -> dict[str, InductorDevice]:
    """``{<UPPER-CASED class name>: <deck entry>}`` for every spiral inductor
    class ``deck`` declares -- the table
    :func:`~klayout_tools.netlist_capacitor_recovery
    .make_capacitor_class_recovery_reader`'s ``inductor_classes`` parameter
    wants. The entry carries the class's terminal shape, which is what sizes
    a card (three nets for ``inductor``, four for ``inductor3``). ``None``
    (no deck resolved for this side of the compare) returns ``{}``: the
    ``X`` card then degrades to the abstract-circuit fallback, like any
    other unrecognised card."""
    if deck is None:
        return {}
    return {inductor.name.upper(): inductor for inductor in deck.inductors}


def bare_inductor_x_cards(
    cards: list[str], text: str, path: str, classes: Mapping[str, InductorDevice]
) -> list[str]:
    """``"<name> (<class>)"`` for every ``X`` card naming one of ``classes``
    that the input does not define as a subcircuit, with exactly that
    class's terminals in nets and nothing else -- ``klt extract``'s
    parameterless winding shape (``X<name> a b vsubs inductor PARAMS:``)."""
    missing = classes.keys() - recovery_subckt_names(text, path, set(classes))
    if not missing:
        return []
    found = []
    for line in cards:
        tokens = strip_spice_inline_comment(line).split()
        if tokens and tokens[-1].upper() == "PARAMS:":
            tokens.pop()
        if len(tokens) < 3 or tokens[0][0].upper() != "X":
            continue
        model = tokens[-1].upper()
        entry = classes.get(model)
        if (
            entry is not None
            and model in missing
            and len(tokens) == len(entry.terminals) + 2
        ):
            found.append(f"{tokens[0]} ({entry.name})")
    return found


def recover_inductor_x_card(
    circuit: kdb.Circuit,
    name: str,
    model: str,
    nets: Sequence[kdb.Net],
    inductor_lookup: Mapping[str, InductorDevice],
    registry: dict[str, kdb.DeviceClass],
) -> bool:
    """Recover one ``X`` card naming a deck inductor class as a real device of
    that class. Reports whether the card was handled; a name match whose net
    count is not the class's terminal count reports ``False`` (never seen in
    practice) so the caller falls through to the default handler rather than
    misconnecting a terminal. All cards naming one class share a single
    ``DeviceClass`` object (``shared_device_class``)."""
    # Lazy, like ``netlist_capacitor_recovery``'s own ``from .extract import``:
    # this text-level module should not pull in the extraction stack at import.
    from .extract_inductor_device import inductor_device_class

    entry = inductor_lookup.get(model.upper())
    if entry is None:
        return False
    device_class = shared_device_class(
        circuit.netlist(),
        entry.name,
        lambda: inductor_device_class(entry.name, entry.centre_tap),
        registry,
    )
    terminals = device_class.terminal_definitions()
    if len(nets) != len(terminals):
        return False
    device = circuit.create_device(device_class, name)
    for net, terminal in zip(nets, terminals, strict=True):
        device.connect_terminal(terminal.name, net)
    return True
