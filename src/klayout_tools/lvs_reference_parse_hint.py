"""The "could not parse reference netlist" message and its hints.

``klt lvs`` reads the reference through ``NetlistSpiceReader``, whose own
diagnostics are terse: for a valueless ``R``/``C``/``L`` card it says only
"Can't find a value for a R, C or L device in <file>, line <n>", naming a
line of a temporary file that is gone before the user reads the error.
:func:`reference_parse_message` adds what the request can act on:

* a valueless card under a request that does not yet opt into the rewrite
  gets the two settings that fix it -- ``reference.form: "subckt-call"``
  with ``reference.deck`` (issue #4670);
* under a request that already carries both, the rewrite ran and left the
  card alone because its model names no class the deck covers, so the note
  says that and names the model instead of implying a missing setting
  (issue #9293, :func:`uncovered_card_note`);
* a source card KLayout rejected for its element letter gets the
  ``reference.source_cards`` remedy (:func:`~klayout_tools.lvs_source_cards
  .source_card_hint`, issue #9183).

Split out of :mod:`~klayout_tools.lvs` (file-size ratchet).
"""

from __future__ import annotations

from collections.abc import Mapping

from .decks import (
    InvalidDeckOptionError,
    UnknownExtractionDeckError,
    get_extraction_deck,
)
from .lvs_source_cards import source_card_hint
from .netlist_capacitor_recovery import resistor_classes_for_deck
from .netlist_plain_r_cards import unvalued_card_models
from .pdk_models import ModelBindingError, build_device_binding_map

#: ``NetlistSpiceReader``'s diagnostic for a valueless ``R``/``C``/``L`` card
#: -- the failure the ``form: "subckt-call"`` + ``deck`` rewrite prevents.
VALUELESS_CARD_ERROR = "Can't find a value for a R, C or L device"


def uncovered_card_note(deck: str, text: str | None) -> str:
    """The note replacing the missing-settings hint when the request already
    carries ``reference.form: "subckt-call"`` and ``reference.deck`` and
    KLayout still rejected a valueless card (issue #9293): the rewrite ran
    and left that card alone because its model names no class the deck
    covers. Names the offending model(s) :func:`unvalued_card_models` finds
    in the converted ``text`` and, for each offending element letter, the
    classes the deck does cover, so the remedy sits in the message.
    """
    offenders = unvalued_card_models(text) if text is not None else {}
    models = list(dict.fromkeys(m for found in offenders.values() for m in found))
    subject = (
        "model " + ", ".join(f"`{model}`" for model in models)
        if models
        else "its model"
    )
    covered: list[str] = []
    if "R" in offenders:
        try:
            resolved = get_extraction_deck(deck)
        except (UnknownExtractionDeckError, InvalidDeckOptionError):
            resolved = None
        if resolved is not None:
            covered = sorted(set(resistor_classes_for_deck(resolved).values()))
    if "C" in offenders:
        try:
            bindings = build_device_binding_map(deck)
        except ModelBindingError:
            bindings = {}
        covered += sorted(k for k, v in bindings.items() if v.kind == "capacitor")
    classes = f" ({', '.join(covered)})" if covered else ""
    return (
        ' (note: the request already carries `reference.form: "subckt-call"` '
        f'with `reference.deck: "{deck}"`, so that rewrite already ran: '
        f"{subject} is not covered by it. A card is rewritten only when its "
        f"model names one of the deck's classes{classes}. Give the card an "
        "explicit value token, or name a covered class)"
    )


def reference_parse_message(
    path: str,
    exc: Exception,
    source_cards: Mapping[str, str] | None = None,
    *,
    form: str = "plain-element",
    deck: str | None = None,
    text: str | None = None,
) -> str:
    """The "could not parse" message, plus a hint when KLayout rejected a
    valueless foundry-style resistor card, or a source card the request did
    not opt out of through ``reference.source_cards`` (issue #9183).

    That hint names the two settings which fix the card -- unless ``form``
    is already ``"subckt-call"`` with a ``deck``, when the rewrite ran and
    the card's model is simply not covered; ``text``, the converted
    reference, then names the model (issue #9293).
    """
    message = f"could not parse reference netlist '{path}': {exc}"
    if VALUELESS_CARD_ERROR in str(exc):
        if form == "subckt-call" and deck:
            message += uncovered_card_note(deck, text)
        else:
            message += (
                " (hint: a foundry-style resistor card with a model name and "
                'W/L but no value token needs `reference.form: "subckt-call"` '
                "together with `reference.deck`, which rewrites it for the "
                "deck's resistor classes)"
            )
    return message + source_card_hint(str(exc), source_cards)
