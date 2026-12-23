"""Valueless foundry-style ``R`` cards (issue #4670): the model-name tables
the plain-card rewrite consults.

A card such as ``R_RCG NC GND_VCO GND_VCO ppolyf_u_3k W=1.0u L=5.6u`` carries
a model name and geometry but no value token, which ``NetlistSpiceReader``
rejects ("Can't find a value for a R, C or L device"). Under a reference
``form: "subckt-call"`` with a ``deck``, ``klt lvs`` rewrites it into the
value-bearing shape (:func:`~klayout_tools.netlist_normalize._convert_plain_r_card`),
:func:`deck_plain_resistor_classes` decides which model tokens that rewrite
accepts, and :func:`deck_two_terminal_resistor_classes` which of those
classes have no bulk terminal for a bare ``0`` to name (issue #9293). A model
the deck does not cover is left untouched; the parse error then names the
card the reader rejected (:mod:`~klayout_tools.lvs_reference_parse_hint`).
A *valued* card written under one of the primitive models ``klt extract
--pdk`` names (:func:`deck_resistor_model_classes`, issue #10380) is read
back under its deck class instead, whatever spelling the other side uses,
and its bare ``L=``/``W=`` as micrometres (:func:`bare_um_r_cards`, issue
#10429).

Split out of :mod:`~klayout_tools.netlist_normalize` (file-size ratchet, the
same discipline as :mod:`~klayout_tools.netlist_normalize_scan`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import _spice_number as spice_number
from ._spice_tokens import split_card_assignments, split_spice_tokens
from .pdk_models import ModelBindingError, build_device_binding_map
from .pdk_resistor_models import (
    bare_um_primitive_resistor_models,
    deck_primitive_resistor_models,
)


def is_spice_value_token(token: str) -> bool:
    """Whether ``token`` is a SPICE number or a ``{expr}``/``'expr'``
    expression -- the value slot of an ``R``/``C`` card."""
    return token[:1] in "{'" or spice_number.parse(token) is not None


def is_r_value_token(token: str) -> bool:
    """Whether ``token`` is an ``R`` card's value (a SPICE number or a
    ``{expr}``/``'expr'`` expression) rather than a third terminal. The bare
    ``0`` stays a node name here: it is ground, a plausible bulk terminal. A
    class with no bulk terminal (:func:`deck_two_terminal_resistor_classes`)
    reads it as the value instead."""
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


def deck_two_terminal_resistor_classes(deck: str | None) -> frozenset[str]:
    """Lower-cased names of ``deck``'s resistor classes a card cannot give a
    bulk terminal (issue #9293), so a bare ``0`` in the fourth slot of
    ``R<name> n1 n2 0 <model>`` is the explicit value zero and not a grounded
    bulk pin.

    A class has no bulk terminal when the deck does not extract it with one
    (``bulk_to_substrate`` unset) *and* it has no curated ``.subckt`` binding
    that could carry a bulk pin: sky130's drawn metal resistors
    ``res_generic_m1``..``m5`` and sg13g2's ``res_metal1``/``res_metal2``,
    which a netlist instantiates only as primitive two-terminal ``R`` cards.
    sky130's ``res_generic_po`` and every gf180mcu class are bound to a
    subcircuit, so for them ``0`` stays a possible bulk node. Empty without
    ``deck``, for an unresolvable deck, or one with no curated bindings --
    nothing is known to be two-terminal then.
    """
    if deck is None:
        return frozenset()
    from .decks import (
        InvalidDeckOptionError,
        UnknownExtractionDeckError,
        get_extraction_deck,
    )

    try:
        resolved = get_extraction_deck(deck)
        bindings = build_device_binding_map(deck)
    except (UnknownExtractionDeckError, InvalidDeckOptionError, ModelBindingError):
        return frozenset()
    bound = {
        lookup.device_class.lower()
        for lookup in bindings.values()
        if lookup.kind == "resistor" and lookup.device_class
    }
    return frozenset(
        name.lower()
        for resistor in resolved.resistors
        if not resistor.bulk_to_substrate
        for name in (resistor.name, *(flavour.name for flavour in resistor.flavours))
        if name.lower() not in bound
    )


def deck_resistor_model_classes(deck: str | None) -> dict[str, str]:
    """``{UPPER-CASED ``.model`` name -> UPPER-CASED deck class}`` for the
    ``R`` cards ``klt extract --pdk`` writes under a primitive model rather
    than the class name (issue #10380: sky130's ``sky130_fd_pr__res_generic_mN``
    for ``res_generic_mN``), so ``klt lvs`` reads one back as the class every
    other spelling of the device names -- the bare ``R1 a b res_generic_m1``
    card, and a ``subckt-call`` reference the plain-card rewrite already
    converted to it. Without this a ``--pdk`` layout netlist would compare
    as ``SKY130_FD_PR__RES_GENERIC_M1`` against its own schematic.

    Both sides are upper-cased because ``kdb.NetlistSpiceReader`` hands the
    delegate the model token already folded to upper case and then names the
    device class with the string it is given, so the value must be spelled
    the way that reader names the bare card (verified against the installed
    ``klayout.db``). Empty without ``deck`` or for a deck with no curated
    primitive model."""
    if deck is None:
        return {}
    return {
        model.upper(): device_class.upper()
        for device_class, model in deck_primitive_resistor_models(deck).items()
    }


def r_card_model(
    element_type: str, model: str, resistor_model_classes: Mapping[str, str] | None
) -> str:
    """The model token the recovery reader reads an ``R`` card under (issue
    #10380): the deck class :func:`deck_resistor_model_classes` names for the
    ``.model`` it was written with, else ``model`` as written. Any other
    element type passes through unchanged."""
    if element_type == "R" and resistor_model_classes:
        return resistor_model_classes.get(model.upper(), model)
    return model


def _is_bare_literal(raw: str) -> bool:
    """Whether ``raw`` is a plain number with neither a unit suffix nor an
    exponent -- the one spelling whose unit the card's own library decides
    (:func:`~klayout_tools.netlist_normalize._parse_um`'s rule, issue #1492).
    An expression is never one."""
    match = spice_number.NUMBER_RE.match(raw)
    return (
        match is not None and not match.group(2) and "e" not in match.group(1).lower()
    )


def _scale_bare_geometry(card: Any, spec: str) -> None:
    """Rescale ``card``'s ``L``/``W`` from the SI metres the reader parsed to
    the micrometres a bare literal in ``spec`` (the card's text after its
    name) states. The last assignment of a name decides, as it does for the
    reader: the ``l={l*1e-06}`` a consumed ``.option scale`` appends
    (:func:`~klayout_tools._option_scale.plain_card`) is an expression and
    already absolute, so the bare literal in front of it is left alone.

    The factor is the multiplication the reader itself applies for a ``U``
    suffix, so ``L=6`` and ``L=6U`` arrive as one and the same float."""
    tokens = split_spice_tokens(spec, semicolon_comments=True)
    assignments, _model = split_card_assignments(tokens, unbraced_expressions=True)
    written = {name.upper(): raw for name, raw in assignments}
    parameters = card.parameters
    for name in ("L", "W"):
        if name not in parameters:
            continue
        if parameters[name] is None:
            raise ValueError(
                f"could not evaluate {name} on {card.model_name} resistor. "
                "Use ';' for an inline comment."
            )
        if _is_bare_literal(written.get(name, "")):
            parameters[name] *= 1e-6
    card.parameters = parameters


def bare_um_r_cards(
    delegate_class: type, resistor_model_classes: Mapping[str, str] | None
) -> type:
    """``delegate_class`` (a ``kdb.NetlistSpiceReaderDelegate`` subclass),
    extended to read a bare ``L=``/``W=`` on a primitive-model ``R`` card as
    micrometres (issue #10429).

    ``klt extract --pdk`` writes sky130's drawn metal resistors as ``R$1 a b
    0.72 sky130_fd_pr__res_generic_m1 L=6 W=1``: bare micrometres, the unit
    that model's own library gives a card through its ``.option scale=1.0u``.
    The extracted deck does not repeat the directive, so a plain SPICE read
    takes ``L=6`` for six metres and an ``R,L,W`` compare against a
    unit-suffixed card of the same bar fails. Only a genuinely bare literal
    is micrometres (:func:`_is_bare_literal`); a suffix or an exponent stays
    absolute SI, so ``L=6U`` and ``L=6e-6`` name the same bar as ``L=6``.

    Applies to the models of ``resistor_model_classes`` whose family writes
    bare micrometres (:func:`~klayout_tools.pdk_resistor_models
    .bare_um_primitive_resistor_models`), never to the bare class token --
    that is the unbound card's, which no library scales -- and not in a
    netlist with a non-unit scale, which the reader applies itself.
    KLayout reports 1.0 both for an omitted scale and an explicit scale of 1.
    Without such a model ``delegate_class`` is returned as it is, so
    every other deck's read is untouched."""
    bare_um = bare_um_primitive_resistor_models() & set(resistor_model_classes or ())
    if not bare_um:
        return delegate_class

    class _BareUmRCardDelegate(delegate_class):
        def parse_element(self, s: str, element: str) -> Any:
            card = super().parse_element(s, element)
            if (
                element == "R"
                and card.model_name.upper() in bare_um
                and self.get_scale() == 1.0
            ):
                _scale_bare_geometry(card, s)
            return card

    return _BareUmRCardDelegate
