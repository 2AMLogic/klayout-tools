"""Expression, identifier, constant and range parsing for gate-level Verilog
-- the bottom leaf of the parser split out of :mod:`verilog_netlist` (issue
#8577; the size ratchet, issue #4815). Depends only on :mod:`._verilog_text`.

Home of :class:`VerilogNetlistError` and the :class:`ParsedVerilogModule` /
:class:`ParsedVerilogInstance` shapes every parsed module is returned as, so
each sibling leaf (:mod:`._verilog_netlist_assign`,
:mod:`._verilog_netlist_parse`) and the typed consumers share one error
class and one set of dict shapes. See :mod:`verilog_netlist`'s module
docstring for the supported grammar this leaf implements the scalar core of.
"""

from __future__ import annotations

import re
from typing import TypedDict

from ._verilog_text import split_top_level as _split_top_level

#: Plain identifier spelling, optionally escaped to guard a keyword.
#: Port declarations also accept full escaped names via _ESCAPED_IDENT_RE.
_IDENT_RE = re.compile(r"\\?[A-Za-z_$][A-Za-z0-9_$]*")

#: A Verilog escaped identifier in its full generality: a leading backslash
#: followed by a run of non-whitespace characters, terminated by whitespace
#: (or the end of the expression). Verilog's escape convention makes *every*
#: printable, non-whitespace character up to that terminator part of the
#: literal name -- including `[`, `]`, `.` and `/`, which synthesis/
#: place-and-route emits when it flattens a `generate`/`genvar` hierarchy
#: into one net name (`\my_array[0].u_inst/_01_`, issue #1371). Such a name
#: is one atomic token and must never be re-parsed for an embedded
#: bit-select: the `[0]` in it is part of the name, not a bus index.
_ESCAPED_IDENT_RE = re.compile(r"\\\S+")

#: A connection expression this module accepts as a plain net reference:
#: a *plain* identifier, optionally followed by a single-index bit-select
#: (`bus[3]`) -- never a range slice (`bus[7:0]`), which is rejected
#: explicitly (see :func:`_parse_connection_expr`). Escaped identifiers
#: never reach these patterns; :func:`_parse_escaped_connection_expr`
#: handles them first, using the select suffixes below for the one shape
#: that *is* a select on an escaped base (`\bus [3]`, whitespace-separated).
_BIT_SELECT_RE = re.compile(
    r"^(?P<base>[A-Za-z_$][A-Za-z0-9_$]*)\s*\[(?P<index>[^\]:]+)\]$"
)
_RANGE_SELECT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*\[[^\]]*:[^\]]*\]$")
_INDEX_SUFFIX_RE = re.compile(r"^\[(?P<index>[^\]:]+)\]$")
_RANGE_SUFFIX_RE = re.compile(r"^\[[^\]]*:[^\]]*\]$")

#: A `<width>'b<bits>` constant, e.g. `1'b0`/`1'b1` -- the only constant
#: shape this module recognises (see the module docstring's "no power/
#: ground" note: constants are otherwise vanishingly rare in a routed,
#: technology-mapped netlist, since tie cells normally carry constants
#: instead).
_CONST_RE = re.compile(r"^\d*'[bB]([01])$")

#: A sized Verilog constant of any base -- `8'h00`, `16'hffff`, `4'b1010`,
#: `3'd5`, `1'h0` (issue #2657). Only an instance connection (and an operand
#: of a connection concatenation) reads this; a width above one expands to
#: one `__CONST0__`/`__CONST1__` net per bit, MSB-first. The digit class is
#: deliberately wide (`x`/`z`/`?` included) so an unknown/high-impedance bit
#: is matched here and rejected by name rather than falling through to a
#: vaguer "not a plain net reference" error.
_SIZED_CONST_RE = re.compile(
    r"^(?P<width>\d+)\s*'(?P<signed>[sS])?(?P<base>[bBoOdDhH])\s*"
    r"(?P<digits>[0-9a-fA-FxXzZ?_]+)$"
)
_BASED_CONST_PREFIX_RE = re.compile(r"^\d*\s*'")
_CONST_BASES = {"b": 2, "o": 8, "d": 10, "h": 16}

#: A multi-bit range slice with integer bounds, on a plain base
#: (`bus[7:0]`) or, via :data:`_ESCAPED_RANGE_RE`, on an escaped base
#: written with Verilog's terminating whitespace (`\bus [7:0]`).
_RANGE_SLICE_RE = re.compile(
    r"^(?P<base>[A-Za-z_$][A-Za-z0-9_$]*)\s*"
    r"\[\s*(?P<msb>-?\d+)\s*:\s*(?P<lsb>-?\d+)\s*\]$"
)
_ESCAPED_RANGE_RE = re.compile(
    r"^(?P<base>\\\S+)\s+\[\s*(?P<msb>-?\d+)\s*:\s*(?P<lsb>-?\d+)\s*\]$"
)

#: Net names substituted for a `1'b0`/`1'b1` connection, module-scoped (every
#: constant reference within one module shares the same synthesized net, the
#: same "one tie net feeds many loads" shape a real tie-cell produces).
_CONST_NET_NAMES = {"0": "__CONST0__", "1": "__CONST1__"}

#: Declaration keywords this module recognises but does not need to act on
#: (an internal wire has no SPICE-level counterpart to declare -- a node
#: exists in SPICE wherever it is referenced, never via a separate
#: declaration card).
_IGNORED_DECL_KEYWORDS = ("wire", "reg", "tri", "supply0", "supply1")


class VerilogNetlistError(Exception):
    """Raised when a gate-level Verilog netlist cannot be converted
    correctly and unambiguously to plain-element-shaped SPICE: an
    unsupported construct (positional instance ports, an expression this
    module does not model, a multi-bit connection whose width disagrees
    with the port it drives), a malformed declaration, or a library cell
    instantiated with no resolvable pin order. Always names the offending
    construct/instance -- never a silent best-effort guess that could
    degrade a sign-off comparison invisibly.
    """


class ParsedVerilogInstance(TypedDict):
    """One parsed instance, the plain-dict shape :func:`parse_gate_level_verilog`
    has always returned (``{"cell", "name", "connectionless", "connections"}``):
    a ``dict`` at runtime, typed so a consumer no longer needs ``cast`` or a
    ``# type: ignore`` to read it."""

    cell: str
    name: str
    #: ``True`` for an instance whose connection list is empty (``u();``).
    connectionless: bool
    #: ``{<port>: <net> | [<net>, ...]}`` -- one net for a scalar connection,
    #: or the MSB-first per-bit nets of a multi-bit one (issue #2657).
    connections: dict[str, str | list[str]]


class ParsedVerilogModule(TypedDict):
    """One parsed module, the plain-dict shape :func:`parse_gate_level_verilog`
    has always returned (``{"name", "ports", "instances", "port_aliases"}``)."""

    name: str
    #: Fully bit-expanded boundary pin names, in declared order.
    ports: list[str]
    instances: list[ParsedVerilogInstance]
    #: ``{<port>: <canonical net>}`` for every port driven only by an
    #: ``assign`` (issue #2021); empty for most modules.
    port_aliases: dict[str, str]


def _unescape(identifier: str) -> str:
    """Strip a Verilog escaped identifier's leading backslash. Verilog's own
    escape convention only exists to let a name (still terminated by
    whitespace/a delimiter) contain characters that would otherwise be
    parsed as syntax; the remaining text is used as-is, exactly like every
    real Verilog reader treats it."""
    return identifier[1:] if identifier.startswith("\\") else identifier


def _net_base(name: str) -> str:
    """Encode literal brackets and backslashes before appending any bit index.

    This is also the DEF spelling used by the port-binding audit.
    """
    return name.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _expand_range(base: str, msb: int, lsb: int) -> list[str]:
    step = -1 if msb >= lsb else 1
    return [f"{base}[{bit}]" for bit in range(msb, lsb + step, step)]


def _parse_escaped_connection_expr(expr: str) -> str:
    """Resolve a connection expression that opens with a Verilog escaped
    identifier (`\\...`) to a net name.

    Verilog terminates an escaped identifier at the first whitespace, so the
    whole non-whitespace run after the backslash is one literal net name --
    `[`, `]`, `.` and `/` included (a place-and-route tool writes exactly
    this when it flattens a `generate`/`genvar` hierarchy path into a single
    name, `\\my_array[0].u_inst/_01_`; issue #1371). It is therefore never
    re-parsed against the plain-identifier bit-select grammar, which would
    misread that embedded `[0]` as a bus index and reject the connection.

    A select on an escaped name is written with the terminating whitespace
    made explicit (`\\bus [3]`), so anything left after the escaped token is
    handled here: a single-index select is folded into the same
    `<net>[<index>]` flat name every other net uses. This function resolves
    to *one* net, so a multi-bit range slice is rejected here exactly as it
    is for a plain base name -- which is what an `assign` operand still
    gets. An instance connection never reaches this with a range slice:
    :func:`_resolve_connection` expands `\\bus [7:0]` per bit first (issue
    #2657), the same as `bus[7:0]`, so the escaped and plain paths accept
    the same multi-bit shapes.
    """
    match = _ESCAPED_IDENT_RE.match(expr)
    if match is None:
        # A lone backslash: the escape opened a name and the terminating
        # whitespace arrived immediately, so there is no name at all.
        raise VerilogNetlistError(
            f"connection {expr!r} opens a Verilog escaped identifier that "
            "names nothing -- an escaped name must have at least one "
            "character between its backslash and the terminating whitespace"
        )
    name = _net_base(_unescape(match.group(0)))
    rest = expr[match.end() :].strip()
    if not rest:
        return name
    if _RANGE_SUFFIX_RE.match(rest):
        raise VerilogNetlistError(
            f"connection {expr!r} is a multi-bit range slice -- only a plain "
            "net name or a single-index bit-select ('bus[3]') is supported "
            "for this operand"
        )
    index_match = _INDEX_SUFFIX_RE.match(rest)
    if index_match:
        return f"{name}[{_constant_bit_index(index_match['index'])}]"
    raise VerilogNetlistError(
        f"connection {expr!r} is not a plain net reference, a single-index "
        "bit-select, or a '1'b0'/'1'b1' constant -- concatenation and "
        "general expressions are not supported"
    )


def _parse_connection_expr(expr: str) -> str:
    """Resolve one single-net expression to a net name, or raise
    :class:`VerilogNetlistError` for anything this narrow grammar does not
    model (a range slice, concatenation, a non-constant expression).

    The scalar core of both an `assign` operand and an instance connection.
    An instance connection goes through :func:`_resolve_connection` first,
    which handles the multi-bit shapes (issue #2657) and falls back to this
    for everything else."""
    expr = expr.strip()
    const_match = _CONST_RE.match(expr)
    if const_match:
        return _CONST_NET_NAMES[const_match.group(1)]
    if expr.startswith("\\"):
        return _parse_escaped_connection_expr(expr)
    if _RANGE_SELECT_RE.match(expr):
        raise VerilogNetlistError(
            f"connection {expr!r} is a multi-bit range slice -- only a plain "
            "net name or a single-index bit-select ('bus[3]') is supported "
            "for this operand"
        )
    if _IDENT_RE.fullmatch(expr):
        return expr
    if index := _BIT_SELECT_RE.match(expr):
        return f"{index['base']}[{_constant_bit_index(index['index'])}]"
    raise VerilogNetlistError(
        f"connection {expr!r} is not a plain net reference, a single-index "
        "bit-select, or a '1'b0'/'1'b1' constant -- concatenation and "
        "general expressions are not supported"
    )


def _constant_bit_index(index: str) -> int:
    """Resolve a literal select index without allocating one item per bit."""
    index = index.strip()
    try:
        if re.fullmatch(r"[+-]?[0-9][0-9_]*", index):
            return int(index.replace("_", ""))
        if match := _SIZED_CONST_RE.fullmatch(index):
            width, value = _sized_constant_value(match)
            if match["signed"] and value.bit_length() == width:
                return value - (1 << width)
            return value
    except ValueError as exc:
        raise VerilogNetlistError(f"cannot resolve bit-select index {index!r}") from exc
    raise VerilogNetlistError(f"cannot resolve bit-select index {index!r}")


def _sized_constant_bits(expr: str) -> list[str] | None:
    """The MSB-first `__CONST0__`/`__CONST1__` net list of a sized Verilog
    constant (`8'h00`, `4'b1010`, `1'h0`; issue #2657), or ``None`` when
    ``expr`` is not one. An `x`/`z`/`?` digit, a zero width, or a value that
    does not fit its declared width is an error -- Verilog would silently
    truncate the last; a sign-off converter must not."""
    match = _SIZED_CONST_RE.match(expr)
    if match is None:
        return None
    width, value = _sized_constant_value(match)
    return [_CONST_NET_NAMES[bit] for bit in format(value, f"0{width}b")]


def _sized_constant_value(match: re.Match[str]) -> tuple[int, int]:
    """Return the declared width and unsigned value of a known Verilog literal."""
    expr = match[0]
    width = int(match.group("width"))
    digits = match.group("digits").replace("_", "")
    if width == 0 or not digits:
        raise VerilogNetlistError(f"constant {expr!r} has no bits")
    if re.search(r"[xXzZ?]", digits):
        raise VerilogNetlistError(
            f"constant {expr!r} has an 'x'/'z' (unknown/high-impedance) bit, "
            "which has no net to tie to"
        )
    base = _CONST_BASES[match.group("base").lower()]
    # int() also accepts Python base prefixes such as 0b in binary literals.
    valid_digits = "0123456789abcdef"[:base]
    if any(digit not in valid_digits for digit in digits.lower()):
        raise VerilogNetlistError(
            f"constant {expr!r} has a digit that is not valid in its base"
        )
    try:
        value = int(digits, base)
    except ValueError as exc:
        raise VerilogNetlistError(f"cannot resolve Verilog constant {expr!r}") from exc
    if value.bit_length() > width:
        raise VerilogNetlistError(
            f"constant {expr!r} does not fit in its declared {width} bit(s)"
        )
    return width, value


def _range_slice_bits(expr: str, net_widths: dict[str, list[str]]) -> list[str] | None:
    """The MSB-first per-bit net list of a multi-bit range slice
    (`bus[7:0]`, `\\bus [7:0]`; issue #2657), or ``None`` when ``expr`` is
    not one.

    The base must be a declared bus and the slice must run in its declared
    direction over declared bits: Verilog itself rejects a reversed
    part-select, and an undeclared base has no width to check against, so
    either is an error rather than a guess at which bit is the MSB."""
    match = _RANGE_SLICE_RE.match(expr) or _ESCAPED_RANGE_RE.match(expr)
    if match is None:
        return None
    base = _net_base(_unescape(match.group("base")))
    bits = _expand_range(base, int(match.group("msb")), int(match.group("lsb")))
    declared = net_widths.get(base)
    if declared is None or declared == [base]:
        raise VerilogNetlistError(
            f"range slice {expr!r} selects from {base!r}, which has no "
            "'wire'/'input'/'output'/'inout' bus declaration in this module"
        )
    positions = [declared.index(bit) if bit in declared else -1 for bit in bits]
    if -1 in positions or positions != list(
        range(positions[0], positions[0] + len(positions))
    ):
        raise VerilogNetlistError(
            f"range slice {expr!r} does not select declared bits of {base!r} "
            f"in their declared direction ({declared[0]} .. {declared[-1]})"
        )
    return bits


def _split_concatenation(expr: str) -> list[str] | None:
    """The top-level operands of ``expr`` when it is exactly one
    brace-delimited concatenation (`{a, b}`), else ``None`` -- so
    `{a} & {b}` is not mistaken for one."""
    if not expr.startswith("{"):
        return None
    depth = 0
    for position, char in enumerate(expr):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                if position != len(expr) - 1:
                    return None
                return _split_top_level(expr[1:-1])
    return None


def _is_bit_select(expr: str) -> bool:
    """``True`` for a single-index bit-select -- `bus[3]`, or `\\bus [3]` on
    an escaped base. An escaped name with no whitespace before its `[`
    (`\\a.b[3]`) is one atomic name, not a select (issue #1371)."""
    if expr.startswith("\\"):
        match = _ESCAPED_IDENT_RE.match(expr)
        rest = expr[match.end() :].strip() if match else ""
        return bool(_INDEX_SUFFIX_RE.match(rest))
    return bool(_BIT_SELECT_RE.match(expr))


def _concat_connection_operand_bits(
    operand: str, net_widths: dict[str, list[str]]
) -> list[str]:
    """One operand of an instance-connection concatenation (issue #2657) to
    its MSB-first per-bit net list: a declared net (its full declared
    width), a single-index bit-select, a range slice, or a sized constant.

    Wider than an `assign` concatenation operand
    (:func:`_concat_operand_bits`) on purpose: Yosys/OpenROAD routinely
    write a bus-pin connection as `{ 24'h000000, data[7:0] }`, so a
    part-select and a sized constant are exactly what this position needs.
    Replication and a nested concatenation stay rejected."""
    if "{" in operand or "}" in operand:
        raise VerilogNetlistError(
            f"concatenation operand {operand!r} is a replication or nested "
            "concatenation, which is not supported"
        )
    constant = _sized_constant_bits(operand)
    if constant is not None:
        return constant
    if _BASED_CONST_PREFIX_RE.match(operand):
        raise VerilogNetlistError(
            f"concatenation operand {operand!r} is an unsized constant -- its "
            "width (and so every later operand's bit position) is ambiguous"
        )
    sliced = _range_slice_bits(operand, net_widths)
    if sliced is not None:
        return sliced
    net = _parse_connection_expr(operand)
    if net in net_widths:
        return list(net_widths[net])
    if _is_bit_select(operand):
        # A single-index bit-select (`bus[3]`, `\bus [3]`): one bit by
        # construction, whatever the base's declared width.
        return [net]
    raise VerilogNetlistError(
        f"concatenation operand {operand!r} has no 'wire'/'input'/'output'/"
        "'inout' declaration in this module, so its bit width is unknown"
    )


def _resolve_connection(expr: str, net_widths: dict[str, list[str]]) -> str | list[str]:
    """Resolve one `.PORT(<expr>)` instance connection to a single net
    name, or -- for a multi-bit connection (issue #2657) -- its MSB-first
    per-bit net list: a concatenation, a range slice, a sized constant wider
    than one bit, or a plain name of a declared bus. Everything else falls
    through to :func:`_parse_connection_expr`'s scalar grammar unchanged."""
    operands = _split_concatenation(expr)
    if operands is not None:
        if not operands:
            raise VerilogNetlistError(f"concatenation {expr!r} is empty")
        bits: list[str] = []
        for operand in operands:
            bits.extend(_concat_connection_operand_bits(operand, net_widths))
        return bits
    constant = _sized_constant_bits(expr)
    if constant is not None:
        return constant[0] if len(constant) == 1 else constant
    sliced = _range_slice_bits(expr, net_widths)
    if sliced is not None:
        return sliced
    net = _parse_connection_expr(expr)
    declared = net_widths.get(net)
    if declared is not None and declared != [net]:
        # A whole declared bus named plainly -- `.D(data)`, Yosys's own
        # rendering of a full-width bus connection.
        return list(declared)
    return net
