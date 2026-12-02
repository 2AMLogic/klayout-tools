"""``assign``/concatenation/net-width parsing and alias resolution for
gate-level Verilog -- the middle leaf of the parser split out of
:mod:`verilog_netlist` (issue #8577). Depends only on
:mod:`._verilog_netlist_expr` and :mod:`._verilog_text`; see
:mod:`verilog_netlist`'s module docstring for the grammar (issues #2021,
#2372, #2657, #2941, #4117, #7822).
"""

from __future__ import annotations

import re

from ._verilog_netlist_expr import (
    _CONST_NET_NAMES,
    _ESCAPED_IDENT_RE,
    _IDENT_RE,
    _IGNORED_DECL_KEYWORDS,
    _RANGE_SELECT_RE,
    VerilogNetlistError,
    _expand_range,
    _parse_connection_expr,
    _range_slice_bits,
    _sized_constant_bits,
    _split_concatenation,
    _unescape,
)
from ._verilog_text import split_top_level as _split_top_level


def _port_aliases(ports: list[str], aliases: dict[str, str]) -> dict[str, str]:
    """``{<port>: <canonical net>}`` for every ``port`` whose value comes
    purely from a (possibly chained) ``assign`` -- issue #2021.

    Mirrors :func:`_resolve_alias`'s own chain-following (so a multi-hop
    ``assign c = b; assign b = a;`` collapses ``c``/``b`` onto ``a`` exactly
    as instance connections already do), but is applied to the module's
    *declared port list* instead: :func:`convert_gate_level_verilog` (see
    its own docstring) never resolves a header port name the way it resolves
    an instance's connection expression, so a port whose only Verilog-level
    connection is an ``assign`` is emitted as a ``.SUBCKT`` pin with nothing
    inside the body ever referencing it -- an isolated, disconnected net
    once read back by ``NetlistSpiceReader``. That is invisible here (this
    function only inspects the parsed Verilog); it is
    ``klayout_tools.lvs._apply_gate_level_port_aliases`` that turns this
    mapping into an actual fix, joining the alias port's net onto its
    canonical target's net in the real ``kdb.Netlist`` object
    ``NetlistSpiceReader`` builds, *after* this module's own text-only
    conversion.

    Only a ``port`` whose canonical target differs from itself is included
    (the common case -- most ports have no ``assign`` at all -- returns an
    empty mapping). The canonical target may itself be another declared
    port (the issue's own headline case, e.g. ``assign dbg_uart_byte[i] =
    rx_byte[i];``, two port names for one electrical node) or a purely
    internal net an instance connects to (the identical mechanical bug, one
    layer simpler: a port renamed via ``assign`` rather than two ports tied
    together) -- both are handled identically, since the fix's job either
    way is "make this port's net the same object as whatever it was really
    wired to."
    """
    result: dict[str, str] = {}
    for port in ports:
        canonical = _resolve_alias(port, aliases)
        if canonical != port:
            result[port] = canonical
    return result


_ASSIGN_RE = re.compile(r"^assign\s+(?P<lhs>.+?)\s*=\s*(?P<rhs>[^=]+)$", re.S)

#: An ``assign`` whose right-hand side is a brace-delimited expression --
#: routed to :func:`_expand_concat_assign` (issue #2372) instead of the
#: plain-alias path. The left-hand side is re-validated there.
_CONCAT_ASSIGN_RE = re.compile(
    r"^assign\s+(?P<lhs>[^=]+?)\s*=\s*(?P<rhs>\{.*\})$", re.S
)

#: A Verilog declaration of internal nets (``wire``/``reg``/...), with an
#: optional ``signed`` qualifier and ``[msb:lsb]`` range -- read only to
#: learn each net's bit list for concatenation expansion (issue #2372).
_NET_DECL_RE = re.compile(
    r"^(?:" + "|".join(_IGNORED_DECL_KEYWORDS) + r")\b\s*"
    r"(?:signed\b\s*)?"
    r"(?:\[\s*(?P<msb>-?\d+)\s*:\s*(?P<lsb>-?\d+)\s*\]\s*)?"
    r"(?P<names>.*)$",
    re.S,
)


def _record_net_declaration_widths(
    statement: str, net_widths: dict[str, list[str]]
) -> None:
    """Record the bit list of every net a ``wire``/``reg``/... declaration
    names (issue #2372). Deliberately permissive -- these declarations were
    ignored outright before, and still carry no SPICE-level meaning -- so an
    entry this does not understand is simply skipped rather than raised on;
    a concatenation that later needs an unrecorded net's width fails loudly
    in :func:`_expand_concat_assign` instead."""
    match = _NET_DECL_RE.match(statement.strip())
    if match is None:
        return
    for raw in _split_top_level(match.group("names")):
        if not _IDENT_RE.fullmatch(raw) and not _ESCAPED_IDENT_RE.fullmatch(raw):
            continue
        name = _unescape(raw)
        if match.group("msb") is not None:
            net_widths[name] = _expand_range(
                name, int(match.group("msb")), int(match.group("lsb"))
            )
        else:
            net_widths.setdefault(name, [name])


def _unsupported_assign(statement: str, reason: str = "") -> VerilogNetlistError:
    message = (
        "only a plain 'assign <net> = <net>;' alias or a plain concatenation "
        "'assign <net> = { <net>, ... };' is supported, found: "
        f"{statement.strip()[:80]!r}"
    )
    if reason:
        message += f" -- {reason}"
    return VerilogNetlistError(message)


def _concat_operand_bits(
    statement: str, operand: str, net_widths: dict[str, list[str]]
) -> list[str]:
    """Resolve a plain assign operand into declared MSB-first bits."""
    operand = operand.strip()
    if "{" in operand or "}" in operand:
        raise _unsupported_assign(
            statement,
            f"operand {operand!r} is a replication or nested concatenation, "
            "which is not supported",
        )
    if "'" in operand or re.fullmatch(r"\d+", operand):
        raise _unsupported_assign(
            statement,
            f"operand {operand!r} is a literal constant, which is not "
            "supported inside a concatenation",
        )
    if _RANGE_SELECT_RE.match(operand):
        raise _unsupported_assign(
            statement,
            f"operand {operand!r} is a multi-bit part-select, which is not "
            "supported inside a concatenation",
        )
    try:
        net = _parse_connection_expr(operand)
    except VerilogNetlistError as exc:
        raise _unsupported_assign(statement, str(exc)) from exc
    if net in net_widths:
        return list(net_widths[net])
    if net.endswith("]"):
        # A single-index bit-select (`bus[3]`, `\bus [3]`): one bit by
        # construction, whatever the base's declared width.
        return [net]
    raise _unsupported_assign(
        statement,
        f"operand {operand!r} has no 'wire'/'input'/'output'/'inout' "
        "declaration in this module, so its bit width is unknown",
    )


_REPLICATION_RE = re.compile(r"^(?P<count>\d+)\s*(?P<body>\{.*\})$", re.S)


def _flatten_concat(
    statement: str, expr: str, net_widths: dict[str, list[str]]
) -> list[str]:
    """Flatten a brace-delimited concatenation ``{ ... }`` to its MSB-first
    single-bit list (issue #4117). An element is a nested concatenation
    (``{a, b}``), a replication with a literal positive integer count
    (``2{a}`` / ``2{a, b}``), a fixed part-select of a declared bus
    (``a[7:0]``, issue #7822), or a plain operand resolved by
    :func:`_concat_operand_bits`, whose brace rejection backstops malformed
    input."""
    elements = _split_concatenation(expr)
    if elements is None:
        raise _unsupported_assign(statement, f"unbalanced braces in {expr!r}")
    if not elements:
        raise _unsupported_assign(statement, "the concatenation is empty")
    bits: list[str] = []
    for element in elements:
        replication = _REPLICATION_RE.match(element)
        if replication is not None:
            count = int(replication.group("count"))
            if count < 1:
                raise _unsupported_assign(
                    statement,
                    f"replication count in {element!r} must be a positive integer",
                )
            body = replication.group("body")
            if _split_concatenation(body) is None:
                raise _unsupported_assign(
                    statement, f"unbalanced braces in {element!r}"
                )
            bits.extend(_flatten_concat(statement, body, net_widths) * count)
        elif element.startswith("{"):
            bits.extend(_flatten_concat(statement, element, net_widths))
        else:
            stripped = element.strip()
            try:
                sliced = _range_slice_bits(stripped, net_widths)
            except VerilogNetlistError as exc:
                raise _unsupported_assign(statement, str(exc)) from exc
            if sliced is not None:
                bits.extend(sliced)
            else:
                bits.extend(_concat_operand_bits(statement, stripped, net_widths))
    return bits


def _expand_concat_assign(
    statement: str,
    lhs: str,
    rhs: str,
    aliases: dict[str, str],
    net_widths: dict[str, list[str]],
) -> None:
    """Expand ``assign <lhs> = { <op>, <op>, ... };`` into one per-bit
    alias ``<lhs bit> -> <operand bit>`` (issue #2372) -- Yosys's routine
    rendering of a bit-for-bit vector alias or tie-off padding.

    Verilog concatenation is MSB-first: the first operand supplies the
    most-significant bits. Both sides are expanded to MSB-first bit lists
    from the module's own declarations and zipped. Operands may be plain
    nets, single-index bit-selects, fixed part-selects of a declared bus
    (``a[7:4]``, in its declared direction -- issue #7822), nested
    concatenations and replications
    with a literal positive count (``{N{x}}``, issue #4117); literals
    (``1'b0``) are rejected with the
    same "only a plain ... is supported" error as any other unsupported
    ``assign``, as is a width mismatch between the two sides (Verilog would
    silently zero-extend or truncate; a sign-off converter must not).
    """
    if "{" in lhs or "}" in lhs:
        raise _unsupported_assign(
            statement,
            "a concatenation on the left-hand side is not supported",
        )
    lhs_bits = _concat_operand_bits(statement, lhs, net_widths)
    rhs_bits = _flatten_concat(statement, rhs.strip(), net_widths)
    if len(lhs_bits) != len(rhs_bits):
        raise _unsupported_assign(
            statement,
            f"left-hand side is {len(lhs_bits)} bit(s) wide but the "
            f"concatenation is {len(rhs_bits)} bit(s) wide",
        )
    for lhs_bit, rhs_bit in zip(lhs_bits, rhs_bits, strict=True):
        aliases[lhs_bit] = rhs_bit


def _parse_assign_statement(
    statement: str,
    aliases: dict[str, str],
    net_widths: dict[str, list[str]] | None = None,
) -> None:
    concat = _CONCAT_ASSIGN_RE.match(statement.strip())
    if concat is not None:
        _expand_concat_assign(
            statement,
            concat.group("lhs"),
            concat.group("rhs"),
            aliases,
            net_widths or {},
        )
        return
    match = _ASSIGN_RE.match(statement.strip())
    if match is None:
        raise _unsupported_assign(statement)
    widths = net_widths or {}
    lhs_bits = _assign_side_bits(statement, match.group("lhs"), widths, rhs=False)
    rhs_bits = _assign_side_bits(statement, match.group("rhs"), widths, rhs=True)
    # A whole-bus alias (`assign dout = _05_;`, Yosys's routine rendering of
    # a bus output), a part-select alias, or a sized-constant tie-off: alias
    # bit for bit, so a per-bit consumer -- a bit-expanded port, or a
    # whole-bus macro connection (issue #2657) -- resolves through it.
    if len(lhs_bits) != len(rhs_bits):
        raise _unsupported_assign(
            statement,
            f"left-hand side is {len(lhs_bits)} bit(s) wide but the "
            f"right-hand side is {len(rhs_bits)} bit(s) wide",
        )
    for lhs_bit, rhs_bit in zip(lhs_bits, rhs_bits, strict=True):
        aliases[lhs_bit] = rhs_bit


def _assign_side_bits(
    statement: str,
    expr: str,
    net_widths: dict[str, list[str]],
    *,
    rhs: bool,
) -> list[str]:
    """Resolve one side of a non-concatenation-RHS ``assign`` to its
    MSB-first per-bit net list (issue #2941): a plain net or declared bus, a
    single-index bit-select, a multi-bit part-select (`bus[15:8]`), and --
    on the right-hand side only -- a sized constant of any base (`8'h00`,
    `1'h0`). A left-hand-side concatenation of plain nets/bit-selects
    (`{ w[7], w[4] }`) is expanded operand by operand."""
    expr = expr.strip()
    operands = _split_concatenation(expr)
    if operands is not None:
        if rhs:
            raise _unsupported_assign(statement, "unsupported concatenation")
        if not operands:
            raise _unsupported_assign(statement, "the concatenation is empty")
        bits: list[str] = []
        for operand in operands:
            bits.extend(_concat_operand_bits(statement, operand, net_widths))
        return bits
    try:
        if rhs:
            constant = _sized_constant_bits(expr)
            if constant is not None:
                return constant
        sliced = _range_slice_bits(expr, net_widths)
        if sliced is not None:
            return sliced
        net = _parse_connection_expr(expr)
    except VerilogNetlistError as exc:
        raise _unsupported_assign(statement, str(exc)) from exc
    if not rhs and net in _CONST_NET_NAMES.values():
        raise _unsupported_assign(
            statement, f"{expr!r} is a constant and cannot be assigned to"
        )
    return list(net_widths.get(net, [net]))


def _resolve_alias(net: str, aliases: dict[str, str]) -> str:
    seen: set[str] = set()
    while net in aliases and net not in seen:
        seen.add(net)
        net = aliases[net]
    return net
