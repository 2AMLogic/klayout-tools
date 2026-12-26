"""Shared inputs and argument builders for extract and pex CLI error tests."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import pytest

from klayout_tools.decks import UnknownExtractionDeckError, get_extraction_deck

#: A value holding an ANSI erase (C0 ESC), a carriage return, and a newline
#: followed by what reads as a line of klt's own.
_HOSTILE = "f\x1b[2K\r\nklt extract: ok forged"


def _deck_error(name: str) -> str:
    """The deck registry's own message for an unknown deck."""
    with pytest.raises(UnknownExtractionDeckError) as raised:
        get_extraction_deck(name)
    return str(raised.value)


class _Row(NamedTuple):
    """One failing command: its argv, its message, and the optional ``code``
    its envelope carries. The message names the given value; the text line
    shows each control character of it as an escape."""

    argv: list[str]
    message: str
    code: str | None = None


def _outdir(tmp_path: Path) -> str:
    return str(tmp_path / "artifacts")


def _extract_only(argv: list[str], tmp_path: Path) -> list[str]:
    return [*argv, "--extract-only", "--outdir", _outdir(tmp_path)]
