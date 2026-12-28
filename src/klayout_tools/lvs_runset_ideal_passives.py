"""Preflight value-only passive cards before the IHP runsets' model-keyed
SPICE reader.

``sg13g2.lvs`` and ``sg13cmos5l.lvs`` read through one delegate whose
device-class cache is keyed on the model name alone, so a model-less card
of a second element type lands in the first card's class (issues #9749,
#9779). Every such card is settled before the launch by
``reference.ideal_passives``: a *binding* rewrites it as a native device --
an ``R`` or ``C`` with ``w``/``l`` (plus, issue #11559, the drawn ``m`` and,
for a ``C``, its ``top`` plate node), an ``L`` as ``inductor``/``inductor3``
with ``w``/``s``/``d``/``nr_r`` (issue #11087) -- and a *drop* removes a card
that has no layout counterpart (:mod:`klayout_tools.lvs_runset_dropped_cards`
joins its two nets in its own circuit and discloses the removal).

An inductor binding is offered only where the runset extracts the model:
the deck and its ``# %include`` closure are read for the extraction, since
the inductors sit in an include of their own that a variant may leave out.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from ._jsonnum import is_int
from ._spice_number import NUMBER_RE, parse
from ._spice_text import strip_spice_inline_comment
from ._spice_tokens import split_spice_tokens
from .lvs_base import LvsError
from .lvs_runset_dropped_cards import (
    PendingDrop,
    apply_drops,
    drop_treatment,
    is_drop,
)
from .lvs_runset_sg13g2_cards import (
    PASSIVE_CARD_SHAPES,
    inductor_card,
    passive_card,
)
from .lvs_source_cards import scoped_element_cards
from .netlist_normalize import split_params

_UNBOUND = object()
_NATIVE_INPUTS = {
    "R": "use rppd, rhigh or rsil with w, l and an explicit substrate node",
    "C": "use cap_cmim with w and l",
    "L": "bind it to inductor (w, s, d, nr_r and a substrate node), or to "
    "inductor3 (plus a tap node), or supply native geometry and three "
    "terminals for inductor (including substrate), or four for inductor3 "
    "(including tap and substrate)",
}


class IdealPassives(NamedTuple):
    """A settled reference: the ``text`` the runset reads (the caller's own
    object when nothing was bound or dropped) and one
    ``reference.ideal_passive_dropped`` warning per dropped card, in file
    order."""

    text: str
    dropped: list[dict[str, Any]]


def _bindings(value: Any) -> dict[tuple[str, str], Any]:
    if not isinstance(value, dict) or not value:
        raise LvsError(
            "reference.ideal_passives must map circuit names to instance bindings"
        )
    result = {}
    for circuit, entries in value.items():
        if not circuit or not isinstance(entries, dict) or not entries:
            raise LvsError(
                f"reference.ideal_passives[{circuit!r}] must map instances to bindings"
            )
        for instance, binding in entries.items():
            key = (circuit.upper(), instance.upper())
            if key in result:
                raise LvsError(
                    f"duplicate ideal_passives binding for {circuit}.{instance}"
                )
            result[key] = binding
    return result


_OPERATORS = "*/+%^-"
# KLayout reads the numeric prefix of scalars such as 4K7. Preflight only
# identifies the value; binding geometry still requires a complete NUMBER_RE.
_NUMBER_START = re.compile(r"[+-]?(?:\d|\.\d)")
_CDL_MODEL_NAME = re.compile(r"\$?[A-Za-z_][\w.$:-]*")


def _is_value(token: str) -> bool:
    """Tell a value or arithmetic expression from a model name, quoted or not.

    ``*``, ``/``, ``+``, ``%`` and ``^`` never occur in a model name. A hyphen
    does (``res-hi``), so it marks an expression only when it leads the token
    or sits next to a numeric literal (``1k-2``, ``2-rval``).
    """
    if len(token) > 1 and token[0] in "'\"" and token[-1] == token[0]:
        token = token[1:-1].strip()
    return (
        (token.startswith("{") and token.endswith("}"))
        or (token.startswith("(") and token.endswith(")"))
        or any(char in token for char in "*/+%^")
        or token[:1] == "-"
        or any(_NUMBER_START.match(part) for part in token.split("-"))
    )


def _has_cdl_model(positional: list[str]) -> bool:
    """Distinguish a pins/model separator from division in a two-node value."""
    if "/" not in positional[2:-1]:
        return False
    slash = positional.index("/", 2)
    token = positional[slash + 1]
    # No left operand after the two pins, or an explicitly marked CDL model.
    if slash == 2 or (token.startswith("$[") and token.endswith("]")):
        return True
    # The deck removes the separator before reading a bare model and optional
    # value. A numeric divisor or a longer arithmetic expression stays ideal.
    tail = positional[slash + 2 :]
    if tail and tail[-1] in ("/", "\\"):
        tail.pop()  # CDL field separator before the named parameters
    return (
        _CDL_MODEL_NAME.fullmatch(token.strip("'\"")) is not None
        and not any(field in _OPERATORS for field in positional[2:slash])
        and (not tail or (len(tail) == 1 and _is_value(tail[0])))
    )


def _value_only(positional: list[str], params: dict[str, str], element: str) -> bool:
    """Distinguish a value or expression from a model, including CDL's MODEL=."""
    if "model" in params or "$model" in params:
        return False
    if len(positional) == 2:
        return element.lower() in params
    if len(positional) < 3 or not _is_value(positional[2]):
        return False
    if _has_cdl_model(positional):
        return False
    # An operator continues the value in cards like ``R1 a b 1k / 2``. A model
    # can directly follow a numeric substrate as in ``R1 a b 0 rppd``.
    tail = positional[3:]
    return not tail or tail[0][0] in _OPERATORS or positional[2][-1] in _OPERATORS


#: Geometry that must be positive: the R/C ``w``/``l`` and, for an inductor,
#: the winding width, spacing, diameter and turn count.
_POSITIVE = frozenset({"w", "l", "s", "d", "nr_r"})


def _geometry(binding: dict, key: str) -> str:
    literal = binding.get(key, "")
    value = (
        parse(literal)
        if isinstance(literal, str) and NUMBER_RE.fullmatch(literal)
        else None
    )
    if value is None or not math.isfinite(value) or value < 0:
        raise LvsError(f"{key} must be a nonnegative SPICE numeric string")
    if key in _POSITIVE and value == 0:
        raise LvsError(f"{key} must be positive")
    return literal


def _node(binding: dict, key: str) -> str:
    """The explicit node a binding names for ``key``: a resistor or inductor's
    ``substrate``, or an ``inductor3``'s ``tap``."""
    node = binding.get(key)
    if (
        not isinstance(node, str)
        or not re.fullmatch(r"""[^\s;='"{}()]+""", node)
        or node in ("$", "/", "\\")
    ):
        raise LvsError(f"{key} must name one explicit {key} node")
    return node


#: A positive decimal integer, capturing the digits after the optional plus
#: and leading zeroes (ASCII only: ``\d`` would also take Unicode digits).
_POSITIVE_INTEGER = re.compile(r"\+?0*([1-9][0-9]*)")


def _multiplicity(value: Any) -> str:
    """The drawn ``m`` a binding states (issue #11559): a positive integer,
    as a JSON number or a decimal string, for a card that stands for N
    parallel PDK units. A string is normalized as text: ``int`` raises a bare
    ``ValueError`` past its digit limit, leading zeroes included."""
    if is_int(value) and value > 0:
        return str(value)
    if isinstance(value, str) and (match := _POSITIVE_INTEGER.fullmatch(value)):
        return match[1]
    raise LvsError("m must be a positive integer")


def _top_plate_first(nodes: list[str], top: Any) -> None:
    """Reorder a capacitor's two ``nodes`` so ``top``, the node the layout
    draws as the top plate (``mim_top``), is written first (issue #11559):
    the runset's MIM terminals do not swap. A card already in drawn order
    is left as is."""
    if not isinstance(top, str) or top not in nodes:
        raise LvsError(f"top must name one of the card's two nodes: {' '.join(nodes)}")
    nodes.sort(key=lambda node: node != top)


def _mapped_card(
    instance: str,
    nodes: list[str],
    params: dict[str, str],
    binding: Any,
    device_map: dict,
    extracted: frozenset[str],
) -> str | None:
    element = instance[0].upper()
    if not isinstance(binding, dict):
        raise LvsError(f"expected a binding object: {_NATIVE_INPUTS[element]}")
    model = binding.get("model")
    if not isinstance(model, str):
        raise LvsError(f"missing native PDK model: {_NATIVE_INPUTS[element]}")
    if element == "L":
        return _inductor_card(instance, nodes, params, binding, device_map, extracted)
    native_params = {key: _geometry(binding, key) for key in ("w", "l")}
    allowed = {"model", "w", "l", "m"}
    if element == "R":
        allowed.update(("substrate", "b", "ps"))
        nodes.append(_node(binding, "substrate"))
        native_params.update(
            {key: _geometry(binding, key) for key in ("b", "ps") if key in binding}
        )
    elif "top" in binding:
        allowed.add("top")
        _top_plate_first(nodes, binding["top"])
    if "m" in binding:
        native_params["m"] = _multiplicity(binding["m"])
    else:
        native_params["m"] = params.get("m", "1")
    card = passive_card(instance, nodes, model, native_params)
    if card is None:
        raise LvsError(f"incompatible PDK model {model!r}: {_NATIVE_INPUTS[element]}")
    extra = (binding.keys() - allowed) | (params.keys() - {"m", element.lower()})
    if extra:
        raise LvsError(
            "unsupported binding or source parameters: " + ", ".join(sorted(extra))
        )
    if model in device_map:
        raise LvsError(
            f"native model {model!r} also has a reference.device_map override"
        )
    return card


def _inductor_card(
    instance: str,
    nodes: list[str],
    params: dict[str, str],
    binding: dict,
    device_map: dict,
    extracted: frozenset[str],
) -> str | None:
    """The native ``inductor``/``inductor3`` card for an ideal ``L``: the
    card's two nodes, the binding's ``tap`` for ``inductor3`` (between them,
    as the symbol numbers its pins) and its ``substrate``."""
    model = binding["model"]
    shape = PASSIVE_CARD_SHAPES.get(model.upper())
    if shape is None or shape[0] != "L":
        raise LvsError(f"incompatible PDK model {model!r}: {_NATIVE_INPUTS['L']}")
    if model.lower() not in extracted:
        raise LvsError(
            f"the runset does not extract {model!r}: no extract_devices call in "
            "the deck or its include closure names the model, so a bound card "
            "would have nothing to compare against"
        )
    terminals = [*nodes, _node(binding, "substrate")]
    allowed = {"model", "substrate", "w", "s", "d", "nr_r"}
    if shape[1] == 4:
        terminals.insert(1, _node(binding, "tap"))
        allowed.add("tap")
    native = {key: _geometry(binding, key) for key in ("w", "s", "d", "nr_r")}
    native["m"] = params.get("m", "1")
    extra = (binding.keys() - allowed) | (params.keys() - {"m", "l"})
    if extra:
        raise LvsError(
            "unsupported binding or source parameters: " + ", ".join(sorted(extra))
        )
    if model in device_map:
        raise LvsError(
            f"native model {model!r} also has a reference.device_map override"
        )
    return inductor_card(instance, terminals, model, native)


def _bind_card(
    instance: str,
    fields: list[str],
    binding: Any,
    device_map: dict,
    extracted: frozenset[str],
) -> str | None:
    element = instance[0].upper()
    positional, params = split_params(fields)
    if not _value_only(positional, params, element):
        if binding is not _UNBOUND:
            raise LvsError("binding requires a two-node value-only card")
        return None
    if binding is _UNBOUND:
        raise LvsError(f"missing PDK model; {_NATIVE_INPUTS[element]}")
    return _mapped_card(
        instance, positional[:2], params, binding, device_map, extracted
    )


def _dropped_card(instance: str, fields: list[str], binding: dict) -> str:
    """The treatment a drop entry names for the value-only card it drops; a
    modeled card stays refused, so a drop cannot hide a device."""
    element = instance[0].upper()
    positional, params = split_params(fields)
    if not _value_only(positional, params, element):
        raise LvsError("binding requires a two-node value-only card")
    return drop_treatment(binding)


def _scan_lines(lines: list[str]) -> list[str]:
    """Remove comments per physical line and skip unselected .lib sections."""
    active = []
    in_section = False
    for raw in lines:
        line = strip_spice_inline_comment(raw)
        head = line.lstrip().split(None, 1)
        keyword = head[0].lower() if head else ""
        if keyword == ".lib" and len(split_spice_tokens(line)) == 2:
            in_section = True
        elif keyword == ".endl":
            in_section = False
        active.append("" if in_section else line)
    return active


def _passive_cards(scanned: list[str]) -> Iterator[tuple[int, int, str | None, str]]:
    """``(start, end, scope, card)`` of each ``R``/``C``/``L`` card of a
    reference whose comment-stripped, ``.lib``-blanked lines are ``scanned``,
    in file order and as the file spells them."""
    for start, end, scope, card in scoped_element_cards(scanned):
        if card[0].upper() in _NATIVE_INPUTS:
            yield start, end, scope, card


#: A device class the deck's own extraction registers:
#: ``extract_devices(<Extractor>.new('<model>', ...`` -- the form both pinned
#: IHP runsets extract ``inductor`` and ``inductor3`` in.
_EXTRACTED_MODEL = re.compile(
    r"""extract_devices\s*\(\s*\w+\.new\s*\(\s*['"]([\w.-]+)['"]"""
)


def _extracted_models(deck_file: str) -> frozenset[str]:
    """Lower-cased device models the runset's deck extracts, read from the deck
    and its ``# %include`` closure; empty when none is found or readable."""
    from .lvs_runset_label_layers import deck_sources

    return frozenset(
        model.lower()
        for source in deck_sources(deck_file)
        for model in _EXTRACTED_MODEL.findall(source)
    )


def bind_ideal_passives(
    text: str, request: dict, path: str, deck_file: str
) -> IdealPassives:
    """Validate all ideal cards against the original scopes and physical lines,
    bind or drop the ones ``reference.ideal_passives`` names, and disclose each
    drop. ``request`` is the ``klt lvs`` request: its reference spec holds the
    entries, and its two top selectors decide whether top handling will promote
    the xschem wrapper, whose ports a top-level drop must then keep."""
    from .lvs_runset_reference import is_sg13g2_runset

    ref_spec = request["reference"]
    layout_top = request["layout"].get("top")
    configured = "ideal_passives" in ref_spec
    if not is_sg13g2_runset(deck_file):
        if configured:
            raise LvsError(
                "reference.ideal_passives requires the sg13g2.lvs or "
                "sg13cmos5l.lvs runset"
            )
        return IdealPassives(text, [])
    bindings = _bindings(ref_spec["ideal_passives"]) if configured else {}
    extracted = _extracted_models(deck_file) if configured else frozenset()
    lines = text.split("\n")
    drops: list[PendingDrop] = []
    errors = []
    for start, end, scope, card in _passive_cards(_scan_lines(lines)):
        element = card[0].upper()
        instance, *fields = split_spice_tokens(card)
        circuit = scope or ".TOP"
        binding = bindings.pop((circuit.upper(), instance.upper()), _UNBOUND)
        try:
            if is_drop(binding):
                treatment = _dropped_card(instance, fields, binding)
                drops.append(PendingDrop(start, end, scope, card, treatment))
            else:
                native = _bind_card(
                    instance,
                    fields,
                    binding,
                    ref_spec.get("device_map") or {},
                    extracted,
                )
                if native is not None:
                    lines[start] = native
                    lines[start + 1 : end] = [""] * (end - start - 1)
        except LvsError as exc:
            errors.append(
                f"line {start + 1}, circuit {circuit}, {instance} ({element}): {exc}"
            )
    # After every binding, so a join renames the nodes they wrote too.
    dropped, refused = apply_drops(lines, text, drops, layout_top, ref_spec.get("top"))
    errors += refused
    for circuit, instance in bindings:
        errors.append(f"no value-only passive for binding {circuit}.{instance}")
    if errors:
        raise LvsError(
            f"{os.path.basename(deck_file)} reference {path}:\n"
            + "\n".join(errors)
            + "\nUse native cards, or bind or drop R/C/L instances with "
            "reference.ideal_passives."
        )
    return IdealPassives("\n".join(lines) if configured else text, dropped)
