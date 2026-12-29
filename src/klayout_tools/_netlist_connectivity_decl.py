"""The type, packed dimensions and name of one Verilog declarator, for the
open-input scan's structural parser (:mod:`_netlist_connectivity_parse`).
"""

from __future__ import annotations

from collections.abc import Sequence

from ._netlist_connectivity_lex import (
    _Bounds,
    _dimensions,
    _is_name,
    _skip_matched,
    _skip_selects,
    _Tok,
)

#: Keywords that may follow a port direction or introduce a net/variable
#: declaration and carry no direction of their own (the subset a structural
#: netlist contains; a type this list lacks is stepped over harmlessly).
_DECLARATION_MODIFIERS = frozenset(
    {
        "wire",
        "reg",
        "logic",
        "var",
        "bit",
        "tri",
        "tri0",
        "tri1",
        "wand",
        "wor",
        "triand",
        "trior",
        "trireg",
        "uwire",
        "signed",
        "unsigned",
        "integer",
        "int",
        "byte",
        "shortint",
        "longint",
        "time",
    }
)
#: The types that carry their own packed width, and their signedness.
_TYPE_BOUNDS = {
    "integer": (31, 0),
    "int": (31, 0),
    "byte": (7, 0),
    "shortint": (15, 0),
    "longint": (63, 0),
    "time": (63, 0),
}
_DECLARATION_SIGN = {"signed": True, "unsigned": False} | {
    keyword: keyword != "time" for keyword in _TYPE_BOUNDS
}


def _declaration_prefix(
    tokens: Sequence[_Tok], i: int, bounds: _Bounds, signed: bool
) -> tuple[int, _Bounds, bool]:
    """Consume the type, packed dimensions and optional net strength/delay."""
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind == "ident" and tok.value in _DECLARATION_MODIFIERS:
            # Verilog-2005 lets ``int`` or ``byte`` name the net itself.
            if i + 1 >= len(tokens) or tokens[i + 1].value in {",", ";", "=", ")"}:
                break
            signed = _DECLARATION_SIGN.get(tok.value, signed)
            bounds = _TYPE_BOUNDS.get(tok.value, bounds)
        elif tok.value == "[":
            i, bounds = _dimensions(tokens, i)
            continue
        elif tok.value == "(":
            i = _skip_matched(tokens, i, "(")
            continue
        elif tok.kind != "number" and (
            tok.kind != "punct" or tok.value not in {"#", "."}
        ):
            break
        i += 1
    return i, bounds, signed


def _skip_user_type(
    tokens: Sequence[_Tok], i: int, bounds: _Bounds
) -> tuple[int, _Bounds]:
    """Step over a user-defined type before a declarator's name. Its width is
    unknown."""
    while i < len(tokens) and _is_name(tokens[i]):
        j = _skip_selects(tokens, i + 1)
        if j >= len(tokens) or not _is_name(tokens[j]):
            break
        i, bounds = j, ()
    return i, bounds


def _declarator_bounds(
    tokens: Sequence[_Tok], i: int, packed: _Bounds
) -> tuple[int, _Bounds]:
    if i < len(tokens) and tokens[i].value == "[":
        return _dimensions(tokens, i, unpacked=True)
    return i, packed
