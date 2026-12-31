"""Which cards a netlist's ``.if``/``.elseif``/``.else``/``.endif`` blocks leave
in the circuit, as far as a lexical reader can tell (issue #12236).

A state is ``True`` (in), ``False`` (out) or ``None`` (cannot be told): only a
condition written as a plain number is decided. Measured on ngspice-47: the
blocks apply within one ``.subckt`` body (or the top level), so a block around
a whole ``.subckt`` does not remove that subcircuit's cards, and ``.param``,
``.option`` and ``.subckt`` cards take effect even inside a false block.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from ._spice_number import parse

_DIRECTIVE_RE = re.compile(r"\.(if|elseif|else|endif)\b(.*)", re.IGNORECASE)


def _all(states: Iterable[bool | None]) -> bool | None:
    """Three-valued ``and``."""
    seen = list(states)
    if False in seen:
        return False
    return None if None in seen else True


def _not(state: bool | None) -> bool | None:
    return None if state is None else not state


def _condition(text: str) -> bool | None:
    """The truth of a condition, or ``None`` when it is not a plain number."""
    value = text.strip()
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    number = parse(value)
    return None if number is None else number != 0


class Conditions:
    """The open ``.if`` chains of one ``.subckt`` body (or the top level)."""

    def __init__(self) -> None:
        # Per chain: (the current branch, it or an earlier one was taken).
        self._chains: list[tuple[bool | None, bool | None]] = []

    def directive(self, line: str) -> bool:
        """Apply ``line`` if it is a conditional card; return whether it is."""
        match = _DIRECTIVE_RE.match(line)
        if match is None:
            return False
        word, rest = match[1].lower(), match[2]
        if word == "if":
            value = _condition(rest)
            self._chains.append((value, value))
        elif self._chains:
            _, taken = self._chains.pop()
            if word != "endif":
                value = _condition(rest) if word == "elseif" else True
                current = _all((_not(taken), value))
                taken = _not(_all((_not(taken), _not(value))))  # taken or value
                self._chains.append((current, taken))
        return True

    @property
    def active(self) -> bool | None:
        """Whether a card at this point is in the circuit."""
        return _all(current for current, _ in self._chains)
