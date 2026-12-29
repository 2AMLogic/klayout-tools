"""The cell-model half of the conditional-path wrapper (issue #11246): the
scalar ports and ``specify`` module paths a wrapper is built from, and the
condition-expression parser a model's ``if (...)`` condition and an SDF
``COND`` condition both go through before they are compared.

A wrapper is exact only when the model and the SDF say the same thing about
an arc, so every reader here fails closed: it returns ``None`` -- never a
best guess -- for a model whose ports are not all scalar ``input``/``output``
with simple names, a port list that mixes header conventions, a port with no
unique direction declaration (a function's ``input`` counts against the port
set), a ``specify`` path statement carrying a path operator it cannot read,
or a condition outside the grammar below. The wrapper pass
(``functional_verification_sdf_cond_wrapper``) then leaves that instance
alone and the #9513 refusal stands.

The condition grammar is the scalar core IEEE 1497 and Verilog share: simple
signal names, ``1'b0``/``1'b1`` (also ``0``/``1``), the unary ``~``/``!``, the
binary ``&``/``&&``/``|``/``||``/``^``, the equalities ``==``/``!=``/``===``/
``!==``, and parentheses, with Verilog's precedence, over the cell's scalar
*input* ports. ``&&``/``||``/``!`` are their bitwise spelling on one bit; the
equalities are kept as written, since ``B !== 1'b1`` and ``~B`` differ when
``B`` is unknown. Two conditions are equivalent when they agree on every
four-state (``0``/``1``/``x``/``z``) assignment of the signals either names
(:func:`equivalent`), so OpenSTA's ``COND ~B`` matches a model's ``if (~B)``
and ``COND B==1'b1`` a model's ``if (B)``, but ``COND B!==1'b1`` not
``if (~B)``.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import product
from typing import NamedTuple

from .functional_verification_sdf import (
    _VERILOG_DIRECTIVE_RE,
    _VERILOG_PATH_ARROW_RE,
    _VERILOG_PATH_EDGE_RE,
    _VERILOG_SIMPLE_IDENT_RE,
    _VERILOG_SPECIFY_BLOCK_RE,
)
from .functional_verification_sdf_unit_syntax import _sdf_matching_paren

#: The maximum number of distinct signals two compared conditions may name
#: between them: their truth table is enumerated, so it stays small. A cell
#: whose state depends on more inputs than this is left to the refusal.
_MAX_CONDITION_SIGNALS = 8

#: The conditions' tokens: a simple identifier, a 1-bit literal (``1'b1``,
#: or a bare ``0``/``1`` not adjoining an identifier's characters), or an
#: operator. Anything else -- a bit-select, an ``x``/``z`` literal, another
#: operator -- is a gap the tokenizer refuses.
_TOKEN_RE = re.compile(
    r"\s*(?:(?P<name>[A-Za-z_][A-Za-z0-9_$]*)|(?P<literal>\d*'[bB][01]"
    r"|(?<![A-Za-z0-9_$])[01](?![A-Za-z0-9_$]))"
    r"|(?P<op>===|!==|==|!=|&&|\|\||[&|^~!()]))"
)
_DELAY_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?\Z")
_MODULE_HEAD_RE = re.compile(r"(?<![\w$])module\s+([A-Za-z_][A-Za-z0-9_$]*)")
_NET_TYPES = r"(?:wire|reg|logic|signed|tri|wand|wor|tri0|tri1|supply0|supply1)"
_ANSI_PORT_RE = re.compile(
    rf"(input|output|inout)\b(?:\s+{_NET_TYPES}\b)*\s*(\[[^\]]*\])?"
    rf"\s*([A-Za-z_][A-Za-z0-9_$]*)\Z"
)
_DIRECTION_RE = re.compile(r"(input|output|inout)\b")
_LEADING_NET_TYPES_RE = re.compile(rf"^(?:\s*{_NET_TYPES}\b)+")
#: A string literal, a comment or an escaped identifier, whichever opens
#: first, so that ``//`` in a string or a name hides no code and a quote in a
#: comment or a name opens no string.
_LEXICAL_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|/\*.*?\*/|//[^\n]*|\\\S+', re.DOTALL)
_ESCAPED_NAME_RE = re.compile(r"\\\S+")
#: The keywords the structural readers look for. ``\if`` is a name, not ``if``.
_STRUCTURAL_WORDS = frozenset(
    "always begin case casex casez else end endcase endfunction endgenerate "
    "endmodule endspecify endtask fork for function generate if initial join "
    "macromodule module randcase task".split()
)
#: Words that open a named or anonymous block or a procedural construct. A
#: scope module containing any of them is not the flat structural netlist
#: the wrapper rewrites: an instance written under one is not the instance
#: the SDF path names.
_BLOCK_WORD_RE = re.compile(
    r"(?<![\w$])(?:begin|end|fork|join|generate|always|initial|if|case"
    r"|casex|casez|for|function|task)(?![\w$])"
)
_SPELLING = {"and": "&", "or": "|", "xor": "^"}
_OPERATORS = {"&": "and", "&&": "and", "|": "or", "||": "or", "^": "xor"}
_EQUALITIES = ("==", "!=", "===", "!==")


class _Port(NamedTuple):
    name: str
    direction: str


class _ModelPath(NamedTuple):
    """One ``specify`` module path: its condition text (``None`` for an
    unconditional path), whether it is ``ifnone`` or edge-sensitive, its
    single source and destination terminals (``None`` for any other terminal
    shape), and its delay text (``None`` for a path declared without one)."""

    condition: str | None
    ifnone: bool
    edge: bool
    source: str | None
    target: str | None
    delay: str | None


class _ConditionError(Exception):
    """A condition outside the grammar of this module, or one naming a
    signal that is not a scalar input port of the cell."""


def strip_verilog(text: str) -> str:
    """``text`` with every comment, string literal and preprocessor directive
    blanked out character for character, so an offset into the result is the
    same offset into ``text`` -- the form every reader here works on (the
    same comment stripping ``_verilog_cell_discarded_arcs`` applies to
    specify blocks)."""
    return _VERILOG_DIRECTIVE_RE.sub(_blank, strip_comments(text))


def strip_comments(text: str) -> str:
    """:func:`strip_verilog` with the preprocessor directives left in."""
    return _LEXICAL_RE.sub(_blank_unless_name, text)


def mask_escaped_names(text: str) -> str:
    """Comment-stripped ``text`` with the characters of each escaped
    identifier replaced, length kept, so that a structural reader sees one
    opaque token: the ``top`` in ``\\top/_1_`` is no instantiation of
    ``top``. An escaped spelling of a simple identifier (``\\top``) is that
    same name in Verilog, so it stays readable and is still counted."""
    return _ESCAPED_NAME_RE.sub(_opaque, text)


def _opaque(match: re.Match[str]) -> str:
    name = match[0][1:]
    if _VERILOG_SIMPLE_IDENT_RE.fullmatch(name) and name not in _STRUCTURAL_WORDS:
        return match[0]
    return "\\" + "~" * len(name)


def _blank(match: re.Match[str]) -> str:
    return " " * len(match[0])


def _blank_unless_name(match: re.Match[str]) -> str:
    return match[0] if match[0].startswith("\\") else _blank(match)


def module_chunk(text: str, module: str) -> str | None:
    """The ``module <module> ... endmodule`` chunk of a comment-stripped
    ``text`` when ``text`` declares it exactly once, else ``None``. A nested
    ``module`` inside the chunk makes it ``None`` too."""
    starts = [
        match.start()
        for match in re.finditer(
            rf"(?<![\w$])module\s+{re.escape(module)}(?![\w$])", text
        )
    ]
    if len(starts) != 1:
        return None
    end = re.search(r"(?<![\w$])endmodule(?![\w$])", text[starts[0] :])
    if end is None:
        return None
    chunk = text[starts[0] : starts[0] + end.end()]
    if len(re.findall(r"(?<![\w$])module(?![\w$])", chunk)) != 1:
        return None
    return chunk


def module_ports(chunk: str) -> list[_Port] | None:
    """``chunk``'s ports in header order with their directions, or ``None``
    unless every one is a scalar ``input``/``output`` with a simple name.
    Both header conventions are read, never mixed; a non-ANSI port's
    direction is the one declaration in the body (outside the ``specify``
    block) that names it, and every such declaration must name a header
    port -- so a function's ``input`` disqualifies the model."""
    header = _MODULE_HEAD_RE.match(chunk.lstrip())
    if header is None:
        return None
    after = chunk[header.end() :].lstrip()
    if not after.startswith("("):
        return None
    opening = header.end() + len(chunk[header.end() :]) - len(after)
    try:
        close = _sdf_matching_paren(chunk, opening)
    except Exception:
        return None
    ports = [token.strip() for token in chunk[opening + 1 : close].split(",")]
    if not all(ports):
        return None
    ansi = [_ANSI_PORT_RE.fullmatch(port) for port in ports]
    if any(match is not None for match in ansi):
        if not all(match is not None for match in ansi):
            return None
        if any(match[2] or match[1] == "inout" for match in ansi if match):
            return None
        return [_Port(match[3], match[1]) for match in ansi if match]
    return _non_ansi_ports(chunk, close, ports)


def _non_ansi_ports(
    chunk: str, header_end: int, ports: list[str]
) -> list[_Port] | None:
    """The ports of a non-ANSI header, each with the direction its one
    declaration in the body gives it -- ``None`` for any other shape."""
    if not all(_VERILOG_SIMPLE_IDENT_RE.fullmatch(port) for port in ports):
        return None
    declared: dict[str, str] = {}
    body = _VERILOG_SPECIFY_BLOCK_RE.sub(" ", chunk[header_end + 1 :])
    for statement in body.split(";"):
        text = statement.strip()
        direction = _DIRECTION_RE.match(text)
        if direction is None:
            continue
        tail = _LEADING_NET_TYPES_RE.sub("", text[direction.end() :]).strip()
        names = [name.strip() for name in tail.split(",")]
        if "[" in tail or not all(
            name in ports and name not in declared for name in names
        ):
            return None
        declared.update({name: direction[1] for name in names})
    if sorted(declared) != sorted(ports) or "inout" in declared.values():
        return None
    return [_Port(port, declared[port]) for port in ports]


def model_paths(chunk: str) -> list[_ModelPath] | None:
    """Every module path of ``chunk``'s ``specify`` block(s), or ``None``
    when a statement carries a path operator this reader cannot parse."""
    paths: list[_ModelPath] = []
    for block in _VERILOG_SPECIFY_BLOCK_RE.findall(chunk):
        for statement in block.split(";"):
            if not statement.strip():
                continue
            try:
                path = _parse_path(statement.strip())
            except Exception:
                return None
            if isinstance(path, str):
                return None
            if path is not None:
                paths.append(path)
    return paths


def _parse_path(statement: str) -> _ModelPath | str | None:
    """One parsed path, ``"unparseable"`` for a statement with a path
    operator this reader cannot read, or ``None`` for a statement that
    declares none (a ``specparam``, a timing check)."""
    text, condition, ifnone = statement, None, False
    if re.match(r"ifnone\b", text):
        ifnone, text = True, text[len("ifnone") :].lstrip()
    elif re.match(r"if\s*\(", text):
        opening = text.index("(")
        close = _sdf_matching_paren(text, opening)
        condition, text = text[opening + 1 : close].strip(), text[close + 1 :].lstrip()
    if not text.startswith("("):
        return "unparseable" if _VERILOG_PATH_ARROW_RE.search(text) else None
    body_end = _sdf_matching_paren(text, 0)
    body, rest = text[1:body_end], text[body_end + 1 :].strip()
    arrow = _VERILOG_PATH_ARROW_RE.search(body)
    if arrow is None or arrow[0] not in ("=>", "+=>", "-=>"):
        return "unparseable" if _VERILOG_PATH_ARROW_RE.search(text) else None
    left, right = body[: arrow.start()].strip(), body[arrow.end() :].strip()
    edge = _VERILOG_PATH_EDGE_RE.match(left)
    if edge is not None:
        left = left[edge.end() :].strip()
    delay = rest[1:].strip() if rest.startswith("=") else None
    return _ModelPath(
        condition, ifnone, edge is not None, _terminal(left), _terminal(right), delay
    )


def _terminal(text: str) -> str | None:
    """A single simple identifier -- the only path terminal the wrapper
    carries; a bit-select, a concatenation or a polarity suffix is ``None``."""
    return text if _VERILOG_SIMPLE_IDENT_RE.fullmatch(text) else None


def zero_delay(delay: str | None) -> bool:
    """Whether a model path's delay is a numeric zero: one literal, or a
    parenthesized list of literals or literal ``min:typ:max`` triples, every
    one zero. Anything else -- ``None``, a ``specparam``, a nonzero value --
    is not: the inner instance would add it to the wrapper's own delay."""
    if delay is None:
        return False
    value = delay.strip()
    members = (
        [member.strip() for member in value[1:-1].split(",")]
        if value.startswith("(") and value.endswith(")")
        else [value]
    )
    return all(members) and all(
        len(parts := member.split(":")) in (1, 3)
        and all(_number(part) == 0 for part in parts)
        for member in members
    )


def _number(text: str) -> Decimal | None:
    if not _DELAY_NUMBER_RE.fullmatch(text.strip()):
        return None
    try:
        return Decimal(text.strip())
    except InvalidOperation:
        return None


# -- conditions ---------------------------------------------------------------


class _ConditionParser:
    """A recursive-descent reader of :data:`_TOKEN_RE` words in Verilog's
    precedence order, ``||`` loosest and the unary ``~``/``!`` tightest."""

    def __init__(self, text: str, inputs: set[str]) -> None:
        self.words: list[str] = []
        self.position = 0
        self.inputs = inputs
        end = 0
        for match in _TOKEN_RE.finditer(text):
            # ``finditer`` skips what it cannot match: any skipped text is
            # a character outside the grammar.
            if text[end : match.start()].strip():
                break
            self.words.append(match["name"] or match["literal"] or match["op"])
            end = match.end()
        if not self.words or text[end:].strip():
            raise _ConditionError(text)

    def parse(self) -> tuple:
        tree = self._binary(("||",), lambda: self._binary(("&&",), self._bitwise_or))
        if self.position != len(self.words):
            raise _ConditionError(" ".join(self.words))
        return tree

    def _peek(self) -> str | None:
        return self.words[self.position] if self.position < len(self.words) else None

    def _binary(self, operators: tuple[str, ...], operand) -> tuple:
        node = operand()
        while (operator := self._peek()) in operators:
            self.position += 1
            node = (_OPERATORS[operator], node, operand())
        return node

    def _bitwise_or(self) -> tuple:
        return self._binary(
            ("|",),
            lambda: self._binary(("^",), lambda: self._binary(("&",), self._equality)),
        )

    def _equality(self) -> tuple:
        node = self._primary()
        if (operator := self._peek()) in _EQUALITIES:
            self.position += 1
            node = (operator, node, self._primary())
        return node

    def _primary(self) -> tuple:
        token = self._peek()
        self.position += 1
        if token == "(":
            node = self._binary(
                ("||",), lambda: self._binary(("&&",), self._bitwise_or)
            )
            if self._peek() != ")":
                raise _ConditionError(" ".join(self.words))
            self.position += 1
            return node
        if token in ("~", "!"):
            return ("not", self._primary())
        if token is None or token in _OPERATORS or token in _EQUALITIES or token == ")":
            raise _ConditionError(" ".join(self.words))
        if match := re.fullmatch(r"\d*'[bB]([01])|([01])", token):
            return ("lit", int(match[1] or match[2]))
        if token not in self.inputs:
            raise _ConditionError(" ".join(self.words))
        return ("sig", token)


def parse_condition(text: str, inputs: set[str]) -> tuple:
    """The canonical AST of the condition ``text``, every signal a member of
    ``inputs``; raises :class:`_ConditionError` otherwise. The AST is nested
    tuples: ``("lit", 0|1)``, ``("sig", name)``, ``("not", x)``,
    ``("and"|"or"|"xor", left, right)`` and ``(<equality>, left, right)``."""
    return _ConditionParser(text, inputs).parse()


#: The four states of a scalar; ``_X`` and ``_Z`` are both unknown.
_X, _Z = 2, 3


def _evaluate(tree: tuple, values: dict[str, int]) -> int:
    """The four-state value of ``tree``, as Verilog computes it."""
    kind = tree[0]
    if kind == "lit":
        return tree[1]
    if kind == "sig":
        return values[tree[1]]
    if kind == "not":
        value = _evaluate(tree[1], values)
        return 1 - value if value < _X else _X
    left, right = _evaluate(tree[1], values), _evaluate(tree[2], values)
    if kind in ("===", "!=="):
        return int((left == right) == (kind == "==="))
    if kind == "and" and 0 in (left, right):
        return 0
    if kind == "or" and 1 in (left, right):
        return 1
    if left >= _X or right >= _X:
        return _X
    if kind in ("==", "!="):
        return int((left == right) == (kind == "=="))
    return {"and": left & right, "or": left | right, "xor": left ^ right}[kind]


def _signals(tree: tuple) -> set[str]:
    if tree[0] == "sig":
        return {tree[1]}
    if tree[0] == "lit":
        return set()
    if tree[0] == "not":
        return _signals(tree[1])
    return _signals(tree[1]) | _signals(tree[2])


@lru_cache(maxsize=1024)
def _table(tree: tuple, names: tuple[str, ...]) -> bytes:
    """``tree``'s value under every four-state assignment of ``names``, ``x``
    and ``z`` merged. Cached: each condition of an arc is compared with every
    other, and each instance of a cell repeats the comparisons."""
    return bytes(
        min(_evaluate(tree, dict(zip(names, states, strict=True))), _X)
        for states in product((0, 1, _X, _Z), repeat=len(names))
    )


def equivalent(left: tuple, right: tuple) -> bool:
    """Whether two canonical conditions agree on every four-state assignment
    of the signals either names (and name no more than
    :data:`_MAX_CONDITION_SIGNALS` between them). An ``x`` result and a ``z``
    result are the same unknown."""
    names = tuple(sorted(_signals(left) | _signals(right)))
    if len(names) > _MAX_CONDITION_SIGNALS:
        return False
    return _table(left, names) == _table(right, names)


def render(tree: tuple) -> str:
    """The Verilog spelling of a canonical condition: ``1'b1``/``1'b0``, a
    signal, ``~x``, and a parenthesized ``(l & r)``."""
    kind = tree[0]
    if kind == "lit":
        return f"1'b{tree[1]}"
    if kind == "sig":
        return tree[1]
    if kind == "not":
        operand = render(tree[1])
        return f"~{operand}" if tree[1][0] in ("sig", "lit") else f"~({operand})"
    operator = _SPELLING.get(kind, kind)
    return f"({render(tree[1])} {operator} {render(tree[2])})"


def is_flat_module(chunk: str) -> bool:
    """Whether the comment-stripped module ``chunk`` declares no block or
    procedural construct, so every instance in it is a direct module item."""
    return _BLOCK_WORD_RE.search(chunk) is None
