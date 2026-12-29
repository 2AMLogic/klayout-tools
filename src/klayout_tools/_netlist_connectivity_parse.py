"""A tolerant structural read of a Verilog netlist for the open-input scan
(issue #11674): module headers, port and net declarations, continuous
assignments, instance connections and gate primitives, recorded per module
as what each net reads, drives and declares. Deliberately narrower than a
grammar -- behavioural code, parameters, ``specify`` blocks and generate
scaffolding are stepped over, and a statement no recogniser fits is left
alone rather than guessed at, so nothing here raises on netlist text.
See :mod:`netlist_connectivity_scan` for what is then reported.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

from ._netlist_connectivity_lex import (
    NetRef,
    _expr_refs,
    _int_range,
    _is_attribute,
    _is_name,
    _skip_attribute,
    _skip_matched,
    _split_top_level,
    _Tok,
    _tokenize,
    _top_level_end,
)

_DIRECTIONS = frozenset({"input", "output", "inout"})
_SUPPLY_NETS = frozenset({"supply0", "supply1"})
#: Keywords that may follow a port direction or introduce a net/variable
#: declaration and carry no direction of their own (the subset a structural
#: netlist contains; a type this list lacks is stepped over harmlessly).
_DECLARATION_MODIFIERS = frozenset(
    {
        "wire",
        "reg",
        "logic",
        "var",
        "bit",
        "tri",
        "tri0",
        "tri1",
        "wand",
        "wor",
        "signed",
        "unsigned",
        "integer",
    }
)
_NET_DECLARATIONS = _SUPPLY_NETS | (_DECLARATION_MODIFIERS - {"signed", "unsigned"})
#: Statement keywords of a structural netlist's scaffolding (``generate``
#: blocks and their controls) that carry no connection and are stepped over.
_STRUCTURAL_KEYWORDS = frozenset(
    {
        "generate",
        "endgenerate",
        "if",
        "else",
        "for",
        "case",
        "casex",
        "casez",
        "endcase",
        "default",
    }
)
#: The keywords opening and closing a procedural block, each of which may be
#: followed by ``: label``; the label is a name, never an instance, so it is
#: stepped over with its block keyword.
_BLOCK_OPENERS = ("begin", "fork")
_BLOCK_CLOSERS = ("end", "join", "join_any", "join_none")
_BLOCK_LABEL_KEYWORDS = frozenset(_BLOCK_OPENERS + _BLOCK_CLOSERS)
_BEHAVIOURAL_KEYWORDS = frozenset(
    {"always", "always_ff", "always_comb", "always_latch"}
)
#: Statements that drive nets from a process, and the keyword that closes
#: each: a module carrying one has drivers this scan cannot see.
_PROCESS_KEYWORDS = _BEHAVIOURAL_KEYWORDS | {"initial", "final"}
_PROCESS_BLOCK_END = {"function": "endfunction", "task": "endtask"}
_SKIPPED_TO_SEMICOLON = frozenset(
    {"parameter", "localparam", "specparam", "genvar", "defparam", "event", "typedef"}
)
_SKIPPED_BLOCK_END = {"specify": "endspecify", "table": "endtable"}
#: The Verilog gate primitives: a first positional connection that is the
#: output and later ones that are inputs (their pin roles are the scan's
#: gate table).
_GATE_PRIMITIVES = frozenset(
    {
        "and",
        "or",
        "nand",
        "nor",
        "xor",
        "xnor",
        "buf",
        "not",
        "bufif0",
        "bufif1",
        "notif0",
        "notif1",
    }
)
#: Primitives whose connections are bidirectional or a pull: neither side is
#: a driver or a load to this scan, so every net they touch is left alone.
_OPAQUE_PRIMITIVES = frozenset(
    {
        "tran",
        "tranif0",
        "tranif1",
        "rtran",
        "rtranif0",
        "rtranif1",
        "pullup",
        "pulldown",
    }
)

#: Keywords that carry no connection and are stepped over token by token.
_STEPPED_OVER = _STRUCTURAL_KEYWORDS | _DECLARATION_MODIFIERS
_PRIMITIVES = _GATE_PRIMITIVES | _OPAQUE_PRIMITIVES

# None denotes a scalar. An empty tuple denotes a range with unresolved bounds.
_Bounds = tuple[int, int] | tuple[()] | None


@dataclass
class _Instance:
    cell: str
    name: str
    line: int
    #: ``{port: nets}`` of each named connection; a constant-only
    #: connection (``.A(1'b0)``) is an empty list, as distinct from an
    #: empty one (``.A()``), which :attr:`empty` records by port.
    named: dict[str, list[NetRef]] = field(default_factory=dict)
    empty: set[str] = field(default_factory=set)
    positional: list[list[NetRef]] = field(default_factory=list)
    wildcard: bool = False


@dataclass
class _Module:
    name: str
    line: int
    directions: dict[str, str] = field(default_factory=dict)
    declared: dict[str, _Bounds] = field(default_factory=dict)
    signed: set[str] = field(default_factory=set)
    port_order: list[str] = field(default_factory=list)
    instances: list[_Instance] = field(default_factory=list)
    assignments: list[tuple[Sequence[_Tok], Sequence[_Tok]]] = field(
        default_factory=list
    )
    driven: set[NetRef] = field(default_factory=set)
    read: dict[NetRef, int] = field(default_factory=dict)
    uncertain: set[str] = field(default_factory=set)
    behavioural: bool = False

    def drive(self, refs: Iterable[NetRef]) -> None:
        self.driven.update(refs)

    def load(self, refs: Iterable[NetRef], line: int) -> None:
        for ref in refs:
            self.read.setdefault(ref, line)

    def assign(self, lhs: Sequence[_Tok], rhs: Sequence[_Tok]) -> None:
        self.drive(_expr_refs(lhs))
        self.assignments.append((lhs, rhs))

    def declare(
        self,
        keyword: str,
        direction: str | None,
        name: str,
        rng: _Bounds,
        signed: bool,
    ) -> None:
        if signed:
            self.signed.add(name)
        if direction is not None:
            self.directions[name] = direction
            self.declared[name] = rng
            if direction != "output":
                self.driven.add((name, None))
            return
        self.declared.setdefault(name, rng)
        if keyword in _SUPPLY_NETS:
            self.driven.add((name, None))

    def header_ports(self, tokens: Sequence[_Tok]) -> None:
        """Record the header port list in order, with the directions of an
        ANSI-style list (where a port without its own direction keyword
        inherits the previous one's)."""
        direction: str | None = None
        rng: _Bounds = None
        signed = False
        for item in _split_top_level(tokens):
            k = 0
            if item[k].kind == "ident" and item[k].value in _DIRECTIONS:
                direction = item[k].value
                rng = None
                signed = False
                k += 1
            while (
                k < len(item)
                and item[k].kind == "ident"
                and item[k].value in _DECLARATION_MODIFIERS
            ):
                signed |= item[k].value == "signed"
                k += 1
            if k < len(item) and item[k].value == "[":
                j = _skip_matched(item, k, "[")
                rng = _int_range(item[k + 1 : j - 1]) or ()
                k = j
            if k >= len(item) or not _is_name(item[k]):
                continue
            self.port_order.append(item[k].value)
            if direction is not None:
                self.declare("wire", direction, item[k].value, rng, signed)


def _declaration(module: _Module, tokens: Sequence[_Tok], i: int) -> int:
    """One port direction or net declaration statement: ``input a, b;``,
    ``output reg [3:0] q;``, ``wire [7:0] w = expr;`` (a net initializer is
    a continuous assignment)."""
    keyword = tokens[i].value
    i += 1
    direction = keyword if keyword in _DIRECTIONS else None
    pending: _Bounds = () if keyword == "integer" else None
    signed = False
    while i < len(tokens):
        tok = tokens[i]
        if tok.value == ";":
            return i + 1
        if tok.kind == "ident" and tok.value in _DECLARATION_MODIFIERS:
            signed |= tok.value == "signed"
            i += 1
        elif tok.value == "(":
            i = _skip_matched(tokens, i, "(")
        elif tok.value == "[":
            j = _skip_matched(tokens, i, "[")
            pending = _int_range(tokens[i + 1 : j - 1]) or ()
            i = j
        elif _is_name(tok):
            name = tok.value
            i += 1
            rng = pending
            if i < len(tokens) and tokens[i].value == "[":
                j = _skip_matched(tokens, i, "[")
                rng = _int_range(tokens[i + 1 : j - 1]) or ()
                i = j
            module.declare(keyword, direction, name, rng, signed)
            if i < len(tokens) and tokens[i].value == "=":
                j = _top_level_end(tokens, i + 1, {";", ","})
                module.assign([tok], tokens[i + 1 : j])
                i = j
        else:
            i += 1
    return i


def _assign(module: _Module, tokens: Sequence[_Tok], i: int) -> int:
    """One ``assign`` statement, each of its comma-separated ``lhs = rhs``
    items recorded separately so only a live target loads its sources."""
    i += 1
    end = _top_level_end(tokens, i, {";"})
    for item in _split_top_level(tokens[i:end]):
        for k, tok in enumerate(item):
            if tok.value == "=" and k > 0:
                module.assign(item[:k], item[k + 1 :])
                break
    return min(end + 1, len(tokens))


def _connections(
    tokens: Sequence[_Tok],
) -> tuple[dict[str, list[NetRef]], set[str], list[list[NetRef]], bool]:
    """An instance's connection list as ``(named, empty, positional,
    wildcard)``: ``named`` is ``{port: nets}``, ``empty`` the ports written
    ``.PORT()`` with nothing between the parentheses, and the SystemVerilog
    shorthand ``.port`` connects the same-named net."""
    named: dict[str, list[NetRef]] = {}
    empty: set[str] = set()
    positional: list[list[NetRef]] = []
    wildcard = False
    for item in _split_top_level(tokens, keep_empty=True):
        if not item:
            positional.append([])
            continue
        if item[0].value != ".":
            positional.append(_expr_refs(item))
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
        if k < len(item) and item[k].value == "(":
            refs = _expr_refs(item[k + 1 : -1])
            if not refs and k + 1 == len(item) - 1:
                empty.add(port)
        else:
            refs = [(port, None)]
        named[port] = refs
    return named, empty, positional, wildcard


def _instance(module: _Module, tokens: Sequence[_Tok], i: int) -> int:
    """One instantiation statement, ``cell #(params) name [range] ( ... )
    [ , name ( ... ) ] ;``, every instance recorded. A statement that is not
    one (its second token is not an instance name) is left for the next
    statement to interpret."""
    cell = tokens[i].value
    i += 1
    n = len(tokens)
    if i + 1 < n and tokens[i].value == "#" and tokens[i + 1].value == "(":
        i = _skip_matched(tokens, i + 1, "(")
    while i < n and _is_name(tokens[i]):
        line, name = tokens[i].line, tokens[i].value
        i += 1
        if i < n and tokens[i].value == "[":
            i = _skip_matched(tokens, i, "[")
        if i >= n or tokens[i].value != "(":
            return i
        j = _skip_matched(tokens, i, "(")
        named, empty, positional, wildcard = _connections(tokens[i + 1 : j - 1])
        module.instances.append(
            _Instance(cell, name, line, named, empty, positional, wildcard)
        )
        i = j
        if i < n and tokens[i].value == ",":
            i += 1
            continue
        break
    if i < n and tokens[i].value == ";":
        i += 1
    return i


def _primitive(module: _Module, tokens: Sequence[_Tok], i: int) -> int:
    """One gate primitive, ``and (y, a, b);`` -- an instance with positional
    connections only -- or an opaque one, whose nets are left alone."""
    keyword = tokens[i].value
    i += 1
    if i < len(tokens) and tokens[i].value == "#":
        i += 1
    if i >= len(tokens) or tokens[i].value != "(":
        return i
    j = _skip_matched(tokens, i, "(")
    connections = [_expr_refs(item) for item in _split_top_level(tokens[i + 1 : j - 1])]
    if keyword in _GATE_PRIMITIVES:
        module.instances.append(
            _Instance(keyword, "", tokens[i].line, positional=connections)
        )
    else:
        for refs in connections:
            module.uncertain.update(base for base, _ in refs)
    return j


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


def _skip_non_structural(module: _Module, tokens: Sequence[_Tok], i: int) -> int | None:
    """The index after the statement at ``tokens[i]`` when it is one this
    scan steps over -- a block label, a process, a parameter, a ``specify``
    block, a gate primitive or scaffolding -- else ``None``."""
    value = tokens[i].value
    if value in _BLOCK_LABEL_KEYWORDS:
        return _skip_label(tokens, i + 1)
    if value in _PROCESS_KEYWORDS or value in _PROCESS_BLOCK_END:
        module.behavioural = True
        if value in _PROCESS_BLOCK_END:
            return _skip_to_keyword(tokens, i, _PROCESS_BLOCK_END[value])
        return _skip_statement(tokens, i, blocks=True)
    if value in _SKIPPED_TO_SEMICOLON:
        return _skip_statement(tokens, i)
    if value in _SKIPPED_BLOCK_END:
        return _skip_to_keyword(tokens, i, _SKIPPED_BLOCK_END[value])
    if value in _PRIMITIVES:
        return _primitive(module, tokens, i)
    if value in _STEPPED_OVER:
        return i + 1
    return None


def _scan_body(module: _Module, tokens: Sequence[_Tok]) -> None:
    """Walk a module body, recording every declaration, assignment and
    instance, and stepping over everything else without guessing."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.value == "(" and _is_attribute(tokens, i):
            i = _skip_attribute(tokens, i)
        elif tok.kind == "escaped":
            i = _instance(module, tokens, i)
        elif tok.kind != "ident":
            i += 1
        elif tok.value in _DIRECTIONS or tok.value in _NET_DECLARATIONS:
            i = _declaration(module, tokens, i)
        elif tok.value == "assign":
            i = _assign(module, tokens, i)
        else:
            skipped = _skip_non_structural(module, tokens, i)
            i = skipped if skipped is not None else _instance(module, tokens, i)


def _split_modules(tokens: Sequence[_Tok]) -> Iterator[tuple[_Module, Sequence[_Tok]]]:
    """``(module, body tokens)`` per ``module`` ... ``endmodule`` block, the
    header (parameter block and port list) consumed into the module."""
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.kind != "ident" or tok.value != "module":
            i += 1
            continue
        j = i + 1
        name, line = "", tok.line
        if j < n and _is_name(tokens[j]):
            name, line = tokens[j].value, tokens[j].line
            j += 1
        if j + 1 < n and tokens[j].value == "#" and tokens[j + 1].value == "(":
            j = _skip_matched(tokens, j + 1, "(")
        header: Sequence[_Tok] = ()
        if j < n and tokens[j].value == "(":
            k = _skip_matched(tokens, j, "(")
            header = tokens[j + 1 : k - 1]
            j = k
        while j < n and tokens[j].value != ";":
            j += 1
        j += 1
        end = j
        while end < n and not (
            tokens[end].kind == "ident" and tokens[end].value == "endmodule"
        ):
            end += 1
        module = _Module(name, line)
        module.header_ports(header)
        yield module, tokens[j:end]
        i = end + 1


def parse_modules(netlist_text: str) -> dict[str, _Module]:
    """Every module definition, scanned, in file order -- the first
    definition wins a duplicate name. Text with no ``module`` keyword
    yields nothing."""
    modules: dict[str, _Module] = {}
    tokens = _tokenize(netlist_text)
    for module, body in _split_modules(tokens):
        if module.name not in modules:
            _scan_body(module, body)
            modules[module.name] = module
    return modules


__all__ = ["parse_modules"]
