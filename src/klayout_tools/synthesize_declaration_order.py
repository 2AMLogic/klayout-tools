"""Which source lines a declaration reorder may move, and how to reorder
them -- the text half of ``klt synthesize --order-sensitivity`` (issue
#10226; the engine half is :mod:`klayout_tools.synthesize_order_sensitivity).

Reordering the module-level ``reg`` declarations of a Verilog source is
semantically neutral only if nothing but those lines moves and each one
stays in the scope it was declared in. This module decides that line by
line, over the raw source text, with no Verilog grammar: it is a
deliberately conservative scanner (:func:`movable_reg_lines`). A construct
it does not recognise is left in place, which can only narrow the measured
band -- never make a variant mean something different from the source.

What is eligible, all of it at once:

- inside the top module's body (:func:`find_module`), past its header --
  ports and parameters never move;
- a complete single-line ``reg`` declaration with no initializer
  (``reg [7:0] a, b;``), so an initial value can never end up ahead of the
  statement meant to follow it;
- outside every comment and string literal (:func:`comment_free_lines`);
- at the module's unconditional scope: not inside any ``begin``/``end``,
  ``function``, ``task``, ``generate`` or ``case`` block, not inside a
  preprocessor `` `ifdef ``/`` `ifndef `` region, not the single item of a
  bare generate-level ``if``/``else``/``for``, and carrying no compiler
  directive of its own.

Whole lines move (:func:`permute`), so every variant is the same multiset
of lines as the source by construction; :func:`same_line_multiset` is the
independent re-check a caller runs before trusting one. Which line goes
where is :func:`variant_permutation`, a pure function of
``(seed, index, size)`` -- the same seed gives the same permutations.

The one positional thing Verilog has is left to the engine to report: a
`` `define `` takes effect from its own line onward, so a moved line that
uses a macro can land above the macro's definition, and Yosys rejects that
variant ("Non-constant range in declaration"). A ``parameter``/``localparam``
referenced before its declaration is accepted and elaborates to the same
design.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass

#: Comments and string literals, blanked to spaces rather than deleted so
#: every source line keeps its length and the result lines up 1:1 with
#: ``text.split("\\n")``. Only ``"`` delimits a string: ``'`` is Verilog's
#: literal marker (``8'h00``, ``'0``).
_INERT_RE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"', re.DOTALL)

_MODULE_KEYWORD_RE = re.compile(r"\b(module|endmodule)\b")
_MODULE_NAME_RE = re.compile(r"\s+(?:automatic\s+)?([A-Za-z_][\w$]*)")
_REG_DECL_RE = re.compile(r"^reg\b[^=;]*;\s*$")
_BLOCK_OPEN_RE = re.compile(
    r"\b(?:begin|function|task|generate|case|casez|casex|randcase)\b"
)
_BLOCK_CLOSE_RE = re.compile(r"\b(?:end|endfunction|endtask|endgenerate|endcase)\b")
_BARE_CONDITIONAL_RE = re.compile(r"\b(?:if|else|for)\b")
_PP_OPEN_RE = re.compile(r"`(?:ifdef|ifndef)\b")
_PP_CLOSE_RE = re.compile(r"`endif\b")
_COMPILER_DIRECTIVE_RE = re.compile(
    r"`(?:ifdef|ifndef|elsif|else|endif|define|undef|undefineall|include|"
    r"timescale|default_nettype|resetall|line|celldefine|endcelldefine|"
    r"begin_keywords|end_keywords|unconnected_drive|nounconnected_drive)\b"
)


def comment_free_lines(text: str) -> list[str]:
    """``text`` split on ``"\\n"``, each line's comments and string-literal
    contents blanked to spaces (see :data:`_INERT_RE`)."""
    blanked = _INERT_RE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)
    return blanked.split("\n")


def find_module(code_lines: list[str], name: str) -> tuple[int, int, int] | None:
    """``(first, offset, last)`` for the top-level ``module <name>``: the
    line indexes of its ``module`` and ``endmodule`` keywords and, on the
    first line, the character offset just past the name. ``None`` when no
    source declares the module literally (a macro or an `` `include ``
    produces it). ``module``/``endmodule`` are paired by nesting depth, so a
    nested module never closes its parent early; the name may carry SV's
    ``automatic`` qualifier."""
    depth = 0
    start: tuple[int, int] | None = None
    for index, code in enumerate(code_lines):
        for match in _MODULE_KEYWORD_RE.finditer(code):
            if match.group(1) == "module":
                depth += 1
                named = _MODULE_NAME_RE.match(code, match.end())
                if depth == 1 and start is None and named and named.group(1) == name:
                    start = (index, named.end())
            else:
                depth -= 1
                if start is not None and depth == 0:
                    return start[0], start[1], index
    return None


def _header_end(code_lines: list[str], first: int, offset: int) -> int:
    """The line holding the ``;`` that closes the module header, scanned
    from the name and counting parentheses (a multi-line ANSI port list).
    A ``;`` at paren depth zero ends it unless SV's ``import pkg::*;``
    form is followed by the parameter/port lists (``#(`` or ``(``)."""
    depth = 0
    for index in range(first, len(code_lines)):
        code = code_lines[index][offset:] if index == first else code_lines[index]
        for position, char in enumerate(code):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == ";" and depth == 0:
                rest = code[position + 1 :].lstrip()
                if not rest or rest[0] not in "#(":
                    return index
    return first


@dataclass
class _Scope:
    """Where the next line of a module body sits, as far as this scanner
    must tell: inside a block (``depth``), or inside the single item of a
    bare generate-level ``if``/``else``/``for`` that has no ``begin``
    (``pending``). A line that both closes a block and continues at module
    scope (``end else``) is processed for the scope it leaves the scanner
    in; a line wholly inside a block is skipped."""

    depth: int = 0
    pending: bool = False

    def advance(self, code: str) -> None:
        before = self.depth
        self.depth += len(_BLOCK_OPEN_RE.findall(code)) - len(
            _BLOCK_CLOSE_RE.findall(code)
        )
        if before and self.depth:
            return
        if _BLOCK_OPEN_RE.search(code):
            self.pending = False
        elif _BARE_CONDITIONAL_RE.search(code):
            self.pending = not code.endswith(";")
        elif self.pending:
            self.pending = not code.endswith(";")


def movable_reg_lines(code_lines: list[str], span: tuple[int, int, int]) -> list[int]:
    """Indexes of the lines :func:`permute` may move inside ``span``
    (:func:`find_module`'s value) -- the module docstring's eligibility
    rule. The header and the ``endmodule`` line are never candidates.

    Eligibility is judged on each line's scope *before* the line is
    accounted for, and preprocessor depth is counted wherever an `` `ifdef``
    /`` `endif `` appears, so a directive sharing a line with code still
    delimits the region for the lines after it.
    """
    first, offset, last = span
    scope = _Scope()
    pp_depth = 0
    movable: list[int] = []
    for index in range(_header_end(code_lines, first, offset) + 1, last):
        code = code_lines[index].strip()
        eligible = (
            not (scope.depth or pp_depth or scope.pending)
            and _REG_DECL_RE.match(code) is not None
            and _COMPILER_DIRECTIVE_RE.search(code) is None
        )
        if eligible:
            movable.append(index)
        scope.advance(code)
        pp_depth += len(_PP_OPEN_RE.findall(code)) - len(_PP_CLOSE_RE.findall(code))
    return movable


def variant_permutation(seed: int, index: int, size: int) -> tuple[int, ...]:
    """The permutation of ``range(size)`` for variant ``index`` under
    ``seed``: a Fisher-Yates shuffle whose every draw is the first 64 bits
    of ``sha256("<seed>:<index>:<slot>")``.

    Written out rather than ``random.Random(seed).shuffle`` because the
    contract is reproducibility: this depends on nothing but its three
    arguments, not on ``random``'s algorithm (which that module reserves
    the right to change between Python versions), so "the same seed gives
    the same permutations" holds for every run that reads a committed
    block. Variant ``index`` is independent of ``N``: a larger ``N``
    extends a smaller one.
    """
    order = list(range(size))
    for slot in range(size, 1, -1):
        digest = hashlib.sha256(f"{seed}:{index}:{slot}".encode()).digest()
        picked = int.from_bytes(digest[:8], "big") % slot
        order[slot - 1], order[picked] = order[picked], order[slot - 1]
    return tuple(order)


def permute(
    lines: list[str], movable: list[int], permutation: tuple[int, ...]
) -> list[str]:
    """``lines`` with the eligible lines reordered: slot ``movable[i]``
    receives ``lines[movable[permutation[i]]]``. Every other line keeps its
    place; an identity permutation returns ``lines`` unchanged."""
    variant = list(lines)
    for slot, source in enumerate(permutation):
        variant[movable[slot]] = lines[movable[source]]
    return variant


def same_line_multiset(original: list[str], variant: list[str]) -> bool:
    """Whether ``variant`` is ``original`` reordered: as many lines, and
    the same multiset of line texts."""
    return Counter(original) == Counter(variant)
