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
confirms every hit. A name the index cannot key on (anything but ``\\w+``,
an escaped Verilog name for instance) tries every header instead.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterable, Iterator

#: The head of a ``module <name> ... endmodule`` chunk: the keyword and the
#: name, closed by the ``\\b`` the per-cell scan applied after it.
_VERILOG_MODULE_HEAD_TEMPLATE = r"\bmodule\s+{name}\b"

#: A ``module <name> ... endmodule`` block for a *named* cell, matched
#: non-greedily so the first ``endmodule`` closes it. The per-cell scan this
#: module's index stands in for, still what every caller that looks up one
#: module runs, and what :meth:`_VerilogModuleIndex.chunks` reproduces.
_VERILOG_MODULE_CHUNK_TEMPLATE = _VERILOG_MODULE_HEAD_TEMPLATE + r".*?\bendmodule\b"

#: Every ``module`` header of a text: the keyword, its whitespace, and --
#: through a zero-width lookahead, so that one header never swallows the
#: next -- the identifier that follows it (empty when none does).
_VERILOG_MODULE_HEADER_RE = re.compile(r"\bmodule\s+(?=(\w*))")

#: Every ``endmodule`` that can close a chunk.
_VERILOG_ENDMODULE_RE = re.compile(r"\bendmodule\b")

#: A cell name the header index can key on: exactly what ``\\w*`` captures
#: after ``module``, so such a name is answered from the index and never by
#: trying every header.
_VERILOG_WORD_RE = re.compile(r"\w+")

_ENDMODULE_LENGTH = len("endmodule")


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

        A ``\\w+`` name is looked up among the headers (every position the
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
