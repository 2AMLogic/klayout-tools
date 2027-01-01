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
#: A keyword that, after a comma, starts another declaration.
_DECLARATIONS = _CONSTANT | _TWO_STATE | {"logic", "reg", "integer", "real", "time"}
#: An integer literal without ``x``, ``z`` or ``?``, whitespace removed.
_LITERAL = re.compile(
    r"(?:\d[\d_]*)?'[sS]?(?:[bB][01_]+|[oO][0-7_]+|[dD][\d_]+|[hH][\da-fA-F_]+)"
    r"|'[01]|\d[\d_]*"
)

#: Comments, strings and escaped identifiers cannot name a type.
_TOKEN = re.compile(
    r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\\\S+'
    r"|(?P<token>(?:\d[\d_]*\s*)?'[sS]?[bBoOdDhH]\s*[0-9a-fA-F_xXzZ?]+"
    r"|'[01xXzZ]|\d[\d_]*|[A-Za-z_$][A-Za-z0-9_$]*|[^\sA-Za-z0-9_$])",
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


def two_state_type(
    source: str, *, exempt_constants: bool = True, literal_constants: bool = False
) -> str | None:
    """The first keyword of ``source`` that declares or casts to a two-state
    type, else ``None``. ``exempt_constants`` passes over the types of a
    ``parameter``/``localparam``, and with ``literal_constants`` only where
    each name it declares is set to a literal free of ``x`` and ``z``."""
    tokens = _tokens(source)
    constants = set(_parameter_lists(tokens)) if exempt_constants else set()
    for index, token in enumerate(tokens):
        previous = tokens[index - 1] if index else ""
        if token == "enum":
            if _FOUR_STATE_BASES.intersection(tokens[index + 1 : index + 2]):
                continue
            return token
        if token not in _TWO_STATE:
            continue
        constant = exempt_constants and (
            previous in _CONSTANT or (index in constants and previous in ("(", ","))
        )
        if constant and (not literal_constants or _set_to_literals(tokens, index)):
            continue
        return token
    return None


def overrides_parameters(source: str) -> bool:
    """Whether ``source`` may give some module's parameter another value: a
    ``defparam``, or a ``#`` outside a module header. That is an instance
    override; a delay reads the same."""
    tokens = _tokens(source)
    return any(
        token == "defparam"
        # A header is `module name #`; an escaped name leaves no token.
        or (
            token == "#" and (tokens[index - 2] != "module" or tokens[index - 1] == ";")
        )
        for index, token in enumerate(tokens)
    )


def _tokens(source: str) -> list[str]:
    return [m["token"] for m in _TOKEN.finditer(source) if m["token"]]


def _set_to_literals(tokens: list[str], index: int) -> bool:
    """Whether every name declared after the type keyword at ``index`` is set
    to a defined literal."""
    position = index + 1
    while True:
        depth = 0
        while position < len(tokens) and (
            depth or tokens[position] in ("[", "signed", "unsigned")
        ):
            depth += {"[": 1, "]": -1}.get(tokens[position], 0)
            position += 1
        declarator = tokens[position : position + 4]
        if len(declarator) < 4:
            return False
        _, equals, value, end = declarator
        literal = _LITERAL.fullmatch("".join(value.split()))
        if equals != "=" or not literal or end not in (",", ";", ")"):
            return False
        position += 4
        if end != "," or _DECLARATIONS.intersection(tokens[position : position + 1]):
            return True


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
