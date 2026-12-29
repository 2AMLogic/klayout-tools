"""The SPICE reader ``klt lvs`` reads both sides' plain-element netlist with.

Split out of ``lvs.py``, where the layout and the reference read each built it
in place.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from .decks import (
    InvalidDeckOptionError,
    UnknownExtractionDeckError,
    get_extraction_deck,
)
from .netlist_capacitor_recovery import (
    custom_device_classes_for_deck,
    make_capacitor_class_recovery_reader,
    parse_capacitor_class_comments,
    resistor_classes_for_deck,
)
from .netlist_card_log import CardLog
from .netlist_inductor_recovery import inductor_classes_for_deck
from .netlist_normalize_scan import recovery_subckt_names
from .netlist_plain_r_cards import deck_resistor_model_classes

if TYPE_CHECKING:
    import klayout.db as kdb


def deck_spice_reader(
    text: str,
    path: str,
    deck: str | None,
    deck_options: Mapping[str, str] | None,
    card_log: CardLog,
) -> kdb.NetlistSpiceReader:
    """The reader for the netlist ``text``, as read from ``path``.

    It recovers the device classes a ``klt extract`` netlist cannot spell: a
    bare ``C`` card's from its comment (issue #1876; a missing or malformed one
    leaves KLayout's generic class) and, given ``deck``, an ``X`` card's
    (issues #1942, #1157, #6726). A ``deck`` that does not resolve recovers
    none: the caller reports the bad name or option. ``card_log`` collects the
    cards read as devices (issue #10568).
    """
    custom_device_classes = custom_device_classes_for_deck(None)
    resistor_classes: dict[str, str] = {}
    inductor_classes = inductor_classes_for_deck(None)
    if deck:
        try:
            resolved = get_extraction_deck(deck, deck_options)
        except (UnknownExtractionDeckError, InvalidDeckOptionError):
            resolved = None
        if resolved is not None:
            custom_device_classes = custom_device_classes_for_deck(resolved)
            resistor_classes = resistor_classes_for_deck(resolved)
            inductor_classes = inductor_classes_for_deck(resolved)
    return make_capacitor_class_recovery_reader(
        parse_capacitor_class_comments(text),
        custom_device_classes=custom_device_classes,
        resistor_classes=resistor_classes,
        resistor_model_classes=deck_resistor_model_classes(deck),
        inductor_classes=inductor_classes,
        defined_subckt_names=recovery_subckt_names(
            text,
            path,
            custom_device_classes.keys()
            | resistor_classes.keys()
            | inductor_classes.keys(),
        ),
        card_log=card_log,
    )
