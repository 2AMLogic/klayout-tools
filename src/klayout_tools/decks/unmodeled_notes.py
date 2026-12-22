"""Plain-language notes on groups of unmodeled rules (issue #8663).

``coverage.unmodeled_rules`` lists ids only, and the text report abbreviates
that list after eight of them, so a reader of a ``clean`` verdict cannot tell
from it that a whole *family* of checks is absent. A deck declares one note per
such family here, and ``klt drc`` surfaces them as ``coverage.unmodeled_notes``
so the family is stated in a sentence, with no rule-id lookup.

A note describes what the deck can and cannot check, for any input. It makes
no claim about whether a particular shape violates a foundry rule, and it is
emitted whether or not the layers it names are drawn in the stream.

A family the open runsets give no rule id (sky130 latch-up and ESD, issue
#10385) has a note with empty ``rules``: the note is then its only disclosure,
and it also carries the deck's decision -- ``disposition``, ``reason``,
``missing`` and ``markers`` (see :data:`.sky130_tap.LATCHUP_NOTES`).

Kept out of ``decks/__init__.py`` and ``drc.py``, both at their file-size
ceiling (``file-size-baseline.json``).
"""

from __future__ import annotations

from typing import Any

from . import get_unmodeled_rules
from .sky130_tap import LATCHUP_NOTES

#: Notes the curated sky130 deck declares. ``rules`` must be a subset of
#: ``sky130_unmodeled.UNMODELED_RULES`` (``tests/test_drc_sky130_implants.py``
#: enforces it), so implementing one of these rules forces the note to be
#: revisited rather than left claiming it is unchecked.
#:
#: ``implant_enclosure_overlap``: the nsdm/psdm enclosure and overlap family
#: (``n/psdm.5a``, ``5b``, ``6``, ``7``, ``8``) and the implant *area* rules
#: (``n/psdm.10a``, ``10b``). The deck checks only the implant layers' own
#: angle, ongrid, space and width rules.
SKY130_UNMODELED_NOTES: tuple[dict[str, Any], ...] = (
    {
        "topic": "implant_enclosure_overlap",
        "rules": (
            "n/psdm.10a",
            "n/psdm.10b",
            "n/psdm.5a",
            "n/psdm.5b",
            "n/psdm.6",
            "n/psdm.7",
            "n/psdm.8",
        ),
        "description": (
            "The curated sky130 deck does not check nsdm/psdm implant "
            "enclosure of diffusion and tap, overlap of the implants with "
            "them, or implant area. A clean verdict says nothing about "
            "whether diffusion or tap has implant over it."
        ),
    },
    # Latch-up tap distance; guard ring and ESD (issue #10385). No rule ids.
    *LATCHUP_NOTES,
)

_NOTES_BY_DECK: dict[str, tuple[dict[str, Any], ...]] = {
    "sky130": SKY130_UNMODELED_NOTES,
}


def get_unmodeled_notes(name: str) -> list[dict[str, Any]]:
    """Return ``name``'s notes as JSON-ready ``{"topic", "rules",
    "description"}`` objects, ``rules`` sorted. A note that records a decision
    also has ``disposition``, ``reason``, ``missing`` and ``markers``.

    A note is a statement about the deck, not about any input, so it does not
    depend on which layers a stream draws. A deck that declares none (and an
    unregistered name) returns an empty list, so one deck's note never leaks
    into another's report. Each call returns fresh objects.
    """
    return [
        {
            **{k: list(v) if isinstance(v, tuple) else v for k, v in note.items()},
            "rules": sorted(note["rules"]),
        }
        for note in _NOTES_BY_DECK.get(name, ())
    ]


def unmodeled_coverage(name: str) -> dict[str, Any]:
    """The deck-static "what this deck does not model" part of ``klt drc``'s
    ``coverage`` block: ``unmodeled_rules`` and, only when the deck declares
    notes, ``unmodeled_notes``. The key is absent (not ``[]``) otherwise, so a
    deck without notes emits an unchanged ``coverage`` block.
    """
    notes = get_unmodeled_notes(name)
    return {
        "unmodeled_rules": get_unmodeled_rules(name),
        **({"unmodeled_notes": notes} if notes else {}),
    }
