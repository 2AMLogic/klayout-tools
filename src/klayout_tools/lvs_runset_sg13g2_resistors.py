"""The IHP runsets' ``R`` cards for the reference readers (issues #7855,
#9437, #11513).

Both pinned runsets (``sg13g2.lvs``, ``sg13cmos5l.lvs``) read a reference
through ``CustomReader`` (``rule_decks/custom_reader.lvs``), which rewrites
an ``R`` card before KLayout's own grammar sees it (``parse_element``,
``clean_res_line``): the CDL pin/model slash and the ``$[model]`` wrapper
come off, a standalone backslash before the parameters is a separator and
not a field, and the model is found by name. A poly resistor (``RES_DEV``:
``rsil``, ``rppd``, ``rhigh``) is then a three-terminal device whose
substrate is the node before the model or the ``$SUB=`` parameter
(:func:`sg13g2_card_fields`, :func:`restore_poly_card`), as the readers here
already read it. A metal resistor (``res_metal*``, ``res_topmetal*``) is
two-terminal in every spelling the PDK's own ``res_devices`` controls use:

.. code-block:: spice

   Rm1 net1 net2 $[res_metal1] 22m l=1u w=5u
   Rm2 net3 net4 res_metal1 \\ l=1.5u w=5u
   Rm3 net5 net6 res_metal1 / length=1u width=6u

The runset takes the first two fields as the nets and the rest as model,
value and parameters (``rewrite_res_from_model_position``).
:func:`metal_resistor_card` writes that form for KLayout's stock grammar.
Without it, the source census read the first card as a three-terminal
``RES3`` -- the wrapped model as a third net -- and the second as a class
named ``\\``, so ``klt signoff`` refused the matching report as
``runset_unrecognised_device`` (issue #11513).

The poly helpers moved verbatim out of
:mod:`klayout_tools.lvs_runset_reference` (file-size ratchet)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .lvs_runset_sg13g2_cards import PASSIVE_CARD_SHAPES, sg13g2_model_name

if TYPE_CHECKING:
    import klayout.db as kdb

_CDL_SUBSTRATE = re.compile(r"(?<!\S)\$?SUB\s*=\s*", re.IGNORECASE)

#: ``CustomReader#split_res_fields``: a standalone slash or backslash is a
#: separator, and spacing around ``=`` is not significant.
_CDL_SEPARATOR = re.compile(r"\s+[\\/]\s+")
_SPACED_EQUALS = re.compile(r"\s*=\s*")

#: ``CustomReader#resistor_value_field?``: a number with an optional SPICE
#: scale suffix (``22m``, ``3.1583k``, ``0.5e-6``).
_VALUE_FIELD = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[a-zA-Z]*")

#: ``CustomReader#metal_res_model?``: the two-terminal metal resistor model
#: families, on the canonical name.
_METAL_RESISTOR_PREFIXES = ("res_metal", "res_topmetal")


def sg13g2_card_fields(
    reader: kdb.NetlistSpiceReaderDelegate, s: str, element: str
) -> tuple[str, kdb.ParseElementComponentsData]:
    """Apply IHP's resistor card normalization to ``s``: the two-terminal
    metal resistor form, then the poly field separator after identifying a
    poly model."""
    if element == "R":
        s = metal_resistor_card(s)
    parts = reader.parse_element_components(s, reader.variables())
    if element == "R" and "\\" in parts.strings:
        model = sg13g2_model_name(parts.strings[-1], element)
        if PASSIVE_CARD_SHAPES.get(model) == ("R", 3):
            s = re.sub(r"\s+\\\s+", " ", s)
            parts = reader.parse_element_components(s, reader.variables())
    return s, parts


def restore_poly_card(
    reader: kdb.NetlistSpiceReaderDelegate, s: str, card: kdb.ParseElementData
) -> None:
    """Keep KLayout's parsed resistance and recover the IHP model and substrate."""
    model = sg13g2_model_name(card.model_name, "R")
    if PASSIVE_CARD_SHAPES.get(model) != ("R", 3):
        return
    card.model_name = model
    if (
        len(card.net_names) == 2
        and {"$SUB", "SUB"}.intersection(card.parameters)
        and (substrate := _CDL_SUBSTRATE.search(s))
    ):
        # Read the RHS as a net token so e.g. 007 keeps its spelling.
        tail = reader.parse_element_components(s[substrate.end() :], reader.variables())
        card.net_names = [*card.net_names, tail.strings[0]]


def canonical_res_model(field: str) -> str:
    """``CustomReader#canonical_res_model_name``: ``field`` without a ``$``
    prefix or ``[...]`` wrapper, lower-cased."""
    model = field.strip().removeprefix("$")
    wrapped = re.fullmatch(r"\[(.+)\]", model)
    return (wrapped.group(1) if wrapped else model).lower()


def is_metal_resistor_model(model: str) -> bool:
    """Whether the canonical ``model`` (:func:`canonical_res_model`) is one
    of the two-terminal metal resistor families (``metal_res_model?``)."""
    return model.startswith(_METAL_RESISTOR_PREFIXES)


def metal_resistor_card(s: str) -> str:
    """``s`` -- an ``R`` card's text after its element name -- rewritten into
    the two-terminal model-last form KLayout's stock grammar reads as one
    resistor of the metal model, ``n1 n2 <value> <model> <params>``; ``s``
    itself when the card names no metal resistor model.

    The first field naming a resistor model decides
    (``resistor_model_field?``): a poly model leaves the card to the poly
    readers. For a metal model the nets are the two fields before it, and the
    value the numeric field before it if there is one, else the first field
    after it when numeric, else ``0``; every other field is carried on as a
    parameter (``rewrite_res_from_model_position``). A card with fewer than
    two fields before the model is left alone: the runset reads the
    element's own name as a net there, which is not a device to count."""
    fields = _SPACED_EQUALS.sub("=", _CDL_SEPARATOR.sub(" ", s)).split()
    for index, field in enumerate(fields):
        if PASSIVE_CARD_SHAPES.get(sg13g2_model_name(field, "R")) == ("R", 3):
            return s
        model = canonical_res_model(field)
        if not is_metal_resistor_model(model):
            continue
        rest = fields[index + 1 :]
        value = "0"
        if rest and _VALUE_FIELD.fullmatch(rest[0]):
            value = rest.pop(0)
        if index >= 3 and _VALUE_FIELD.fullmatch(fields[index - 1]):
            value = fields[index - 1]
            nets = fields[index - 3 : index - 1]
        elif index >= 2:
            nets = fields[index - 2 : index]
        else:
            return s
        return " ".join([*nets, value, model, *rest])
    return s
