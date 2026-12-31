"""Two-state SystemVerilog types in the sources of an opaque cut (issue #10869).

Assigning to a ``bit``, ``int`` or other two-state object turns ``x``/``z``
into 0, so a released or unknown macro output can then differ from every
binary value. Yosys lowers these objects to ordinary wires, so the planning
dumps cannot show the conversion. The preprocessed sources are the only
evidence: a two-state type outside a constant declaration refuses the cut.
Proofs that model unknowns read the same types
(:mod:`klayout_tools.equiv_source_guard`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD
from .equiv_opaque_sources import preprocessed_source

_TWO_STATE = frozenset({"bit", "byte", "shortint", "int", "longint"})
#: An ``enum`` is an ``int`` unless it names one of these base types.
_FOUR_STATE_BASES = frozenset({"logic", "reg", "integer"})
_CONSTANT = frozenset({"parameter", "localparam"})

#: Comments, strings and escaped identifiers cannot name a type.
_TOKEN = re.compile(
    r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\\\S+'
    r"|(?P<token>[A-Za-z_$][A-Za-z0-9_$]*|[^\sA-Za-z0-9_$])",
    re.S,
)


def refuse_two_state(commands: list[str], logs: list[Path], label: str) -> None:
    """``commands`` are one side's reads and ``logs`` the frontend log of each
    ``read_verilog`` among them, in order."""
    reads = [c for c in commands if c.startswith("read_verilog ")]
    for command, log in zip(reads, logs, strict=True):
        # Without -sv these keywords are ordinary identifiers.
        if "-sv" not in command.split()[1:-1]:
            continue
        keyword = two_state_type(preprocessed_source(log))
        if keyword:
            raise EquivError(
                f"{CUT_FIELD}: {label} source '{command.split()[-1]}' uses the "
                f"two-state type '{keyword}', which turns a released ('z') or "
                "unknown macro output into 0. The two-state proof cannot model "
                "that conversion. Use 'logic' or 'integer' (for an enum, a "
                "'logic' base type), or remove the cut"
            )


def two_state_type(source: str, *, exempt_constants: bool = True) -> str | None:
    """The first keyword of ``source`` that declares or casts to a two-state
    type, else ``None``. ``exempt_constants`` passes over the types of a
    ``parameter``/``localparam``."""
    tokens = [m["token"] for m in _TOKEN.finditer(source) if m["token"]]
    constants = set(_parameter_lists(tokens)) if exempt_constants else set()
    for index, token in enumerate(tokens):
        previous = tokens[index - 1] if index else ""
        if token == "enum":
            if _FOUR_STATE_BASES.intersection(tokens[index + 1 : index + 2]):
                continue
            return token
        if token not in _TWO_STATE or (exempt_constants and previous in _CONSTANT):
            continue
        if index in constants and previous in ("(", ","):
            continue
        return token
    return None


def _parameter_lists(tokens: list[str]) -> Iterator[int]:
    """The token positions inside each ``module name #( ... )`` header."""
    for index, token in enumerate(tokens):
        if token != "module" or tokens[index + 2 : index + 4] != ["#", "("]:
            continue
        depth = 0
        for position in range(index + 3, len(tokens)):
            depth += {"(": 1, ")": -1}.get(tokens[position], 0)
            if not depth:
                break
            yield position
