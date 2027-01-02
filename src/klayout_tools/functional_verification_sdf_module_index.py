"""One pass over a Verilog source text that tells, for every cell, where its
``module <cell> ... endmodule`` chunks are, so that classifying many cells
against the same sources never rescans them (issue #11968).

The #2363 physical-only pass
(:func:`functional_verification_sdf._sdf_cell_model_is_physical_only`) used
to run one ``\\bmodule\\s+<cell>\\b.*?\\bendmodule\\b`` regex over every
source text per distinct cell name. The leading ``\\b`` keeps ``re`` from
using its literal-prefix fast path, so a cell the text does not define still
costs a full scan -- and the #11246 wrapper pass gives every wrapped instance
a module of its own: one distinct cell name per wrapper, and a second
multi-megabyte source to scan. That product was hours on a flat post-route
netlist, with nothing written in between, so the run looked stalled.

:class:`_VerilogModuleIndex` reads each text once -- every ``module`` header
by the identifier that follows it, and every ``endmodule`` -- and then
assembles a cell's chunks from those positions exactly as the per-cell
regex's ``finditer`` would have found them: same chunks, same order, same
non-overlap. The head regex itself, anchored at an indexed header, still
confirms every hit. A name the index cannot key on (anything but ``[\\w$]+``,
an escaped Verilog name for instance) tries every header instead.

The single-module lookups at the end (:func:`_find_toplevel_header`,
:func:`_module_body`) do not read a ``module`` or ``endmodule`` inside a
comment or a string literal as code (issue #12086). Lexing a large library
costs far more than searching it, so only a text that may declare the module
(:func:`_may_declare`) is lexed, and the last few lexed texts are kept: a run
looks up one module per cell type in the same library.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from functools import lru_cache

from ._verilog_text import (
    VERILOG_OPAQUE_PATTERN,
    mask_verilog_comments_and_strings,
    strip_verilog_comments,
)
from .functional_verification_hdl_units import _HDL_LITERAL

#: The head of a ``module <name> ... endmodule`` chunk: the keyword and the
#: whole name. ``$`` is part of a Verilog name: ``top$0`` is not ``top``.
_VERILOG_MODULE_HEAD_TEMPLATE = r"\bmodule\s+{name}(?![\w$])"

#: A ``module <name> ... endmodule`` block for a *named* cell, matched
#: non-greedily so the first ``endmodule`` closes it. The per-cell scan this
#: module's index stands in for, still what every caller that looks up one
#: module runs, and what :meth:`_VerilogModuleIndex.chunks` reproduces.
_VERILOG_MODULE_CHUNK_TEMPLATE = _VERILOG_MODULE_HEAD_TEMPLATE + r".*?\bendmodule\b"

#: Every ``module`` header of a text: the keyword, its whitespace, and --
#: through a zero-width lookahead, so that one header never swallows the
#: next -- the identifier that follows it (empty when none does).
_VERILOG_MODULE_HEADER_RE = re.compile(r"\bmodule\s+(?=([\w$]*))")

#: Every ``endmodule`` that can close a chunk.
_VERILOG_ENDMODULE_RE = re.compile(r"\bendmodule\b")

#: A cell name the header index can key on: exactly what ``[\\w$]*`` captures
#: after ``module``, so such a name is answered from the index and never by
#: trying every header.
_VERILOG_WORD_RE = re.compile(r"[\w$]+")

_ENDMODULE_LENGTH = len("endmodule")

#: What may separate ``module`` from a name: whitespace and comments.
_VERILOG_GAP = r"(?:\s|//[^\n]*\n|/\*[^*]*\*+(?:[^/*][^*]*\*+)*/)+"

#: Every ``module`` keyword that may open a declaration in a text that was not
#: lexed, with the identifier after it. The gap is looked at and not consumed:
#: a comment holding ``module`` must not hide the declaration after it. The
#: literal comes first, which lets ``re`` search for it directly.
_MAY_DECLARE_RE = re.compile(rf"module(?<!\wmodule)(?={_VERILOG_GAP}(\\\S+|[\w$]*))")

#: The ``module`` headers and ``endmodule``s of a text without comments and
#: strings. Any other escaped identifier is consumed whole, so that neither
#: keyword is found inside one.
_MODULE_TOKEN_RE = re.compile(
    r"(?<![\w$])(?:module\s+(?P<name>\\\S+|[\w$]+)|(?P<end>endmodule)(?![\w$]))|\\\S+"
)


def _may_declare(text: str, module: str) -> bool:
    """False only for a ``text`` that cannot declare ``module``, so that no
    such text is lexed. Every declaration passes, one with comments before its
    name included: unrelated text must not decide whether it is found."""
    if module not in text:
        return False
    return re.search(rf"\bmodule{_VERILOG_GAP}{re.escape(module)}", text) is not None


def _empty_strings(text: str) -> str:
    """``text`` without comments, each string literal emptied to ``""``: no
    text inside one is read as code, and it stays the operand it was, so that
    ``["A"-1:3]`` is not read as ``[-1:3]``."""
    return _HDL_LITERAL.sub(
        lambda m: m["keep"] or ('""' if m[0].startswith('"') else " "), text
    )


_without_comments = lru_cache(maxsize=4)(strip_verilog_comments)
_code_only = lru_cache(maxsize=4)(_empty_strings)


class _VerilogModuleIndex:
    """Every ``module`` header and ``endmodule`` of one Verilog source text,
    read in a single pass."""

    __slots__ = ("_text", "_starts", "_headers", "_ends")

    def __init__(self, text: str) -> None:
        self._text = text
        self._starts: list[int] = []
        self._headers: dict[str, list[int]] = {}
        for match in _VERILOG_MODULE_HEADER_RE.finditer(text):
            self._starts.append(match.start())
            self._headers.setdefault(match[1], []).append(match.start())
        self._ends = [match.start() for match in _VERILOG_ENDMODULE_RE.finditer(text)]

    def chunks(self, cell: str) -> Iterator[str]:
        """``cell``'s ``module <cell> ... endmodule`` chunks in this text,
        exactly as ``finditer`` over :data:`_VERILOG_MODULE_CHUNK_TEMPLATE`
        yields them: each runs from a header the head regex matches at to
        the first ``endmodule`` after that header, and none overlaps the
        chunk before it.

        A ``[\\w$]+`` name is looked up among the headers (every position the
        head regex matches is a ``\\bmodule\\s+`` position whose captured
        identifier is that name); any other name tries every header. A
        header with no ``endmodule`` after it yields nothing, and neither
        does any header after it."""
        text = self._text
        head = re.compile(_VERILOG_MODULE_HEAD_TEMPLATE.format(name=re.escape(cell)))
        starts: Iterable[int] = self._starts
        if _VERILOG_WORD_RE.fullmatch(cell):
            starts = self._headers.get(cell, ())
        cursor = 0
        for start in starts:
            if start < cursor:
                continue
            header = head.match(text, start)
            if header is None:
                continue
            end = bisect_left(self._ends, header.end())
            if end == len(self._ends):
                break
            cursor = self._ends[end] + _ENDMODULE_LENGTH
            yield text[start:cursor]


class _ModuleSources:
    """Several Verilog source texts, for looking up many modules in them.

    Each text is searched for ``module`` headers once, and lexed at most once,
    when it declares a name that is asked for. Looking up every child of a
    hierarchical netlist then reads the netlist twice, not twice per child
    (issue #12559). Modules are known by their complete Verilog identifier,
    an escaped one without its backslash: ``top$0`` is not ``top``."""

    def __init__(self, texts: list[str]) -> None:
        self._texts = texts
        self._names = [
            {_identifier(token) for token in _MAY_DECLARE_RE.findall(text)}
            for text in texts
        ]
        self._spans: dict[int, dict[str, tuple[int, int]]] = {}

    def declaration(self, module: str) -> str | None:
        """The source text of ``module``'s first declaration, comments and
        strings included. One inside a comment or a string is not one."""
        for number, text in enumerate(self._texts):
            if module not in self._names[number]:
                continue
            if number not in self._spans:
                self._spans[number] = _declaration_spans(text)
            span = self._spans[number].get(module)
            if span is not None:
                return text[slice(*span)]
        return None


def _identifier(token: str) -> str:
    """The name a Verilog identifier token stands for."""
    return token.removeprefix("\\")


def _declaration_spans(text: str) -> dict[str, tuple[int, int]]:
    """Where each module's first declaration is in ``text``: from its header
    to the ``endmodule`` that closes it. One that never closes is left out."""
    spans: dict[str, tuple[int, int]] = {}
    opened: list[tuple[str, int]] = []
    for token in _MODULE_TOKEN_RE.finditer(mask_verilog_comments_and_strings(text)):
        if token["name"]:
            opened.append((_identifier(token["name"]), token.start()))
        elif token["end"]:
            for name, start in opened:
                spans.setdefault(name, (start, token.end()))
            opened.clear()
    return spans


def _balanced_group(text: str, start: int) -> tuple[str, int] | None:
    """``(inner, end)`` of the parenthesised group opening at ``text[start]``
    (``end`` is the index after the closing paren), or ``None`` when
    ``text[start]`` is not ``(`` or the group never closes."""
    if start >= len(text) or text[start] != "(":
        return None
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index], index + 1
    return None


def _header_at(text: str, position: int) -> tuple[str, str] | None:
    """``(parameter_list, port_list)`` of the module header that continues at
    ``text[position]``, or ``None`` when no complete header does."""
    parameters = ""
    if text.startswith("#", position):
        group = _balanced_group(text, text.find("(", position))
        if group is None or text[position + 1 : text.find("(", position)].strip():
            return None
        parameters, position = group
        while position < len(text) and text[position].isspace():
            position += 1
    ports = _balanced_group(text, position)
    if ports is None or not text[ports[1] :].lstrip().startswith(";"):
        return None
    return parameters, ports[0]


def _find_toplevel_header(
    source_paths: list[str], hdl_toplevel: str
) -> tuple[str | None, tuple[str, str] | None]:
    """``(source_text, (parameter_list, port_list))`` for the first source
    declaring ``module <hdl_toplevel>``, with an optional ``#( ... )``
    parameter list (empty string when absent) -- issue #4521. Balanced
    parentheses, since a default such as ``(2+3)`` nests. All three are read
    with comments removed; string literals are kept, for parameter defaults.
    ``(None, None)`` when no source has the declaration."""
    start = r"\bmodule\s+" + re.escape(hdl_toplevel) + r"(?![A-Za-z0-9_$])\s*"
    # Strings and escaped names are consumed whole, so none holds a declaration.
    token_re = re.compile(rf"{VERILOG_OPAQUE_PATTERN}|(?P<start>{start})", re.S)
    for path in source_paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        if not _may_declare(text, hdl_toplevel):
            continue
        text = _without_comments(text)
        for match in token_re.finditer(text):
            if match["start"] is not None:
                header = _header_at(text, match.end())
                if header is not None:
                    return text, header
    return None, None


def _module_body(source_texts: list[str], module: str) -> str | None:
    """Text of ``module``'s declaration after its header's terminating ``;``,
    without comments and with every string literal emptied to ``""``, from
    the first source defining it."""
    chunk_re = re.compile(
        _VERILOG_MODULE_CHUNK_TEMPLATE.format(name=re.escape(module)), re.DOTALL
    )
    for text in source_texts:
        if not _may_declare(text, module):
            continue
        chunk = chunk_re.search(_code_only(text))
        if chunk is not None:
            return chunk[0][chunk[0].find(";") + 1 :]
    return None
