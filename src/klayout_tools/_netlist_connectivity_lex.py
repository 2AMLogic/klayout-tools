"""Lexical helpers for the open-input scan of a structural Verilog netlist:
the token pattern, bracket-aware splitting, and the nets a connection
expression names (issue #11674). Depends on nothing else in the package;
:mod:`_netlist_connectivity_parse` and :mod:`netlist_connectivity_scan`
build on it. See the scan module's docstring for what a finding is.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Iterator, Sequence
from typing import NamedTuple

#: A net reference: ``(base name, bit index)``. ``None`` for the bit index
#: is a whole-net reference -- a scalar, an undeclared (implicit 1-bit) net,
#: or a vector named without a select.
NetRef = tuple[str, int | None]


class _ArrayBounds(NamedTuple):
    """Bounds of the outer dimension when a select can name an entire word."""

    outer: tuple[int, int] | None


# None denotes a scalar. An empty tuple denotes unresolved packed bounds.
_Bounds = tuple[int, int] | tuple[()] | _ArrayBounds | None


class _Tok(NamedTuple):
    kind: str  # "ident" | "escaped" | "number" | "string" | "constant" | "punct"
    value: str  # identifier (escape stripped), literal text, or one punctuation char
    line: int
    offset: int


def _is_name(tok: _Tok) -> bool:
    """Whether ``tok`` names something: a plain or an escaped identifier."""
    return tok.kind in ("ident", "escaped")


#: What may separate a literal's size, base and digits (``8 'b 0011``,
#: IEEE 1364-2005 3.5.1): white space or comments. The block-comment form
#: cannot run past its own ``*/`` when a match backtracks.
_GAP = r"(?:\s|//[^\n]*\n|/\*(?:[^*]|\*(?!/))*\*/)*"

#: The token pattern: one token per match. A constant (``1'b0``, ``8'h ff``,
#: ``2'b1x``, ``'z``) is a single ``number`` token, so a digit such as ``b``
#: or ``x`` can never be mistaken for an identifier, and an escaped
#: identifier (``\\inst/port ``) runs to its terminating whitespace, so an
#: embedded ``[`` is part of the name.
_TOKEN_RE = re.compile(
    r"\s+"
    r"|//[^\n]*|/\*.*?\*/"
    r'|(?P<string>"(?:\\.|[^"\\])*")'
    r"|(?P<escaped>\\\S+)"
    rf"|(?P<number>(?:\d[\d_]*{_GAP})?'[sS]?[bBoOdDhH]{_GAP}[0-9a-fA-FxXzZ_?]+"
    r"|'[xXzZ](?![A-Za-z0-9_$])|\d[\d_]*)"
    r"|(?P<ident>[A-Za-z_$][A-Za-z0-9_$]*)"
    r"|(?P<punct>\S)",
    re.DOTALL,
)


#: The keywords opening and closing a procedural block.
_BLOCK_OPENERS = ("begin", "fork")
_BLOCK_CLOSERS = ("end", "join", "join_any", "join_none")

#: Opening and closing brackets, paired.
_BRACKETS = {"(": ")", "[": "]", "{": "}"}

#: Keywords declaring elaboration constants, which are not nets, and the
#: keywords opening and closing the scopes such a declaration is local to.
_CONSTANT_KEYWORDS = frozenset({"parameter", "localparam", "specparam", "genvar"})
_SCOPE_OPENERS = frozenset(_BLOCK_OPENERS + ("function", "task"))
_SCOPE_CLOSERS = frozenset(_BLOCK_CLOSERS + ("endfunction", "endtask"))

#: A based literal without its separators: size, signedness, base and digits.
_LITERAL_RE = re.compile(r"(\d*)'([sS]?)([bBoOdDhH])([0-9a-fA-F]+)\Z")
_BASES = {"b": 2, "o": 8, "d": 10, "h": 16}


def _tokenize(text: str) -> list[_Tok]:
    line_starts = [0]
    line_starts += [match.end() for match in re.finditer(r"\n", text)]
    tokens: list[_Tok] = []
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if kind is None:
            continue
        value = match.group()
        if kind == "escaped":
            value = value[1:]
        tokens.append(
            _Tok(
                kind,
                value,
                bisect.bisect_right(line_starts, match.start()),
                match.start(),
            )
        )
    return tokens


def _skip_matched(tokens: Sequence[_Tok], i: int, open_char: str) -> int:
    """Index just past the bracket matching ``tokens[i]`` (an ``open_char``)."""
    close_char = _BRACKETS[open_char]
    depth = 0
    for j in range(i, len(tokens)):
        if tokens[j].value == open_char:
            depth += 1
        elif tokens[j].value == close_char:
            depth -= 1
            if depth == 0:
                return j + 1
    return len(tokens)


def _skip_selects(tokens: Sequence[_Tok], i: int) -> int:
    while i < len(tokens) and tokens[i].value == "[":
        i = _skip_matched(tokens, i, "[")
    return i


def _split_top_level(
    tokens: Sequence[_Tok], sep: str = ",", *, keep_empty: bool = False
) -> list[list[_Tok]]:
    """``tokens`` split on every ``sep`` outside all brackets; empty parts
    are dropped unless ``keep_empty`` (a connection list's empty slot,
    ``u(a, , y)``, is an open pin and must survive)."""
    parts: list[list[_Tok]] = []
    current: list[_Tok] = []
    depth = 0
    for tok in tokens:
        if tok.value in _BRACKETS:
            depth += 1
        elif tok.value in _BRACKETS.values():
            depth = max(0, depth - 1)
        if tok.value == sep and depth == 0:
            if current or keep_empty:
                parts.append(current)
            current = []
            continue
        current.append(tok)
    if current or (keep_empty and parts):
        parts.append(current)
    return parts


def _top_level_end(tokens: Sequence[_Tok], i: int, stop: set[str]) -> int:
    """Index of the first token at or after ``i`` that lies outside every
    bracket and whose value is in ``stop`` -- the end of the current
    statement (``{";"}``) or list item (``{";", ","}``), or the bracket
    closing around it; past the end when unterminated."""
    depth = 0
    while i < len(tokens):
        value = tokens[i].value
        if value in _BRACKETS:
            depth += 1
        elif value in _BRACKETS.values():
            depth -= 1
            if depth < 0:
                break
        elif value in stop and depth == 0:
            break
        i += 1
    return i


def _terminal_list(item: Sequence[_Tok]) -> int | None:
    """Where the parenthesised group ending ``item`` opens, if one does."""
    i = 0
    while i < len(item):
        if item[i].value != "(":
            i += 1
            continue
        j = _skip_matched(item, i, "(")
        if j == len(item):
            return i
        i = j
    return None


def _connections(
    tokens: Sequence[_Tok],
) -> tuple[dict[str, Sequence[_Tok]], list[list[_Tok]], bool]:
    """Split the instance's named, positional and wildcard connections."""
    named: dict[str, Sequence[_Tok]] = {}
    positional: list[list[_Tok]] = []
    wildcard = False
    for item in _split_top_level(tokens, keep_empty=True):
        if not item or item[0].value != ".":
            positional.append(item)
            continue
        if len(item) == 2 and item[1].value == "*":
            wildcard = True
            continue
        if len(item) < 2 or not _is_name(item[1]):
            continue
        port = item[1].value
        k = 2
        if k < len(item) and item[k].value == "[":
            k = _skip_matched(item, k, "[")
            port += "".join(tok.value for tok in item[2:k])
        named[port] = (
            item[k + 1 : -1] if k < len(item) and item[k].value == "(" else item[1:k]
        )
    return named, positional, wildcard


def _skip_statement(tokens: Sequence[_Tok], i: int, *, blocks: bool = False) -> int:
    """Step over the statement at ``tokens[i]``: past the next ``;`` at depth
    zero, or -- with ``blocks`` -- over a ``begin``/``fork`` body up to its
    matching ``end``/``join``, which is left in place for the caller (its
    ``: label``, if any, is the caller's to step over)."""
    depth = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind == "ident" and tok.value in _BLOCK_OPENERS:
            depth += 1
        elif tok.kind == "ident" and tok.value in _BLOCK_CLOSERS:
            depth -= 1
            if depth <= 0:
                return i
        elif tok.value == ";" and depth == 0:
            return i + 1
        i += 1
    return i


def _skip_to_keyword(tokens: Sequence[_Tok], i: int, keyword: str) -> int:
    """Step over a block closed by ``keyword``, past that keyword and its
    optional ``: label``."""
    while i < len(tokens) and not (
        tokens[i].kind == "ident" and tokens[i].value == keyword
    ):
        i += 1
    i = min(i + 1, len(tokens))
    return _skip_label(tokens, i)


def _skip_label(tokens: Sequence[_Tok], i: int) -> int:
    """Step over a ``: label`` at ``tokens[i]``, if that is what is there."""
    if i + 1 < len(tokens) and tokens[i].value == ":" and _is_name(tokens[i + 1]):
        return i + 2
    return i


def _declared_names(tokens: Sequence[_Tok]) -> Iterator[str]:
    """The name each declarator of a declaration declares: the last one
    before its initializer, outside every bracket."""
    for item in _split_top_level(tokens):
        name = None
        i = 0
        while i < len(item) and item[i].value != "=":
            if item[i].value in _BRACKETS:
                i = _skip_matched(item, i, item[i].value)
                continue
            if _is_name(item[i]):
                name = item[i].value
            i += 1
        if name is not None:
            yield name


def _construct_end(tokens: Sequence[_Tok], i: int) -> int:
    """Index just past the generate construct at ``tokens[i]``: a block or
    statement, with the ``for``/``if`` headers and ``else`` branches around
    it."""
    while i < len(tokens):
        value = tokens[i].value
        if value in ("for", "if") and i + 1 < len(tokens):
            i = _skip_matched(tokens, i + 1, "(")
            continue
        if value == "begin":
            i = _skip_label(tokens, _skip_statement(tokens, i) + 1)
        elif value == "case":
            i = _skip_to_keyword(tokens, i, "endcase")
        else:
            i = _top_level_end(tokens, i, {";"}) + 1
        if i >= len(tokens) or tokens[i].value != "else":
            break
        i += 1
    return i


def _names_a_constant(
    tokens: Sequence[_Tok], i: int, scopes: Sequence[tuple[dict[str, bool], int]]
) -> bool:
    """Whether the name at ``tokens[i]`` resolves to a constant. A port name
    (``.W(x)``), cell type or instance name is in another namespace."""
    if i and tokens[i - 1].value == ".":
        return False
    after = tokens[i + 1] if i + 1 < len(tokens) else None
    if after is not None and (_is_name(after) or after.value in ("(", "#")):
        return False
    name = tokens[i].value
    return next((names[name] for names, _ in reversed(scopes) if name in names), False)


def _mark_constants(
    tokens: Sequence[_Tok], inherited: Sequence[str], net_keywords: frozenset[str]
) -> Sequence[_Tok]:
    """``tokens`` with every use of an elaboration constant retyped
    ``constant``, so that it no longer names a net. A constant is visible only
    in the block or ``for`` loop declaring it, where it hides a net of the same
    name; a nested net declaration hides it in turn."""
    if not inherited and _CONSTANT_KEYWORDS.isdisjoint(tok.value for tok in tokens):
        return tokens  # the usual synthesized netlist
    marked = list(tokens)
    # Per open scope: name -> whether it is a constant, and where it ends.
    scopes = [(dict.fromkeys(inherited, True), len(tokens))]
    for i, tok in enumerate(tokens):
        while len(scopes) > 1 and i >= scopes[-1][1]:
            scopes.pop()
        keyword = tok.value if tok.kind == "ident" else None
        if keyword in _SCOPE_OPENERS:
            scopes.append(({}, len(tokens)))
        elif keyword in _SCOPE_CLOSERS:
            if len(scopes) > 1:
                scopes.pop()
        elif keyword == "for" and [t.value for t in tokens[i + 1 : i + 3]] == [
            "(",
            "genvar",
        ]:
            scopes.append(({}, _construct_end(tokens, i)))
        elif keyword in _CONSTANT_KEYWORDS or keyword in net_keywords:
            end = _top_level_end(tokens, i + 1, {";"})
            names = _declared_names(tokens[i + 1 : end])
            scopes[-1][0].update(dict.fromkeys(names, keyword in _CONSTANT_KEYWORDS))
        elif _is_name(tok) and _names_a_constant(tokens, i, scopes):
            marked[i] = tok._replace(kind="constant")
    return marked


def _number(token: _Tok) -> int:
    """The value of a constant index. Raises ``ValueError`` for a name, a
    literal with ``x``/``z`` digits, or a negative signed literal."""
    if token.kind != "number":
        raise ValueError
    text = re.sub(r"\s+|//[^\n]*\n|/\*.*?\*/", "", token.value, flags=re.DOTALL)
    text = text.replace("_", "")
    if "'" not in text:
        return int(text)
    match = _LITERAL_RE.match(text)
    if match is None:
        raise ValueError
    size, sign, base, digits = match.groups()
    width = int(size) if size else 32
    value = int(digits, _BASES[base.lower()]) % (1 << width)
    if sign and value >> (width - 1):
        raise ValueError
    return value


def _index(tokens: Sequence[_Tok]) -> int:
    """The value of a constant index or bound: a number, or a negated one
    (``-1``, which ``write_verilog`` emits for a vector declared below zero).
    Raises ``ValueError`` for anything else."""
    if len(tokens) == 2 and tokens[0].value == "-":
        return -_number(tokens[1])
    if len(tokens) != 1:
        raise ValueError
    return _number(tokens[0])


def _int_range(tokens: Sequence[_Tok]) -> tuple[int, int] | None:
    """``(msb, lsb)`` of a numeric ``[msb:lsb]`` range, else ``None``."""
    parts = _split_top_level(tokens, ":", keep_empty=True)
    if len(parts) == 2:
        try:
            return _index(parts[0]), _index(parts[1])
        except ValueError:
            return None
    return None


def _dimensions(
    tokens: Sequence[_Tok], start: int, *, unpacked: bool = False
) -> tuple[int, _Bounds]:
    """Consume adjacent dimensions and retain the bounds of the first."""
    first_end = _skip_matched(tokens, start, "[")
    outer = _int_range(tokens[start + 1 : first_end - 1])
    end = _skip_selects(tokens, first_end)
    if unpacked or end > first_end:
        return end, _ArrayBounds(outer)
    return end, outer or ()


def _bits_in_order(msb: int, lsb: int) -> range:
    step = -1 if msb >= lsb else 1
    return range(msb, lsb + step, step)


def _is_indexed_select(tokens: Sequence[_Tok]) -> bool:
    """Whether a select is ``start+:width`` or ``start-:width``. The tokenizer
    splits ``+:`` into two tokens."""
    return (
        len(tokens) >= 4 and tokens[-2].value == ":" and tokens[-3].value in {"+", "-"}
    )


def _select_refs(base: str, tokens: Sequence[_Tok]) -> list[NetRef]:
    """The bits a ``name[...]`` select names: one per bit of a numeric
    index, range or ``+:``/``-:`` part-select; a whole-net reference when
    the select is an expression this scan cannot evaluate."""
    try:
        return [(base, _index(tokens))]
    except ValueError:
        pass
    bounds = _int_range(tokens)
    if bounds is not None:
        return [(base, bit) for bit in _bits_in_order(*bounds)]
    if _is_indexed_select(tokens):
        try:
            start, width = _index(tokens[:-3]), _number(tokens[-1])
        except ValueError:
            return [(base, None)]
        if width > 0:
            first = start if tokens[-3].value == "+" else start - width + 1
            return [(base, bit) for bit in range(first, first + width)]
    return [(base, None)]


def _expr_refs(tokens: Sequence[_Tok], *, read_selectors: bool = False) -> list[NetRef]:
    """Net references with the bits of their first select, when known.

    For a read, continue scanning inside selectors for index dependencies.
    For a drive, skip them so only the selected net is marked driven.
    """
    refs: list[NetRef] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not _is_name(tok):
            continue
        next_value = tokens[i].value if i < len(tokens) else ""
        if next_value == "[":
            j = _skip_matched(tokens, i, "[")
            refs.extend(_select_refs(tok.value, tokens[i + 1 : j - 1]))
            if not read_selectors:
                i = _skip_selects(tokens, j)
        elif next_value != "(" or tok.kind != "ident" or not tok.value.startswith("$"):
            refs.append((tok.value, None))
    return refs


def _is_attribute(tokens: Sequence[_Tok], i: int) -> bool:
    """Whether ``tokens[i]`` opens a ``(* ... *)`` attribute: its ``*`` is
    adjacent to the ``(``. ``(*)``, the event wildcard, is not one."""
    return (
        tokens[i].value == "("
        and i + 2 < len(tokens)
        and tokens[i + 1].value == "*"
        and tokens[i + 1].offset == tokens[i].offset + 1
        and tokens[i + 2].value != ")"
    )


def _skip_attribute(tokens: Sequence[_Tok], i: int) -> int:
    """Step over the attribute at ``tokens[i]``, to the ``)`` adjacent to
    its closing ``*``."""
    j = i + 2
    while j + 1 < len(tokens):
        if (
            tokens[j].value == "*"
            and tokens[j + 1].value == ")"
            and tokens[j + 1].offset == tokens[j].offset + 1
        ):
            return j + 2
        if tokens[j].value == ";":
            return j + 1
        j += 1
    return j


def _strip_attributes(tokens: Sequence[_Tok]) -> list[_Tok]:
    """``tokens`` without their attributes, which carry no connection and may
    precede a port, a statement, a connection or an operand alike."""
    kept: list[_Tok] = []
    i = 0
    while i < len(tokens):
        if _is_attribute(tokens, i):
            i = _skip_attribute(tokens, i)
        else:
            kept.append(tokens[i])
            i += 1
    return kept


__all__ = ["NetRef"]
