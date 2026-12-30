"""Spell out the names newer Yosys tables in its RTLIL dumps (issue #11953).

Yosys 0.72's ``write_rtlil`` lists names once, in a ``metadata`` / ``twines``
block, and refers to them by number::

    metadata
      twines
        root 1056 "sram"
        suffix 1064 1056 "_bank"
      end
    end
    module $pub@1056  # \\sram

``$pub@N`` is entry ``N`` as a public (``\\``) name and ``$priv@N`` as it
stands; names built into Yosys stay written out. A suffix entry continues its
parent's text. :func:`resolve_names` returns such a dump as an older writer
spells it, so one reader serves both.
"""

from __future__ import annotations

import re

from .equiv_errors import EquivError

_TABLE_RE = re.compile(r"^metadata\n.*?^end\n", re.M | re.S)
#: ``(id, parent id, escaped text)``; a ``root`` entry has no parent.
_ENTRY_RE = re.compile(
    r'^ *(?:root|suffix) (\d+)(?: (\d+))? "((?:\\.|[^"\\\n])*)"$', re.M
)
#: A whole token: a quoted string, a comment, or anything up to whitespace.
#: As in Yosys's own reader, ``"`` and ``#`` only mean that at a token's start.
_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|#[^\n]*|[^\s"#]\S*')
_REFERENCE_RE = re.compile(r"\$(pub|priv)@(\d+)")
_ESCAPE_RE = re.compile(rb"\\([0-7]{3}|.)")


def resolve_names(text: str) -> str:
    """``text`` with every table reference replaced by the name it stands for,
    and without the table and comments. A dump with no table is returned as is.

    A reference the table does not define is an :class:`EquivError`: a name
    that cannot be read must not look like one that is not there.
    """
    table = _TABLE_RE.search(text)
    if table is None:
        return text
    entries = {
        int(index): (int(parent) if parent else None, _unescape(tail))
        for index, parent, tail in _ENTRY_RE.findall(table[0])
    }

    def spell(match: re.Match[str]) -> str:
        token = match[0]
        if token.startswith("#"):
            return ""
        reference = _REFERENCE_RE.fullmatch(token)
        if reference is None:
            return token
        name = _name(entries, int(reference[2]))
        return "\\" + name if reference[1] == "pub" else name

    body = _TOKEN_RE.sub(spell, text[: table.start()] + text[table.end() :])
    return re.sub(r"(?m) +$", "", body)


def _name(entries: dict[int, tuple[int | None, bytes]], index: int) -> str:
    """Entry ``index`` preceded by the text of its parents."""
    parts: list[bytes] = []
    parent: int | None = index
    try:
        while parent is not None:
            # A chain longer than the table is a cycle.
            if len(parts) > len(entries):
                raise KeyError(parent)
            parent, tail = entries[parent]
            parts.append(tail)
        return b"".join(reversed(parts)).decode("utf-8")
    except (KeyError, UnicodeDecodeError) as exc:
        raise EquivError(
            "request.opaque_cut planning pass dumped RTLIL whose name table does "
            f"not define '@{index}' readably -- this Yosys writes a format klt "
            "cannot read"
        ) from exc


def _unescape(text: str) -> bytes:
    """The bytes of a quoted RTLIL string's contents. Yosys writes a byte it
    cannot print as three octal digits, so decode only the whole name."""

    def byte(match: re.Match[bytes]) -> bytes:
        code = match[1]
        if len(code) == 3:
            return bytes([int(code, 8) & 0xFF])
        return {b"n": b"\n", b"t": b"\t"}.get(code, code)

    return _ESCAPE_RE.sub(byte, text.encode("utf-8"))
