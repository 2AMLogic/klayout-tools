"""What an ``X`` card naming a deck's device class means on a pre-extracted
``layout.netlist`` (issues #3078 and #9923).

Since issue #1157 ``klt extract`` writes a bulk-bearing drawn resistor as an
``X`` subcircuit call (an inductor since #6726, a MoM capacitor since
#1942/#2355), and ``klt lvs`` reads such a card back as a device only through
a deck's own class tables -- i.e. only when ``layout.deck`` is given, which is
also the switch that turns the resistor ``fixed_offset_ohm`` correction on
(issue #585). Without the deck the card degrades to KLayout's abstract
circuit and its parameters drop out of the device-level comparison.

Two guards on that shape, in the order ``_resolve_layout`` applies them:

* :func:`_reject_bare_deck_x_cards` (issue #3078): ``reference.deck`` names
  the deck but ``layout.deck`` is missing -- a request error, since the
  caller evidently has the deck and merely did not attach it to the layout.
* :func:`deck_missing_x_card_findings` (issue #9923): no deck anywhere --
  one ``severity: "warning"`` :data:`CATEGORY_DEVICE_DECK_MISSING` entry per
  netlist naming the cards, the classes, the curated decks that declare them
  and the missing ``layout.deck``. A warning, never an error: the compare
  itself runs exactly as before. An ``X`` card whose model the netlist (or
  its includes) defines as a subcircuit is a real instance, not a lost
  device, and is skipped.

Split out of ``lvs.py`` so the per-file size ratchet holds; ``lvs.py`` imports
this module at module level (nothing here imports ``lvs`` back).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._spice_text import fold_spice_continuations
from .decks import (
    InductorDevice,
    InvalidDeckOptionError,
    UnknownExtractionDeckError,
    get_extraction_deck,
    known_extraction_deck_names,
)
from .lvs_base import LvsError
from .lvs_mismatch import _mismatch
from .netlist_capacitor_recovery import (
    CustomCapacitor,
    custom_device_classes_for_deck,
    x_card_recovery_raises,
)
from .netlist_inductor_recovery import bare_inductor_x_cards, inductor_classes_for_deck
from .netlist_normalize_scan import iter_scoped_x_cards, recovery_subckt_names
from .netlist_reader_parameters import reader_parameter_error
from .netlist_resistor_recovery import resistor_classes_for_deck

CATEGORY_DEVICE_DECK_MISSING = "device.deck_missing"

#: One curated deck's three recovery tables, in the order the layout reader
#: consults them: drawn resistors (#1157), inductors (#6726 -- entries, which
#: carry each class's terminal count), custom devices (MoM capacitors, #1942).
_ClassTables = tuple[
    str, dict[str, str], dict[str, InductorDevice], dict[str, CustomCapacitor]
]


def _bare_resistor_x_card(
    tokens: list[str], classes: Mapping[str, str]
) -> tuple[str, str] | None:
    """``(card name, class)`` when ``tokens`` is a ``klt extract`` resistor
    ``X`` card (``X<name> <net> <net> <net> <model> r=...``) naming one of
    ``classes``; otherwise ``None``."""
    if not tokens or tokens[0][0] not in "xX":
        return None
    # The model is the last token before the first `k=v` parameter.
    first_param = next((i for i, tok in enumerate(tokens) if "=" in tok), len(tokens))
    if first_param != 5:
        return None
    model = tokens[first_param - 1].upper()
    if model not in classes:
        return None
    if not any(tok.lower().startswith("r=") for tok in tokens[first_param:]):
        return None
    return tokens[0], classes[model]


def _bare_resistor_x_card_name(
    tokens: list[str], classes: Mapping[str, str]
) -> str | None:
    """``"<name> (<class>)"`` for a resistor ``X`` card naming one of
    ``classes`` (see :func:`_bare_resistor_x_card`); otherwise ``None``."""
    hit = _bare_resistor_x_card(tokens, classes)
    return None if hit is None else f"{hit[0]} ({hit[1]})"


def _reject_bare_deck_x_cards(
    netlist_text: str,
    netlist_path: str,
    reference_deck_name: str | None,
    layout_deck_name: str | None,
) -> None:
    """Reject writer-shaped device calls that need the reference deck to recover.
    Leave an unresolvable reference deck to reference-side validation.
    """
    if layout_deck_name or not reference_deck_name:
        return
    try:
        deck = get_extraction_deck(reference_deck_name)
    except (UnknownExtractionDeckError, InvalidDeckOptionError):
        return
    cards = fold_spice_continuations(netlist_text.splitlines())
    resistors = resistor_classes_for_deck(deck)
    resistor_hits = [
        name
        for line in cards
        if (name := _bare_resistor_x_card_name(line.split(), resistors))
    ]
    inductor_hits = bare_inductor_x_cards(
        cards, netlist_text, netlist_path, inductor_classes_for_deck(deck)
    )
    offending = resistor_hits + inductor_hits
    if offending:
        kinds = " and ".join(
            k
            for k, hits in (("resistor", resistor_hits), ("inductor", inductor_hits))
            if hits
        )
        raise LvsError(
            f"layout netlist '{netlist_path}' contains {kinds} X card(s) "
            f"{', '.join(offending)} that need `layout.deck` to be read as "
            f"{kinds} devices; without it they are read as undefined "
            "subcircuits and the compare reports a spurious mismatch. Add "
            f'`layout.deck` (e.g. "deck": "{reference_deck_name}").'
        )


def _deck_recovered_card(
    net_count: int,
    model: str,
    has_resistance: bool,
    resistors: Mapping[str, str],
    inductors: Mapping[str, InductorDevice],
    custom: Mapping[str, CustomCapacitor],
) -> tuple[str, str, CustomCapacitor | InductorDevice] | None:
    """``(kind, class, lookup value)`` the deck would recover this card as --
    the readers' own shape rules: a resistor needs three nets and a declared
    ``r=`` (#1157), an inductor as many nets as its class has terminals and
    nothing else -- its parameters are ignored (#6726, #10071) -- a MoM
    capacitor two nets (#1942) -- or ``None`` when no table names the model
    or the shape does not fit. The lookup value is the table's own entry,
    what :func:`_deck_reader_rejects` hands the reader."""
    if model in resistors and net_count == 3 and has_resistance:
        return "resistor", resistors[model], resistors[model]
    if model in inductors and net_count == len(inductors[model].terminals):
        return "inductor", inductors[model].name, inductors[model]
    if model in custom and net_count == 2:
        cap = custom[model]
        return "capacitor", cap if isinstance(cap, str) else cap.name, cap
    return None


@dataclass
class _Card:
    name: str
    circuit: str | None
    kind: str
    class_name: str
    decks: list[str]
    #: The deck's reader raises on this card's parameter values (see
    #: :func:`_deck_reader_rejects`), so adding the deck alone does not help.
    rejected: bool = False


def _deck_reader_rejects(
    kind: str,
    lookup: CustomCapacitor | InductorDevice,
    model: str,
    net_count: int,
    params: dict[str, Any],
) -> bool:
    """Whether reading this card as a ``kind`` device of the class ``lookup``
    names -- the class name, or for an inductor the deck entry -- raises, so
    that adding the deck alone does not help (see
    :func:`~klayout_tools.netlist_capacitor_recovery.x_card_recovery_raises`).
    A card whose parameters are all numbers cannot."""
    if all(isinstance(value, (int, float)) for value in params.values()):
        return False
    if isinstance(lookup, InductorDevice):
        return x_card_recovery_raises(
            model, net_count, params, inductor_classes={model: lookup}
        )
    if kind == "resistor" and isinstance(lookup, str):
        return x_card_recovery_raises(
            model, net_count, params, resistor_classes={model: lookup}
        )
    return x_card_recovery_raises(
        model, net_count, params, custom_device_classes={model: lookup}
    )


def deck_missing_x_card_findings(
    netlist_text: str, netlist_path: str, layout_deck_name: str | None
) -> list[dict[str, Any]]:
    """One ``device.deck_missing`` warning for a pre-extracted layout
    netlist read without a deck whose ``X`` cards a curated deck would have
    recovered as devices (issue #9923).

    ``[]`` when ``layout_deck_name`` is given (the cards are recovered), when
    no ``X`` card names a curated deck's class in the writer's shape, or when
    every one that does names a subcircuit the netlist itself defines.
    ``details`` lists the offending ``cards`` as written, the ``classes``
    they name and the ``decks`` that declare them, each sorted.
    ``occurrences`` locates each card in its enclosing subcircuit.
    """
    if layout_deck_name:
        return []
    import klayout.db as kdb

    reader = kdb.NetlistSpiceReaderDelegate()
    tables = _curated_class_tables()
    hits: list[_Card] = []
    for circuit, name, fields in iter_scoped_x_cards(netlist_text, netlist_path):
        # This advisory parse precedes read_netlist. Leave invalid cards to
        # the full read, which reports the input side, source and line.
        if reader_parameter_error(fields):
            continue
        try:
            card = reader.parse_element(fields, "X")
        except RuntimeError:
            # The normal netlist read owns syntax errors and their source locations.
            continue
        net_count = len(card.net_names)
        model = card.model_name
        has_resistance = "R" in card.parameters
        matches: dict[tuple[str, str], list[str]] = {}
        probes: dict[tuple[str, str], CustomCapacitor | InductorDevice] = {}
        for deck_name, resistors, inductors, custom in tables:
            recovered = _deck_recovered_card(
                net_count, model, has_resistance, resistors, inductors, custom
            )
            if recovered is None:
                continue
            kind_name, class_name, value = recovered
            matches.setdefault((kind_name, class_name), []).append(deck_name)
            probes[(kind_name, class_name)] = value
        for (kind_name, class_name), decks in matches.items():
            rejected = _deck_reader_rejects(
                kind_name,
                probes[(kind_name, class_name)],
                model,
                net_count,
                card.parameters,
            )
            hits.append(_Card(name, circuit, kind_name, class_name, decks, rejected))
    defined = recovery_subckt_names(
        netlist_text, netlist_path, {card.class_name.upper() for card in hits}
    )
    hits = [card for card in hits if card.class_name.upper() not in defined]
    if not hits:
        return []
    return [_deck_missing_mismatch(hits)]


def _curated_class_tables() -> list[_ClassTables]:
    """``(deck name, {CLASS: class}, {CLASS: class}, {CLASS: class})`` per
    curated extraction deck, in registry order."""
    tables: list[_ClassTables] = []
    for deck_name in known_extraction_deck_names():
        deck = get_extraction_deck(deck_name)
        tables.append(
            (
                deck_name,
                resistor_classes_for_deck(deck),
                inductor_classes_for_deck(deck),
                custom_device_classes_for_deck(deck),
            )
        )
    return tables


def _deck_missing_mismatch(hits: list[_Card]) -> dict[str, Any]:
    hits = sorted(hits, key=lambda card: (_card_order(card.name), card.circuit or ""))
    kinds = sorted({card.kind for card in hits})
    classes = sorted({card.class_name for card in hits})
    decks = sorted({deck for card in hits for deck in card.decks})
    by_kind = ", ".join(
        f"{sum(card.kind == kind for card in hits)} {kind} X card(s) naming "
        + "/".join(sorted({card.class_name for card in hits if card.kind == kind}))
        for kind in kinds
    )
    common_decks = set(hits[0].decks).intersection(*(card.decks for card in hits[1:]))
    if common_decks:
        remedy = (
            f'Add `layout.deck` (e.g. "deck": "{min(common_decks)}") '
            "to recover them as devices."
        )
    else:
        remedy = (
            "No single curated deck recovers all of these cards. "
            f"The candidate decks ({', '.join(decks)}) recover different subsets."
        )
    if rejected := [card.name for card in hits if card.rejected]:
        remedy = (
            "The deck's reader cannot evaluate a parameter value (an expression "
            f"or `.param` reference) on {', '.join(rejected)}: with `layout.deck` "
            "it fails to read the netlist, so write a number for each first. "
        ) + remedy
    if "resistor" in kinds:
        remedy += (
            " For recovered resistor chains, set "
            "`options.apply_resistor_fixed_offset: false` to compare a "
            "default-extracted chain's written `r` values as they stand."
        )
    return _mismatch(
        CATEGORY_DEVICE_DECK_MISSING,
        "warning",
        f"The layout netlist contains {len(hits)} X card(s) matching "
        f"curated deck device classes -- {by_kind} -- but no "
        "`layout.deck` was given: they are read as undefined subcircuits "
        "(abstract circuits). Their device parameters are omitted from the "
        f"comparison. {remedy} See `device.deck_missing` in docs/cli/lvs.md.",
        "layout",
        details={
            "cards": [card.name for card in hits],
            "occurrences": [
                {"circuit": card.circuit, "card": card.name} for card in hits
            ],
            "classes": classes,
            "decks": decks,
        },
    )


def _card_order(name: str) -> tuple[int, int, str]:
    """Sort key putting ``X$2`` before ``X$12``: the writer's ``X$<n>``
    names sort numerically, anything else lexically after them. Only a
    decimal suffix ``int`` accepts counts (``X²`` is a digit but not one)."""
    suffix = name[1:].lstrip("$")
    return (0, int(suffix), "") if suffix.isdecimal() else (1, 0, name)
