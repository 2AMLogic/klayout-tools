"""Preflight value-only passive cards before the IHP runsets' model-keyed
SPICE reader.

``sg13g2.lvs`` and ``sg13cmos5l.lvs`` read through one delegate whose
device-class cache is keyed on the model name alone, so a model-less card
of a second element type lands in the first card's class (issues #9749,
#9779)."""

from __future__ import annotations

import math
import os
import re
from typing import Any

from ._spice_number import NUMBER_RE, parse
from ._spice_text import strip_spice_inline_comment
from ._spice_tokens import split_spice_tokens
from .lvs_base import LvsError
from .lvs_runset_sg13g2_cards import passive_card
from .lvs_source_cards import scoped_element_cards
from .netlist_normalize import split_params

_UNBOUND = object()
_NATIVE_INPUTS = {
    "R": "use rppd, rhigh or rsil with w, l and an explicit substrate node",
    "C": "use cap_cmim with w and l",
    "L": "supply native geometry and three terminals for inductor (including "
    "substrate), or four for inductor3 (including tap and substrate)",
}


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


def _geometry(binding: dict, key: str) -> str:
    literal = binding.get(key, "")
    value = (
        parse(literal)
        if isinstance(literal, str) and NUMBER_RE.fullmatch(literal)
        else None
    )
    if value is None or not math.isfinite(value) or value < 0:
        raise LvsError(f"{key} must be a nonnegative SPICE numeric string")
    if key in ("w", "l") and value == 0:
        raise LvsError(f"{key} must be positive")
    return literal


def _substrate_node(binding: dict) -> str:
    node = binding.get("substrate")
    if (
        not isinstance(node, str)
        or not re.fullmatch(r"""[^\s;='"{}()]+""", node)
        or node in ("$", "/", "\\")
    ):
        raise LvsError("substrate must name one explicit substrate node")
    return node


def _mapped_card(
    instance: str,
    nodes: list[str],
    params: dict[str, str],
    binding: Any,
    device_map: dict,
) -> str:
    element = instance[0].upper()
    if element == "L":
        raise LvsError(_NATIVE_INPUTS[element])
    if not isinstance(binding, dict):
        raise LvsError(f"expected a binding object: {_NATIVE_INPUTS[element]}")
    model = binding.get("model")
    if not isinstance(model, str):
        raise LvsError(f"missing native PDK model: {_NATIVE_INPUTS[element]}")
    native_params = {key: _geometry(binding, key) for key in ("w", "l")}
    allowed = {"model", "w", "l"}
    if element == "R":
        allowed.update(("substrate", "b", "ps"))
        nodes.append(_substrate_node(binding))
        native_params.update(
            {key: _geometry(binding, key) for key in ("b", "ps") if key in binding}
        )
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


def _bind_card(
    instance: str, fields: list[str], binding: Any, device_map: dict
) -> str | None:
    element = instance[0].upper()
    positional, params = split_params(fields)
    if not _value_only(positional, params, element):
        if binding is not _UNBOUND:
            raise LvsError("binding requires a two-node value-only card")
        return None
    if binding is _UNBOUND:
        raise LvsError(f"missing PDK model; {_NATIVE_INPUTS[element]}")
    return _mapped_card(instance, positional[:2], params, binding, device_map)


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


def bind_ideal_passives(text: str, ref_spec: dict, path: str, deck_file: str) -> str:
    """Validate all ideal cards against the original scopes and physical lines."""
    from .lvs_runset_reference import is_sg13g2_runset

    configured = "ideal_passives" in ref_spec
    if not is_sg13g2_runset(deck_file):
        if configured:
            raise LvsError(
                "reference.ideal_passives requires the sg13g2.lvs or "
                "sg13cmos5l.lvs runset"
            )
        return text
    bindings = _bindings(ref_spec["ideal_passives"]) if configured else {}
    lines = text.split("\n")
    errors = []
    for start, end, scope, card in scoped_element_cards(_scan_lines(lines)):
        element = card[0].upper()
        if element not in _NATIVE_INPUTS:
            continue
        instance, *fields = split_spice_tokens(card)
        circuit = scope or ".TOP"
        key = circuit.upper(), instance.upper()
        try:
            native = _bind_card(
                instance,
                fields,
                bindings.pop(key, _UNBOUND),
                ref_spec.get("device_map") or {},
            )
            if native is not None:
                lines[start] = native
                lines[start + 1 : end] = [""] * (end - start - 1)
        except LvsError as exc:
            errors.append(
                f"line {start + 1}, circuit {circuit}, {instance} ({element}): {exc}"
            )
    for circuit, instance in bindings:
        errors.append(f"no value-only passive for binding {circuit}.{instance}")
    if errors:
        raise LvsError(
            f"{os.path.basename(deck_file)} reference {path}:\n"
            + "\n".join(errors)
            + "\nUse native cards or bind R/C instances with reference.ideal_passives."
        )
    return "\n".join(lines) if configured else text
