"""The value slot of converted ``R``/``C`` cards, per PDK runset (issues
#4817, #12562).

``reference.form: "subckt-call"`` writes a resistor or capacitor call as a
plain card with a positional ``0`` where KLayout's stock reader requires a
value. A runset reads that file with its own reader, and the readers differ:

- **Capacitors, every runset.** The ``0`` is removed from converted ``C``
  cards (:func:`drop_capacitor_placeholder`, issue #4817).
- **Resistors, sky130's ``sky130.lvs``.** Its reader appends ``R=0`` to every
  ``R`` card, so the value is given and each positional token before the
  model is a net: the two-terminal card ``R1 a b 0 <class>`` gains a third
  net ``0`` and a correct design reports ``mismatch``. The card is written
  without the slot (:func:`convert_for_runset`, issue #12562).
- **Resistors, every other runset.** The slot stays. gf180mcu's reader tries
  the stock parse first, so ``R1 a b 0 0 ppolyf_u`` is a resistor with its
  bulk on node ``0``; without the value the same card would lose the bulk.
  The IHP runsets get native cards written elsewhere
  (:mod:`~klayout_tools.lvs_runset_sg13g2_cards`).

A card with no value is one the stock reader refuses, and ``klt lvs`` reads
the staged reference again after the run, for the unresolved-call scan and
for ``device_census.reference_source``. Both give up when the read raises, so
a valueless card used to hide an unresolved ``X`` call and leave
``reference_source`` ``null``. :func:`sky130_spice_reader` reads the file the
way the sky130 runset's own reader does.
"""

from __future__ import annotations

import os
from typing import Any

from .netlist_value_slot import resistor_value_omitted

#: What ``SubcircuitModelsReader#parse_element`` of ``sky130.lvs`` appends to
#: a card of each element before the stock parse (pinned runset, 13d2572).
SKY130_SUPPLIED_VALUES = {"C": " C=2e-16", "R": " R=0", "L": " L=0"}


def is_sky130_runset(deck_file: str) -> bool:
    """Whether ``deck_file`` is the sky130 PDK's ``sky130.lvs``."""
    return os.path.basename(deck_file) == "sky130.lvs"


def drop_capacitor_placeholder(text: str, placeholder_classes: dict[str, str]) -> str:
    """Remove the positional ``0`` value from converted capacitor cards.

    The ``"klayout"`` engine ignores the placeholder, but a PDK runset's own
    SPICE reader takes it literally: against the real sky130 ``sky130.lvs`` the
    card ``C1 a b 0 <model> A= P=`` reads ``0`` as an extra net and drops
    ``A``/``P`` (live-verified, issue #4817), while ``C1 a b <model> A= P=``
    compares ``match``."""
    classes = {
        name.lower()
        for name, kind in placeholder_classes.items()
        if kind == "capacitor"
    }
    if not classes:
        return text
    lines = []
    for line in text.split("\n"):
        tokens = line.split()
        if (
            len(tokens) > 4
            and tokens[0][:1] in "Cc"
            and tokens[3] == "0"
            and tokens[4].lower() in classes
        ):
            line = " ".join(tokens[:3] + tokens[4:])
        lines.append(line)
    return "\n".join(lines)


def convert_for_runset(
    text: str, deck: str | None, device_map: Any, deck_file: str
) -> str:
    """``text`` converted to plain-element form for the runset at
    ``deck_file``, each value slot as that runset's reader needs it (see the
    module docstring). Raises
    :class:`~klayout_tools.netlist_normalize.NormalizeError` as the
    conversion does."""
    from .netlist_normalize import convert_reference_netlist

    with resistor_value_omitted(is_sky130_runset(deck_file)):
        result = convert_reference_netlist(text, deck=deck, device_map=device_map)
    return drop_capacitor_placeholder(result.text, result.placeholder_value_classes)


def sky130_spice_reader() -> Any:
    """A SPICE reader that keeps the cards ``sky130.lvs``'s reader keeps.

    Like the runset's delegate it appends the element's value to every
    ``C``/``R``/``L`` card before the stock parse
    (:data:`SKY130_SUPPLIED_VALUES`), so a card with no value is read and the
    positional tokens before the model are nets, exactly as the runset sees
    them. Subcircuit calls stay calls: the unresolved-call scan and the
    source census need the hierarchy, and count a ``DEVICE_LIST`` callee
    themselves.

    Nothing else is relaxed. A card the stock parse refuses even with the
    value supplied still raises, and both callers then give up as before:
    with KLayout 0.30.12 that includes a four-net ``C`` or ``L`` card, which
    the runset's own reader refuses the same way."""
    import klayout.db as kdb

    class _Delegate(kdb.NetlistSpiceReaderDelegate):
        def parse_element(self, s: str, element: str) -> Any:
            return super().parse_element(
                s + SKY130_SUPPLIED_VALUES.get(element, ""), element
            )

    return kdb.NetlistSpiceReader(_Delegate())
