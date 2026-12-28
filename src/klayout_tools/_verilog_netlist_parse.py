"""Module, header, direction and instance parsing for gate-level Verilog --
the top leaf of the parser split out of :mod:`verilog_netlist` (issue #8577),
holding the public parse entry points :func:`parse_gate_level_verilog` and
:func:`collect_gate_level_port_aliases`. Depends only on
:mod:`._verilog_netlist_assign`, :mod:`._verilog_netlist_expr`,
:mod:`._verilog_text` and :mod:`verilog_module_names`; :mod:`verilog_netlist`
re-exports its entry points. See that module's docstring for the grammar.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ._verilog_netlist_assign import (
    _module_aliases,
    _port_aliases,
    _record_net_declaration_widths,
    _resolve_alias,
)
from ._verilog_netlist_expr import (
    _ESCAPED_IDENT_RE,
    _IDENT_RE,
    _IGNORED_DECL_KEYWORDS,
    ParsedVerilogInstance,
    ParsedVerilogModule,
    VerilogNetlistError,
    _expand_range,
    _net_base,
    _resolve_connection,
    _unescape,
)
from ._verilog_text import split_top_level as _split_top_level
from ._verilog_text import split_verilog_modules
from .verilog_module_names import apply_module_names

#: Declaration keywords that introduce a port direction (and therefore also
#: contribute to a module's per-port bit width via an optional `[msb:lsb]`
#: range) -- see :func:`_parse_direction_statement`.
_DIRECTION_KEYWORDS = ("input", "output", "inout")


_DIRECTION_STMT_RE = re.compile(
    r"^(?P<direction>" + "|".join(_DIRECTION_KEYWORDS) + r")\b\s*"
    r"(?:reg\b\s*)?"
    r"(?:\[\s*(?P<msb>-?\d+)\s*:\s*(?P<lsb>-?\d+)\s*\]\s*)?"
    r"(?P<names>.*)$",
    re.S,
)


@dataclass
class _Instance:
    cell: str
    name: str
    #: `{<port name>: <connection expression text>}`, in encounter order --
    #: resolved into :attr:`connections` by :func:`_resolve_connection` only
    #: once every declaration in the module is seen (issue #2657: a
    #: multi-bit expression needs the declared widths, which may follow the
    #: instance).
    expressions: dict[str, str] = field(default_factory=dict)
    #: `{<port name>: <net name> | [<net name>, ...]}`, in encounter order --
    #: one net for a scalar connection, or the MSB-first per-bit net list of
    #: a multi-bit one (issue #2657). A `.PORT()` empty connection or a
    #: missing (never mentioned) pin is not recorded here --
    #: :func:`convert_gate_level_verilog` synthesizes a fresh disconnected
    #: net for it at write time, once the stub's full declared pin list is
    #: known.
    connections: dict[str, str | list[str]] = field(default_factory=dict)
    #: ``True`` when the instance's parenthesised connection list is empty
    #: (`u();`): it names no pin at all, so it binds none and needs no pin
    #: order (issue #8291). ``False`` for `u(.A())`, which names a pin even
    #: though it leaves it open.
    connectionless: bool = False


@dataclass
class _Module:
    name: str
    #: Fully bit-expanded boundary pin names, in declared order (e.g. a
    #: `[15:0] a_in` port becomes `a_in[15]`, `a_in[14]`, ..., `a_in[0]`).
    ports: list[str]
    port_directions: dict[str, str]
    instances: list[_Instance]
    #: `{<alias>: <target net>}` from a simple `assign <alias> = <target>;`
    #: statement -- resolved (transitively) before nets are written.
    aliases: dict[str, str]


def _parse_header(statement: str) -> tuple[str, list[str]]:
    """Parse a `module <name> ( <port>, ... )` statement (the `;` already
    stripped by the caller) into `(name, port_list)`."""
    rest = statement.strip()
    if not rest.lower().startswith("module"):
        raise VerilogNetlistError(
            f"expected a 'module' declaration to open this block, found: "
            f"{statement.strip()[:80]!r}"
        )
    rest = rest[len("module") :].strip()
    open_paren = rest.find("(")
    if open_paren == -1:
        raise VerilogNetlistError(
            f"'module' declaration has no port list: {statement.strip()[:80]!r}"
        )
    name = rest[:open_paren].strip()
    if not (_IDENT_RE.fullmatch(name) or _ESCAPED_IDENT_RE.fullmatch(name)):
        raise VerilogNetlistError(f"'module' declaration has no valid name: {rest!r}")
    close_paren = rest.rfind(")")
    if close_paren == -1 or close_paren < open_paren:
        raise VerilogNetlistError(
            f"'module {name}' declaration's port list is not closed: "
            f"{statement.strip()[:80]!r}"
        )
    port_names = _split_top_level(rest[open_paren + 1 : close_paren])
    trailer = rest[close_paren + 1 :].strip()
    if trailer:
        raise VerilogNetlistError(
            f"'module {name}' declaration has unexpected trailing content "
            f"{trailer!r} -- only a plain, non-ANSI port list "
            "('module name(a, b, c);') is supported"
        )
    context = f"'module {name}' port list entry"
    return _unescape(name), [_port_name(port, context) for port in port_names]


def _port_name(raw: str, context: str, *, escape_terminated: bool = True) -> str:
    if _IDENT_RE.fullmatch(raw) or (
        escape_terminated and _ESCAPED_IDENT_RE.fullmatch(raw)
    ):
        return _unescape(raw)
    if _DIRECTION_STMT_RE.match(raw):
        raise VerilogNetlistError(
            f"{context} {raw!r} uses an ANSI-style inline declaration. "
            "Declare the direction after the module header."
        )
    raise VerilogNetlistError(
        f"{context} {raw!r} is not a port identifier. Declare a bus with "
        "a range before its name, or escape a literal port name with a "
        "leading backslash and terminate it with whitespace."
    )


def _parse_direction_statement(
    statement: str, port_widths: dict[str, list[str]], directions: dict[str, str]
) -> None:
    match = _DIRECTION_STMT_RE.match(statement.strip())
    if match is None:
        raise VerilogNetlistError(
            f"could not parse port direction declaration: {statement.strip()[:80]!r}"
        )
    names = _split_top_level(match.group("names"))
    if not names:
        raise VerilogNetlistError(
            f"port direction declaration names no signal: {statement.strip()[:80]!r}"
        )
    for raw in names:
        name = _net_base(_port_name(raw, "port direction declaration entry"))
        directions[name] = match["direction"]
        if match.group("msb") is not None:
            msb = int(match.group("msb"))
            lsb = int(match.group("lsb"))
            port_widths[name] = _expand_range(name, msb, lsb)
        else:
            port_widths.setdefault(name, [name])


def _parse_instance_statement(statement: str) -> _Instance:
    rest = statement.strip()
    open_paren = rest.find("(")
    if open_paren == -1:
        raise VerilogNetlistError(
            f"expected an instance declaration ('<cell> <inst> ( ... )'), "
            f"found: {rest[:80]!r}"
        )
    head = _split_top_level(rest[:open_paren], seps=" \t\n")
    if len(head) != 2:
        raise VerilogNetlistError(
            f"expected '<cell_type> <instance_name> (' before the "
            f"connection list, found: {rest[:80]!r}"
        )
    cell, inst_name = (_unescape(h) for h in head)
    close_paren = rest.rfind(")")
    if close_paren == -1 or close_paren < open_paren:
        raise VerilogNetlistError(
            f"instance '{inst_name}' ('{cell}') connection list is not closed"
        )
    trailer = rest[close_paren + 1 :].strip()
    if trailer:
        raise VerilogNetlistError(
            f"instance '{inst_name}' ('{cell}') has unexpected trailing "
            f"content {trailer!r} after its connection list"
        )
    body = rest[open_paren + 1 : close_paren].strip()
    expressions: dict[str, str] = {}
    if body:
        for item in _split_top_level(body):
            if not item.startswith("."):
                raise VerilogNetlistError(
                    f"instance '{inst_name}' ('{cell}') has a positional "
                    f"(non-named) connection {item!r} -- only named "
                    "'.PORT(NET)' connections are supported"
                )
            port_open = item.find("(")
            port_close = item.rfind(")")
            if port_open == -1 or port_close == -1 or port_close < port_open:
                raise VerilogNetlistError(
                    f"instance '{inst_name}' ('{cell}') connection {item!r} "
                    "is not a well-formed '.PORT(NET)' entry"
                )
            port_name = _port_name(
                item[1:port_open].strip(),
                f"instance '{inst_name}' ('{cell}') pin",
                escape_terminated=item[port_open - 1].isspace(),
            )
            expr = item[port_open + 1 : port_close].strip()
            if not expr:
                # _convert_module supplies a fresh disconnected net for `.PORT()`.
                continue
            expressions[port_name] = expr
    return _Instance(
        cell=cell,
        name=inst_name,
        expressions=expressions,
        connectionless=not body,
    )


def _resolve_instance_connections(
    instance: _Instance, net_widths: dict[str, list[str]]
) -> None:
    """Fill ``instance.connections`` from its raw ``expressions``. Deferred
    like an `assign` until the whole module is read (issue #2657): a
    multi-bit connection expands against declared widths, and a declaration
    may follow the instance that uses it."""
    for port, expr in instance.expressions.items():
        try:
            instance.connections[port] = _resolve_connection(expr, net_widths)
        except VerilogNetlistError as exc:
            raise _instance_error(instance, port, str(exc)) from exc


def _instance_error(
    instance: _Instance, port: str, message: str
) -> VerilogNetlistError:
    return VerilogNetlistError(
        f"instance '{instance.name}' ('{instance.cell}') port '{port}': {message}"
    )


def _binding_drivers(
    instances: list[_Instance],
    cell_inputs: dict[str, set[str]],
    directions: dict[str, str],
    declaration_drivers: list[str],
    net_widths: dict[str, list[str]],
) -> Counter[str]:
    """Count possible drivers other than continuous assignments, bit by bit."""
    drivers = Counter(bit for net in declaration_drivers for bit in net_widths[net])
    drivers.update(
        bit for bit, direction in directions.items() if direction != "output"
    )
    for instance in instances:
        inputs = cell_inputs.get(instance.cell, set())
        for pin, connection in instance.connections.items():
            if pin not in inputs:
                drivers.update(
                    [connection] if isinstance(connection, str) else connection
                )
    return drivers


def _parse_module_chunk(
    chunk: str, *, cell_inputs: dict[str, set[str]] | None = None
) -> _Module:
    statements = _split_top_level(chunk, seps=";")
    if not statements:
        raise VerilogNetlistError("empty module body (no 'module' declaration found)")
    name, header_ports = _parse_header(statements[0])

    port_widths: dict[str, list[str]] = {}
    directions: dict[str, str] = {}
    wire_widths: dict[str, list[str]] = {}
    declaration_drivers: list[str] = []
    instances: list[_Instance] = []
    assign_statements: list[str] = []

    for statement in statements[1:]:
        stripped = statement.strip()
        if not stripped:
            continue
        first_word = re.match(r"^\S+", stripped)
        keyword = first_word.group(0) if first_word else ""
        if keyword in _DIRECTION_KEYWORDS:
            _parse_direction_statement(stripped, port_widths, directions)
        elif keyword in _IGNORED_DECL_KEYWORDS:
            _record_net_declaration_widths(
                stripped,
                wire_widths,
                declaration_drivers if cell_inputs is not None else None,
            )
        elif keyword == "assign":
            # Deferred until every declaration in the module is seen, so a
            # concatenation right-hand side (issue #2372) can be expanded
            # bit-by-bit against the operands' declared widths regardless
            # of statement order.
            assign_statements.append(stripped)
        else:
            instances.append(_parse_instance_statement(stripped))

    net_widths = {**wire_widths, **port_widths}
    for instance in instances:
        _resolve_instance_connections(instance, net_widths)
    ports: list[str] = []
    port_directions: dict[str, str] = {}
    for port in map(_net_base, header_ports):
        bits = port_widths.get(port, [port])
        ports.extend(bits)
        if port in directions:
            port_directions.update(dict.fromkeys(bits, directions[port]))

    drivers = (
        _binding_drivers(
            instances, cell_inputs, port_directions, declaration_drivers, net_widths
        )
        if cell_inputs is not None
        else None
    )
    aliases = _module_aliases(assign_statements, net_widths, drivers)
    return _Module(name, ports, port_directions, instances, aliases)


def parse_gate_level_verilog(text: str) -> list[ParsedVerilogModule]:
    """The module list of :func:`_parse_with_names` (issue #4810)."""
    return _parse_with_names(text)[0]


def gate_level_port_directions(text: str) -> list[str]:
    """The direction (``""`` if undeclared) of each port bit of the one module
    in ``text``, in :func:`parse_gate_level_verilog`'s ``ports`` order."""
    module = _parse_module_chunk(split_verilog_modules(text)[0])
    return [module.port_directions.get(port, "") for port in module.ports]


def gate_level_assignments(
    text: str, top: str, cell_inputs: dict[str, set[str]]
) -> tuple[dict[str, str], dict[str, str]]:
    r"""Return port-bit directions and uncontested assignments between declared bits.

    Literal tie-offs cannot prove a port binding. Keep internal net names
    and distinguish brackets in an escaped identifier (DEF spelling, e.g.
    ``a\[0\]``) from a bus bit (``a[0]``).
    """
    chunks = {}
    for chunk in split_verilog_modules(text)[:-1]:
        header = re.match(r"\s*module\s+(\\\S+|[\w$]+)\s*(?=[(#;])", chunk)
        if header is None:
            # An unidentified definition could shadow any external cell.
            cell_inputs = {}
            continue
        chunks[_unescape(header[1])] = chunk
    if top not in chunks:
        raise VerilogNetlistError(f"no module {top!r} in the emitted Verilog")
    # LEF describes external cells. A definition in the emitted file can
    # drive its pins differently, so leave those connections unclassified.
    external_inputs = {
        cell: pins for cell, pins in cell_inputs.items() if cell not in chunks
    }
    module = _parse_module_chunk(chunks[top], cell_inputs=external_inputs)
    return module.port_directions, module.aliases


def _parse_with_names(
    text: str, *, for_spice: bool = False
) -> tuple[list[ParsedVerilogModule], dict[str, str]]:
    """Parse gate-level Verilog ``text`` into a list of module descriptions,
    one per ``module``/``endmodule`` block, in file order.

    Each entry is a :class:`ParsedVerilogModule` -- ``{"name": str, "ports":
    list[str], "instances": list[ParsedVerilogInstance], "port_aliases":
    dict[str, str]}``, each instance ``{"cell": str, "name": str,
    "connections": dict[str, str | list[str]], "connectionless": bool}`` --
    plain JSON-serialisable primitives (the ``TypedDict``s only name the
    shapes; at runtime they are the plain ``dict`` they always were),
    mirroring every other
    pure-library function in this repo. ``ports`` is already bit-expanded (a
    ``[15:0]`` bus port becomes 16 individual entries); ``connections``
    values are already alias-resolved (a preceding ``assign`` is transparent
    to every consumer of this data). A ``connections`` value is one net name
    for a scalar connection, or -- for a multi-bit connection onto a vector
    port (a concatenation, a range slice, a sized constant wider than one
    bit, or a whole declared bus; issue #2657) -- the MSB-first list of
    per-bit net names, bound to the port's real per-bit pins only later, by
    :func:`convert_gate_level_verilog`. A plain ``assign`` between two
    declared buses aliases bit for bit, so ``port_aliases`` keys are then
    the bit-expanded port names. ``connectionless`` (issue #8291) is ``True``
    for an instance with an empty connection list (``u();``), which leaves
    ``connections`` empty exactly as ``u(.A())`` does.
    ``port_aliases`` (issue #2021, see :func:`_port_aliases`) is
    ``{<port>: <canonical net>}`` for every declared port whose only
    Verilog-level connection is an ``assign`` -- empty for every module that
    has none, which is most of them.

    Raises :class:`VerilogNetlistError` for anything this narrow grammar
    does not model -- see the module docstring's "Deliberately narrow"
    section for the exact supported subset.
    """
    chunks = split_verilog_modules(text)
    trailing = chunks.pop()
    if trailing.strip():
        raise VerilogNetlistError(
            f"unexpected content after the last 'endmodule': {trailing.strip()[:80]!r}"
        )
    if not chunks:
        raise VerilogNetlistError("no 'module' ... 'endmodule' block found")

    modules = [
        _resolved_module(_parse_module_chunk(chunk), for_spice=for_spice)
        for chunk in chunks
    ]
    return modules, apply_module_names(modules)


def _resolved_module(module: _Module, *, for_spice: bool) -> ParsedVerilogModule:
    """Resolve aliases before flattening literal names and selects for SPICE."""
    nodes: dict[str, str] = {}

    def node_name(net: str) -> str:
        name = re.sub(r"\\(.)", r"\1", net) if "\\" in net else net
        # NetlistSpiceReader folds case. Verilog-only consumers retain it.
        key = name.upper() if for_spice else name
        if nodes.setdefault(key, net) != net:
            raise VerilogNetlistError(
                f"module '{module.name}' has distinct Verilog nets with the "
                f"same SPICE node name '{name}'"
            )
        return name

    def resolved(net: str) -> str:
        return node_name(_resolve_alias(net, module.aliases))

    instances: list[ParsedVerilogInstance] = [
        {
            "cell": inst.cell,
            "name": inst.name,
            "connectionless": inst.connectionless,
            "connections": {
                port: [resolved(bit) for bit in net]
                if isinstance(net, list)
                else resolved(net)
                for port, net in inst.connections.items()
            },
        }
        for inst in module.instances
    ]
    return {
        "name": module.name,
        "ports": [node_name(port) for port in module.ports],
        "instances": instances,
        "port_aliases": {
            node_name(port): node_name(target)
            for port, target in _port_aliases(module.ports, module.aliases).items()
        },
    }


def collect_gate_level_port_aliases(text: str) -> dict[str, dict[str, str]]:
    """``{<module name>: {<port>: <canonical net>}}`` for every module in
    gate-level Verilog ``text`` that declares at least one port whose only
    Verilog-level connection is an ``assign`` (issue #2021) -- a module with
    none is omitted entirely, so the common case (no port aliasing at all)
    returns ``{}``.

    A thin wrapper around :func:`parse_gate_level_verilog`'s own
    ``port_aliases`` field, re-parsing the same ``text``
    :func:`convert_gate_level_verilog` already parsed once for the SPICE
    conversion -- kept as a separate entry point (rather than folded into
    that function's return value) so the SPICE-text conversion's own return
    type/signature stays exactly what every existing caller/test already
    depends on. The re-parse is cheap (a `klt place-and-route` reference is
    a single flat module, never large enough for this to matter) and pure
    (no side effects, safe to call any number of times against the same
    text).

    ``klayout_tools.lvs.read_reference_netlist`` calls this once, right
    after its own (already-successful) :func:`convert_gate_level_verilog`
    call, and hands the result to ``run_lvs`` as an *output* parameter
    (mirroring ``placeholder_value_classes``'s own pattern), which
    ``klayout_tools.lvs._apply_gate_level_port_aliases`` then applies to the
    real ``kdb.Netlist`` object built from that SPICE text -- the module
    docstring's "Deliberately narrow, deliberately loud" section explains why
    the fix cannot live in the SPICE text itself.
    """
    modules = parse_gate_level_verilog(text)
    return {
        module["name"]: dict(module["port_aliases"])
        for module in modules
        if module["port_aliases"]
    }
