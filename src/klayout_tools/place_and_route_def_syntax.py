"""DEF lexing: check statement terminators before KLayout reads the layout,
lay a DEF out for the line-based section scans, and read a counted section
out of that layout."""

from __future__ import annotations

import re

from ._text import read_text
from .place_and_route_base import PlaceAndRouteError

#: The boundaries :func:`_reject_def_empty_statements` has to look at while
#: scanning a DEF for a stray statement terminator: a statement terminator,
#: the start of a ``#`` comment, and a string delimiter. The lookbehind and
#: the backslash pairs hide every *escaped* occurrence (``\;``, ``\#``,
#: ``\"`` -- KLayout's own DEF lexer convention, inside a string or a bare
#: name alike) from the scan: an odd run of backslashes before the character
#: makes it a literal, never a boundary, while an even run is part of the
#: preceding token and the character is a real boundary.
_DEF_SCAN_BOUNDARY_RE = re.compile(r'(?<!\\)(?:\\\\)*["#;]')

_SECTION_NAMES = (
    "BLOCKAGES COMPONENTS DESIGN FILLS GROUPS NETS NONDEFAULTRULES PINPROPERTIES "
    "PINS PROPERTYDEFINITIONS REGIONS SCANCHAINS SLOTS SPECIALNETS STYLES VIAS"
).split()

#: What decides where a DEF's statements fall, matched as KLayout's DEF reader
#: reads it: a quoted string (either quote) or a ``#`` comment opens only at
#: the start of a token, a backslash in a string takes the next character, a
#: line break included, and ``;`` ends a statement only as a token of its own
#: (``a;``, ``\;`` and ``\\;`` are parts of names). The leading lookahead and
#: the unrolled string patterns keep the scan quick on a large DEF.
_DEF_LAYOUT_RE = re.compile(
    r"""(?=["'#;E])(?:"""
    r'(?P<literal>(?<!\S)(?:"[^"\\]*(?:\\[\s\S][^"\\]*)*"'
    r"""|'[^'\\]*(?:\\[\s\S][^'\\]*)*'))"""
    r"|(?P<comment>(?<!\S)#[^\n]*)"
    r"""|(?P<terminator>(?<![^\s"']);(?!\S))"""
    rf"|(?<!\S)END\s+(?P<section>{'|'.join(_SECTION_NAMES)})(?!\S)"
    r")"
)

#: All that may sit between a statement boundary (a ``;`` or an ``END
#: <section>``) and the next statement: whitespace, or the one section header
#: that takes no ``;``.
_DEF_BETWEEN_STATEMENTS_RE = re.compile(r"\s*(?:PROPERTYDEFINITIONS\s+)?")


def def_statement_lines(text: str) -> str:
    """``text`` laid out for a line-based scan: a line break after every
    statement's ``;`` and around every ``END <section>``, comments dropped and
    no line break inside a quoted string. A string spanning lines has its line
    breaks replaced by spaces, so strings are not preserved byte for byte.

    DEF is token-based, so where ``END <section>`` or the next header sits on
    a line says nothing (issue #12038). ``END <section>`` closes a section
    only where a statement may start; inside one, as in the connection
    ``( END NETS )``, the words are names and stay put. Line breaks are only
    added, so a section scan reads every layout of a DEF alike and no section
    name in a comment or string opens or closes one. A header itself must
    still be on one line.
    """
    boundary = 0  # just past the last statement boundary

    def lay_out(match: re.Match[str]) -> str:
        nonlocal boundary
        if match["literal"]:
            return " ".join(match["literal"].splitlines())
        if not match["terminator"] and not _DEF_BETWEEN_STATEMENTS_RE.fullmatch(
            text, boundary, match.start()
        ):
            return "" if match["comment"] else match[0]
        boundary = match.end()
        if match["terminator"]:
            return ";\n"
        return f"\nEND {match['section']}\n" if match["section"] else ""

    return _DEF_LAYOUT_RE.sub(lay_out, text)


def read_def_statement_lines(path: str) -> str | None:
    """The DEF at ``path`` laid out by :func:`def_statement_lines`, or ``None``
    if it cannot be read (see :func:`~klayout_tools._text.read_text`)."""
    text = read_text(path)
    return None if text is None else def_statement_lines(text)


#: A line that opens a DEF section (``<SECTION> <n> ;``) or closes one
#: (``END <SECTION>``): where a section's body stops. A section whose own
#: ``END`` never arrives therefore cannot take the next section's records for
#: its own -- a truncated ``COMPONENTS`` would otherwise report the ``- VPWR``
#: and ``- VGND`` special nets after it as placed instances.
_SECTION_BOUNDARY_RE = re.compile(
    r"^[ \t]*(?:END[ \t\n]+\S+|([A-Z][A-Z0-9]*)[ \t\n]+\d+[ \t\n]*;)[ \t]*$",
    re.MULTILINE,
)

#: A negative coordinate on a continuation line is not a second record.
_COMPONENT_DASH_RE = re.compile(r"^[ \t]*-(?=[ \t]|$)", re.MULTILINE)
COMPONENT_START_RE = re.compile(r"^[ \t]*-[ \t]+(\S+)[ \t]+(\S+)", re.MULTILINE)


def _section_end(text: str, start: int) -> int:
    """An END or a known header like ``NETS 1 ;`` stops even a broken record.

    Other words followed by a count can open a section between statements,
    but inside one they can be wrapped properties like ``WEIGHT 3 ;``.
    The layout pass has removed comments and flattened quoted strings, so
    the lexer can check the preceding line's last token in isolation.
    """
    for boundary in _SECTION_BOUNDARY_RE.finditer(text, start):
        if boundary[1] is None or boundary[1] in _SECTION_NAMES:
            return boundary.start()
        pos = boundary.start()
        while pos > start and text[pos - 1].isspace():
            pos -= 1
        if pos == start:
            return boundary.start()
        token = _DEF_LAYOUT_RE.match(text, pos - 1)
        if token and token["terminator"]:
            return boundary.start()
    return len(text)


def counted_section(text: str, name: str) -> tuple[int, str] | None:
    """``(declared record count, body)`` of the DEF section ``name``, or
    ``None`` when ``text`` has no ``<name> <n> ;`` header line.

    The body uses LF for line breaks. It ends at the first section boundary,
    including a split header, or at the end of ``text`` when there is none.
    The caller checks whether the records read match the declared count.
    Read ``text`` laid out by :func:`def_statement_lines`,
    which gives an ``END`` that shares its line with a statement a line of
    its own (issue #12038).
    """
    # MULTILINE anchors see only LF. Keep the line boundaries of the power
    # audit's splitlines() scan, including form feeds and vertical tabs.
    text = text.replace("\r\n", "\n")
    for separator in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029":
        text = text.replace(separator, "\n")
    header = re.search(
        rf"^[ \t]*{re.escape(name)}[ \t]+(\d+)[ \t]*;[ \t]*$", text, re.MULTILINE
    )
    if header is None:
        return None
    return int(header[1]), text[header.end() : _section_end(text, header.end())]


def _one_component(body: str, start: int, end: int) -> bool:
    """Exactly one readable opening before the statement's terminator."""
    opening = COMPONENT_START_RE.search(body, start, end)
    return (
        opening is not None
        and not body[start : opening.start()].strip()
        and opening[1] not in ("+", ";")
        and opening[2] not in ("+", ";")
        and _COMPONENT_DASH_RE.search(body, opening.end(), end) is None
    )


def components_section(text: str) -> str | None:
    """The ``COMPONENTS`` body :func:`counted_section` reads, or ``None``
    unless every record opens with ``- <instance> <master>`` on one line
    and ends with its own terminator, and the count agrees with the header.

    A section cut off mid-way, or one whose records ran into the next section,
    would otherwise read as a complete list; a caller that counts or places
    its records must answer "cannot tell" instead. A header that agrees with
    an empty body is a real, measured "no instances".
    """
    section = counted_section(text, "COMPONENTS")
    if section is None:
        return None
    declared, body = section
    start = 0
    records = 0
    for token in _DEF_LAYOUT_RE.finditer(body):
        if not token["terminator"]:
            continue
        if not _one_component(body, start, token.start()):
            return None
        start = token.end()
        records += 1
    return body if records == declared and not body[start:].strip() else None


def component_attributes(section: str, start: int) -> str:
    """Attributes after a validated component opening, up to its real ``;``.

    Omit quoted property values so placement-like text in one cannot supply
    an instance's coordinates. A closing quote ends its token, so each value
    leaves a space behind: ``"x"+ PLACED`` is a placement, while the ``+`` of
    the bare name ``x"+`` is not one.
    """
    parts = []
    for token in _DEF_LAYOUT_RE.finditer(section, start):
        if token["section"]:
            continue
        parts.append(section[start : token.start()])
        if token["terminator"]:
            break
        start = token.end()
    return '"" '.join(parts)


def _scan_def_line_for_stray_terminator(
    line: str, in_string: bool, seen_token: bool
) -> tuple[bool, bool, bool]:
    """Advance the stray-terminator scan's state over one DEF ``line``.

    Returns ``(in_string, seen_token, stray)``: whether the line ends
    inside a ``"…"`` string, whether a token has been seen since the last
    ``;``, and whether the line holds a stray ``;`` -- one with no token
    before it since the previous ``;``. Plain text outside strings and
    comments counts as tokens wherever it sits on the line; a line ending
    inside a string leaves ``seen_token`` set, the opening quote having
    counted the whole string as one token.
    """
    stray = False
    pos = 0
    for match in _DEF_SCAN_BOUNDARY_RE.finditer(line):
        boundary = match.end() - 1
        if line[pos:boundary].strip():
            seen_token = True
        pos = match.end()
        char = line[boundary]
        if in_string:
            in_string = char != '"'
        elif char == '"':
            in_string = True
            seen_token = True
        elif char == "#":
            pos = len(line)  # the rest of the line is a comment
            break
        elif not seen_token:
            stray = True
            break
        else:
            seen_token = False
    if line[pos:].strip():
        seen_token = True
    return in_string, seen_token, stray


def _reject_def_empty_statements(def_path: str) -> None:
    """Raise :class:`PlaceAndRouteError` when the DEF at ``def_path`` holds
    an empty statement -- a ``;`` with no token before it since the previous
    ``;`` (issue #8289) -- naming the DEF and the 1-based line.

    KLayout 0.30.13 accepts an empty statement that the reference flow
    rejects. Scan line by line before the GDS merge so large routed DEFs
    fit in memory. Ignore terminators in comments and quoted strings
    (which may span lines), and respect backslash escapes. If the DEF
    cannot be opened or read, the subsequent layout read reports the error.
    """
    in_string = False
    seen_token = False
    try:
        with open(def_path, encoding="utf-8-sig", errors="replace") as handle:
            for lineno, line in enumerate(handle, start=1):
                in_string, seen_token, stray = _scan_def_line_for_stray_terminator(
                    line, in_string, seen_token
                )
                if stray:
                    raise PlaceAndRouteError(
                        f"DEF '{def_path}' has an empty statement (stray ';') "
                        f"at line {lineno}"
                    )
    except OSError:
        return
