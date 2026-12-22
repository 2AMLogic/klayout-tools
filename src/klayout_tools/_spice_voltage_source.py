"""Independent voltage-source cards used as static switching evidence."""

from __future__ import annotations

import re

from ._spice_tokens import split_spice_tokens

TIME_VARYING_SOURCE_FUNCTIONS = ("PULSE", "PWL")
# ngspice end-of-line comments terminate the physical line, even on a '+'
# continuation. Scope and waveform checks both consume the resulting code.
_COMMENT = re.compile(r";|(?<!\S)\$|//")
_FUNCTION = re.compile(r"(?:PULSE|PWL)\(\s*\S.*\)$", re.IGNORECASE)
_FUNCTION_SPACE = re.compile(r"\b(PULSE|PWL)\s+\(", re.IGNORECASE)


def source_line(line: str) -> str:
    return _COMMENT.split(line, maxsplit=1)[0].strip()


def voltage_source_name(name: str) -> str:
    """Case-insensitive SPICE instance name, accepting an omitted leading V."""
    lower = name.lower()
    return lower if lower.startswith("v") else "v" + lower


def is_switching_source_card(card: str, name: str) -> bool:
    """Check a single folded V card and its transient function after both nodes."""
    if len(card.splitlines()) != 1 or source_line(card) != card:
        return False
    fields = split_spice_tokens(_FUNCTION_SPACE.sub(r"\1(", card))
    return (
        len(fields) >= 4
        and fields[0].lower() == voltage_source_name(name)
        and any(_FUNCTION.fullmatch(token) for token in fields[3:])
    )
