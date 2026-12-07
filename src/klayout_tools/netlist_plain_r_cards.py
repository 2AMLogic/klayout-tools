"""Valueless foundry-style ``R`` cards (issue #4670): the model-name table
the plain-card rewrite consults, and the scan naming the cards it left alone.

A card such as ``R_RCG NC GND_VCO GND_VCO ppolyf_u_3k W=1.0u L=5.6u`` carries
a model name and geometry but no value token, which ``NetlistSpiceReader``
rejects ("Can't find a value for a R, C or L device"). Under a reference
``form: "subckt-call"`` with a ``deck``, ``klt lvs`` rewrites it into the
value-bearing shape (:func:`~klayout_tools.netlist_normalize._convert_plain_r_card`),
and :func:`deck_plain_resistor_classes` decides which model tokens that
rewrite accepts. A model the deck does not cover is left untouched, and
:func:`unvalued_card_models` finds those cards again so the parse error can
name them (issue #9293) instead of recommending settings the request already
carries.

Split out of :mod:`~klayout_tools.netlist_normalize` (file-size ratchet, the
same discipline as :mod:`~klayout_tools.netlist_normalize_scan`).
"""

from __future__ import annotations

from . import _spice_number as spice_number
from ._spice_text import fold_spice_continuations
from .pdk_models import ModelBindingError, build_device_binding_map


def is_spice_value_token(token: str) -> bool:
    """Whether ``token`` is a SPICE number or a ``{expr}``/``'expr'``
    expression -- the value slot of an ``R``/``C`` card."""
    return token[:1] in "{'" or spice_number.parse(token) is not None


def is_r_value_token(token: str) -> bool:
    """Whether ``token`` is an ``R`` card's value (a SPICE number or a
    ``{expr}``/``'expr'`` expression) rather than a third terminal. The bare
    ``0`` stays a node name: it is ground, a plausible bulk terminal."""
    return token != "0" and is_spice_value_token(token)


def deck_plain_resistor_classes(deck: str | None) -> dict[str, str]:
    """``deck``'s lower-cased resistor model name -> canonical device class,
    used to give a valueless foundry-style ``R`` card its value token (issue
    #4670). Empty without ``deck`` or for an unresolvable deck.

    A class answers to its own name *and* to its foundry model name
    ``<prefix><class>`` (issue #9293). A class with no ``.subckt`` to bind
    -- sky130's drawn metal resistors ``res_generic_m1``..``m5`` -- is
    instantiated as a primitive ``R`` card carrying the ``.model`` name
    instead (``R1 a b sky130_fd_pr__res_generic_m1 W=0.14 L=1000``), so the
    bare class name never appears on the card and the rewrite would miss it.
    The prefix is not configured: it is read off the deck's own curated
    resistor bindings (:func:`build_device_binding_map`) as the part a bound
    subcircuit name has in front of its class name -- sky130's
    ``res_generic_po -> sky130_fd_pr__res_generic_po`` yields
    ``sky130_fd_pr__``. A deck whose bindings are identity names (gf180mcu,
    sg13g2) yields no alias, so its table is unchanged. A class's own name
    always wins over an alias that happens to spell another class.
    """
    if deck is None:
        return {}
    from .decks import (
        InvalidDeckOptionError,
        UnknownExtractionDeckError,
        get_extraction_deck,
    )
    from .netlist_capacitor_recovery import resistor_classes_for_deck

    try:
        resolved = get_extraction_deck(deck)
    except (UnknownExtractionDeckError, InvalidDeckOptionError):
        return {}
    classes = {
        name.lower(): canonical
        for name, canonical in resistor_classes_for_deck(resolved).items()
    }
    try:
        bindings = build_device_binding_map(deck)
    except ModelBindingError:
        bindings = {}
    prefixes = {
        subckt[: -len(lookup.device_class)].lower()
        for subckt, lookup in bindings.items()
        if lookup.kind == "resistor"
        and lookup.device_class
        and subckt != lookup.device_class
        and subckt.endswith(lookup.device_class)
    }
    aliases = {
        prefix + name: canonical
        for prefix in prefixes
        for name, canonical in classes.items()
    }
    aliases.update(classes)
    return aliases


#: (element letter, positional-token count) -> (value index, "is a value"
#: test) for the valueless-card shapes :func:`unvalued_card_models` scans:
#: name + 2 terminals + model, and the 3-terminal ``R`` variant. That
#: variant alone treats the bare ``0`` as ground rather than a value, exactly
#: as the plain-``R`` rewrite does.
_UNVALUED_CARD_SHAPES = {
    ("R", 4): (3, is_spice_value_token),
    ("R", 5): (3, is_r_value_token),
    ("C", 4): (3, is_spice_value_token),
}


def unvalued_card_models(text: str) -> dict[str, list[str]]:
    """``{element letter: [model, ...]}`` for each valueless foundry-style
    ``R``/``C`` card in a *converted* reference ``text``: the cards whose
    model named no class the deck covered, so the #4670/#4729 rewrite left
    them alone and ``NetlistSpiceReader`` then rejected them for their
    missing value. ``klt lvs`` names them in that error (issue #9293), whose
    own text otherwise points only at a line of a deleted temporary file.

    Mirrors the reader's shape rules (:data:`_UNVALUED_CARD_SHAPES`): a
    four-token ``R`` or ``C`` card (``<name> n1 n2 <model>``) is valueless
    when its fourth token is not a value; a five-token ``R`` card when its
    fourth is neither a value nor the bare ground node ``0`` (a third
    terminal, leaving the fifth as the model). Models are listed in
    first-seen order, once each.
    """
    # Lazy: netlist_normalize imports this module, for the two tables above.
    from .netlist_normalize import split_params, tokenize

    found: dict[str, list[str]] = {}
    for line in fold_spice_continuations(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith(("*", ".")):
            continue
        positional, _ = split_params(tokenize(stripped))
        shape = _UNVALUED_CARD_SHAPES.get((stripped[0].upper(), len(positional)))
        if shape is None:
            continue
        value_index, is_value = shape
        if is_value(positional[value_index]):
            continue
        models = found.setdefault(stripped[0].upper(), [])
        if positional[-1] not in models:
            models.append(positional[-1])
    return found
