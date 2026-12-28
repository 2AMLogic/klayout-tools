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
(:func:`sg13g2_card_fields`, :func:`restore_resistor_card`), as the readers here
already read it. A metal resistor (``res_metal*``, ``res_topmetal*``) is
two-terminal in every spelling the PDK's own ``res_devices`` controls use:

.. code-block:: spice

   Rm1 net1 net2 $[res_metal1] 22m l=1u w=5u
   Rm2 net3 net4 res_metal1 \\ l=1.5u w=5u
   Rm3 net5 net6 res_metal1 / length=1u width=6u

The runset finds the model by name, takes the value from beside it and keeps
every other field, the nets among them
(``rewrite_res_from_model_position``). :func:`metal_resistor_card` uses the
runset's explicit ``MODEL=`` field to carry the model through KLayout's stock
grammar, including when a trailing expression is parsed as a model token.
Without it, the source census read the first card as a three-terminal
``RES3`` -- the wrapped model as a third net -- and the second as a class
named ``\\``, so ``klt signoff`` refused the matching report as
``runset_unrecognised_device`` (issue #11513).
"""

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


def restore_resistor_card(
    reader: kdb.NetlistSpiceReaderDelegate, s: str, card: kdb.ParseElementData
) -> None:
    """Recover the explicit metal model or the poly model and substrate."""
    params = card.parameters
    explicit_model = sg13g2_model_name(params.get("MODEL"), "R")
    if is_metal_resistor_model(explicit_model.lower()):
        card.model_name = explicit_model
        del params["MODEL"]
        card.parameters = params
        return

    model = sg13g2_model_name(card.model_name, "R")
    if PASSIVE_CARD_SHAPES.get(model) != ("R", 3):
        return
    card.model_name = model
    if (
        len(card.net_names) == 2
        and {"$SUB", "SUB"}.intersection(params)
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
    """Rewrite a metal ``R`` card body using the runset's explicit model field.

    The first field naming a resistor model decides
    (``resistor_model_field?``): a poly model leaves the card to the poly
    readers. For a metal model the value is the numeric field before it if
    there is one, else the first field after it when numeric, else ``0``, and
    every other field -- all of those before the model included, the nets
    among them wherever parameters stand -- is carried on in order
    (``rewrite_res_from_model_position``). ``MODEL=`` captures the actual
    model when the stock parser consumes a trailing token such as ``{rv}``
    as its optional positional model. An explicit ``R=`` supplies the value
    by itself, since KLayout would read a second value as a third net. Cards
    with fewer than two fields before the model are left alone."""
    fields = _SPACED_EQUALS.sub("=", _CDL_SEPARATOR.sub(" ", s)).split()
    for index, field in enumerate(fields):
        if PASSIVE_CARD_SHAPES.get(sg13g2_model_name(field, "R")) == ("R", 3):
            return s
        model = canonical_res_model(field)
        if not is_metal_resistor_model(model):
            continue
        if index < 2:
            return s
        prefix, rest = fields[:index], fields[index + 1 :]
        value = rest.pop(0) if rest and _VALUE_FIELD.fullmatch(rest[0]) else "0"
        if index >= 3 and _VALUE_FIELD.fullmatch(prefix[-1]):
            value = prefix.pop()
        if not any(f.upper().startswith("R=") for f in (*prefix, *rest)):
            prefix.append(value)
        return " ".join([*prefix, f"MODEL={model}", *rest])
    return s
