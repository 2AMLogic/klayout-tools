"""Issue #5002: reject an SDF ``CELL`` whose ``(INSTANCE ...)`` names an
instance the netlist does not have, before ``vvp`` starts.

Measured live on cocotb 2.1.0 + Icarus 13.0 through ``klt
functional-verification`` with a flat netlist, ``(DIVIDER /)`` and a top
``CELL`` spelled ``(CELLTYPE "top") (INSTANCE top)`` (the design name used
as the root instance) carrying ordinary ``INTERCONNECT`` entries: the run
aborts at the start of the first test with ``ERROR: NULL handle passed to
vpi_scan.`` / `Assertion `0' failed`` (rc -6). The same SDF with the
design root spelled ``(INSTANCE)`` annotates and passes. The entries'
endpoints are irrelevant -- they resolve fine -- so the existing endpoint
guard (#3740) and the empty-``INSTANCE`` mis-scope guard (#4521) never see
it.

Also home to what the SDF preflight guards and drop passes share: the
gate-level module lookup (:func:`_find_gate_level_module`), the scope
context both unresolvable-instance guards read (:func:`_load_sdf_scope_context`),
and the scope module's ports the SDF-path drop passes read
(:func:`_sdf_scope_and_ports`, issue #8380).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ._verilog_text import mask_verilog_comments_and_strings, split_top_level
from .functional_verification_base import (
    FunctionalVerificationError,
)
from .functional_verification_sdf_module_index import (
    _VERILOG_MODULE_CHUNK_TEMPLATE,
    _may_declare,
)
from .functional_verification_sdf_rename import _sdf_divider

if TYPE_CHECKING:
    from .verilog_netlist import ParsedVerilogModule


#: Two Verilog module-header conventions
#: :func:`functional_verification_sdf._parse_toplevel_ports` supports: non-ANSI
#: (``module <name>(<bare port names>);``, directions declared separately in the
#: body -- what both `klt synthesize`'s Yosys ``write_verilog`` and `klt
#: place-and-route`'s OpenROAD ``write_verilog`` emit, verified against
#: ``tests/corpus/statime/gcd_netlist.v``) and ANSI-style (``module
#: <name>(input wire a, output [7:0] y);``, direction inline per port -- what
#: the hand-authored SDF integration-test fixtures use). A *mixed* header (some
#: ports carry an inline direction, others don't -- Verilog's "inherit the
#: previous port's direction" rule) is rejected rather than guessed at.
_ANSI_PORT_TOKEN_RE = re.compile(
    r"^(input|output|inout)\b(?:\s+(?:reg|wire|signed))*\s*(\[[^\]]+\])?\s*"
    r"([A-Za-z_$][A-Za-z0-9_$]*)$"
)


def _non_ansi_gate_level_chunk(chunk: str, module: str) -> tuple[str, bool] | None:
    """``(chunk, was_ansi)``: a ``module ... endmodule`` chunk with an all-ANSI
    header rewritten to the non-ANSI form the gate-level parser reads, else
    unchanged. ``None`` when the header has no plain port list."""
    header, _, body = chunk.partition(";")
    port_list = re.fullmatch(r"module\s+\S+?\s*\(([^()]*)\)\s*", header, re.DOTALL)
    if port_list is None:
        return None
    ansi = [
        _ANSI_PORT_TOKEN_RE.fullmatch(token.strip())
        for token in port_list[1].split(",")
    ]
    if not all(ansi):
        return chunk, False
    ports = [match.groups() for match in ansi if match is not None]
    names = ", ".join(name for _, _, name in ports)
    declarations = " ".join(
        f"{direction} {width or ''} {name};" for direction, width, name in ports
    )
    return f"module {module} ({names}); {declarations}\n{body}", True


# Brackets in an escaped identifier are literal until the first whitespace.
_VERILOG_BARE_IDENT_RE = re.compile(r"(?:[A-Za-z_$][A-Za-z0-9_$]*|\\\S+)\Z")

#: An assignment to one bit of an output bus, such as ``assign y[0] = b0``.
_VERILOG_BIT_ASSIGN_RE = re.compile(r"assign\s+[A-Za-z_$][\w$]*\s*\[\s*\d+\s*\]\s*=")


def _gate_level_output_aliases(chunk: str, module: str) -> dict[str, str | None]:
    """Find scalar outputs and separately assigned output bits.

    Map each one to its assignment if Icarus cannot annotate a delay across
    it. Map it to ``None`` if Icarus might.
    """
    from ._verilog_netlist_assign import parse_assign_statement
    from ._verilog_netlist_parse import flat_gate_level_wiring
    from .verilog_netlist import VerilogNetlistError

    normalized = _non_ansi_gate_level_chunk(chunk, module)
    if normalized is None:
        return {}
    try:
        wiring, _ = flat_gate_level_wiring(normalized[0])
    except VerilogNetlistError:
        return {}
    aliases: dict[str, str | None] = {}
    for statement in split_top_level(normalized[0], seps=";"):
        if not re.match(r"assign(?![\w$])", statement):
            continue
        # The parser resolves every spelling of the destination. Only the
        # source text separates a bare net from `b[1]` and `{n}`, which
        # Icarus can annotate.
        sinks, _, _ = parse_assign_statement(
            statement, wiring.net_widths, allow_constant_names=False
        )
        is_bit = _VERILOG_BIT_ASSIGN_RE.match(statement) is not None
        rhs = statement.rpartition("=")[2].strip()
        refused = is_bit or _VERILOG_BARE_IDENT_RE.fullmatch(rhs) is not None
        for port in sinks:
            if (
                wiring.port_directions.get(port) in ("output", "inout")
                and wiring.resolve(port) != port
                and (is_bit or wiring.net_widths.get(port) == [port])
            ):
                aliases[port] = " ".join(statement.split()) if refused else None
    return aliases


def _parse_sdf_inventory_module(chunk: str) -> list[ParsedVerilogModule]:
    """Read cell instances even when a continuous assignment cannot be resolved.

    SDF inventory callers use only cell and instance names. Keep the full parse
    when it works and omit assignment statements on retry. The same tokenizer
    that the netlist parser uses preserves semicolons in escaped identifiers.
    """
    from ._verilog_text import strip_verilog_comments
    from .verilog_netlist import VerilogNetlistError, parse_gate_level_verilog

    try:
        return parse_gate_level_verilog(chunk)
    except VerilogNetlistError:
        statements = split_top_level(strip_verilog_comments(chunk), seps=";")
        structural = [
            stmt for stmt in statements if not re.match(r"assign(?![\w$])", stmt)
        ]
        if len(structural) == len(statements):
            raise
        return parse_gate_level_verilog(" ;\n".join(structural))


def _parse_gate_level_declaration(
    declaration: str,
    module: str,
    parse_module: Callable[
        [str], list[ParsedVerilogModule]
    ] = _parse_sdf_inventory_module,
) -> ParsedVerilogModule | None:
    """``module``'s description from the source text of its declaration, or
    ``None`` -- never an exception -- when ``parse_module`` cannot read it (a
    hand-written RTL top, a construct outside verilog_netlist's narrow
    grammar). It keeps the Verilog name: the parser's own is the SPICE-legal
    one, ``top_0`` for ``top$0``."""
    try:
        modules = parse_module(declaration)
    except Exception:
        return None
    return {**modules[0], "name": module} if modules else None


def _find_gate_level_module(
    source_texts: list[str],
    hdl_toplevel: str,
    *,
    parse_module: Callable[
        [str], list[ParsedVerilogModule]
    ] = _parse_sdf_inventory_module,
) -> ParsedVerilogModule | None:
    """The first of ``source_texts`` containing a
    ``module <hdl_toplevel> ... endmodule`` chunk, parsed by ``parse_module``
    into that chunk's module description (a ``ParsedVerilogModule`` --
    ``{"name", "ports", "instances", "port_aliases"}``,
    :func:`klayout_tools.verilog_netlist.parse_gate_level_verilog`'s shape)
    -- the one lookup behind both
    :func:`functional_verification_sdf._find_gate_level_instances` (which
    reads only the instance list) and
    :func:`functional_verification_sdf_internal_bus._collect_sdf_internal_bus_net_pins`
    (which needs the module's port list too, issue #6075).

    ``parse_module`` defaults to :func:`_parse_sdf_inventory_module`, the
    inventory parse that tolerates an unresolvable continuous assignment;
    the internal-bus pass passes
    :func:`klayout_tools.verilog_netlist.parse_gate_level_verilog` itself.
    Lives here, beside that parse, because the per-file size ratchet lets
    ``functional_verification_sdf.py`` only shrink.

    Returns ``None`` -- never raises -- whenever the module description
    cannot be derived: no such module in any source, or a top module outside
    :func:`klayout_tools.verilog_netlist.parse_gate_level_verilog`'s narrow
    gate-level grammar (notably an **ANSI-style** module header, which that
    grammar does not model).
    """
    chunk_re = re.compile(
        _VERILOG_MODULE_CHUNK_TEMPLATE.format(name=re.escape(hdl_toplevel)), re.DOTALL
    )
    for text in source_texts:
        # A commented-out declaration is not the module (issue #12086).
        if not _may_declare(text, hdl_toplevel):
            continue
        found = chunk_re.search(mask_verilog_comments_and_strings(text))
        if found is None:
            continue
        # The mask only locates the declaration: the parser reads the
        # source, whose string operands may be part of an expression.
        return _parse_gate_level_declaration(
            text[found.start() : found.end()], hdl_toplevel, parse_module
        )
    return None


def _describe_sdf_unresolvable_endpoints(
    offenders: list[tuple[int, str]], divider: str
) -> str:
    """Show the first endpoint for up to three distinct missing instance paths."""
    from .functional_verification_sdf import _sdf_split_unescaped

    first_by_path: dict[tuple[str, ...], tuple[int, str]] = {}
    for line, token in offenders:
        path = tuple(_sdf_split_unescaped(token, divider)[:-1])
        first_by_path.setdefault(path, (line, token))
    examples = [
        f"line {line}: {token}" for line, token in list(first_by_path.values())[:3]
    ]
    if len(first_by_path) > len(examples):
        examples.append("...")
    return (
        f"{'; '.join(examples)}; {len(offenders)} unresolvable endpoint(s) "
        f"across {len(first_by_path)} distinct instance path(s)"
    )


def _load_sdf_scope_context(
    sdf_path: str, source_paths: list[str], hdl_toplevel: str, scope: str | None
) -> tuple[str, str, set[str], str] | None:
    """What both unresolvable-instance guards read from disk: the SDF text,
    the annotation scope's module, that module's instance names, and the
    SDF's ``DIVIDER`` -- or ``None`` when neither guard can apply, which is
    conservative like the guards themselves: an unreadable SDF, a scope
    module that cannot be derived, a module with no derivable instance
    list, or a ``DIVIDER`` that is neither ``.`` nor ``/``.
    """
    from .functional_verification_sdf import (
        _read_verilog_source_texts,
        _resolve_sdf_scope_module,
    )

    try:
        with open(sdf_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    source_texts = _read_verilog_source_texts(source_paths)
    # With `options.sdf.scope` the SDF's paths are relative to the scoped
    # instance's module, not to `hdl_toplevel` (issue #4521).
    scope_module = _resolve_sdf_scope_module(source_texts, hdl_toplevel, scope)
    if scope_module is None:
        return None
    module = _find_gate_level_module(source_texts, scope_module)
    if module is None:
        return None
    names = {str(instance["name"]) for instance in module["instances"]}
    if not names:
        return None
    divider = _sdf_divider(text)
    if divider not in (".", "/"):
        return None
    return text, scope_module, names, divider


def _sdf_scope_and_ports(
    source_paths: list[str],
    hdl_toplevel: str,
    scope: str | None,
    toplevel_ports: list[tuple[str, str, str]],
) -> tuple[str, list[tuple[str, str, str]]]:
    """The module and ports SDF paths are relative to: those of the module ``scope``
    names under ``hdl_toplevel``, since a bit-selected port in an
    ``INTERCONNECT`` endpoint is a port of the SDF's root module -- the
    netlist (the DUT) when a bench wraps it, never of the bench (issue
    #8380: a DUT input the bench ties off is not a bench port at all).

    Returns ``(hdl_toplevel, toplevel_ports)`` -- the parsed ports of
    ``hdl_toplevel`` -- whenever the scope module *is* ``hdl_toplevel``
    (no scope: the exact pre-#8380 set), cannot be resolved, or declares a
    header that parser refuses: a normalization pass must never turn a
    previously passing run into a new refusal.
    """
    from .functional_verification_sdf import (
        _parse_toplevel_ports,
        _read_verilog_source_texts,
        _resolve_sdf_scope_module,
    )

    scope_module = _resolve_sdf_scope_module(
        _read_verilog_source_texts(source_paths), hdl_toplevel, scope
    )
    if scope_module is None or scope_module == hdl_toplevel:
        return hdl_toplevel, toplevel_ports
    try:
        return scope_module, _parse_toplevel_ports(source_paths, scope_module)
    except FunctionalVerificationError:
        return hdl_toplevel, toplevel_ports


def _sdf_unresolvable_cell_instances(
    text: str,
    names: set[str],
    divider: str,
    *,
    entries: list[tuple[str, int, str]],
) -> list[tuple[int, str]]:
    """``(line, instance path)`` for each ``CELL`` that carries
    ``INTERCONNECT`` entries but whose ``INSTANCE`` path starts at no
    instance in ``names``."""
    from .functional_verification_sdf import _sdf_split_unescaped

    offenders: dict[str, int] = {}
    for cell_instance, entry_start, _entry in entries:
        if cell_instance in ("", "*") or cell_instance in offenders:
            continue
        parts = _sdf_split_unescaped(cell_instance, divider)
        if parts and parts[0] not in names:
            offenders[cell_instance] = text.count("\n", 0, entry_start) + 1
    return [(line, instance) for instance, line in offenders.items()]


def _raise_sdf_unresolvable_cell_instances(
    text: str,
    scope_module: str,
    names: set[str],
    divider: str,
    *,
    entries: list[tuple[str, int, str]],
) -> None:
    """Raise over :func:`_sdf_unresolvable_cell_instances`'s offenders (issue
    #5002); a no-op when there are none."""
    offenders = _sdf_unresolvable_cell_instances(text, names, divider, entries=entries)
    if not offenders:
        return
    shown = "; ".join(f"line {line}: (INSTANCE {path})" for line, path in offenders[:3])
    raise FunctionalVerificationError(
        "options.sdf: this SDF has a CELL with INTERCONNECT entries whose "
        f"INSTANCE names an instance that is not in '{scope_module}' "
        f"({shown}{'; ...' if len(offenders) > 3 else ''}; "
        f"{len(offenders)} unresolvable CELL scope(s)). Icarus Verilog "
        "cannot report such a scope: its $sdf_annotate resolver aborts vvp "
        "outright ('ERROR: NULL handle passed to vpi_scan.', SIGABRT). "
        "Write the design's own root cell with an empty (INSTANCE) -- not "
        "the design name -- or regenerate the SDF from the same netlist the "
        "simulation reads"
    )


def _reject_sdf_unresolvable_scopes(
    sdf_path: str,
    source_paths: list[str],
    hdl_toplevel: str,
    scope: str | None = None,
) -> None:
    """Run both pre-launch unresolvable-instance guards: the INTERCONNECT
    endpoint check (#3740) and the CELL ``INSTANCE`` check (#5002). The
    SDF, the Verilog sources, and the ``INTERCONNECT`` walk are read once
    for both; the endpoint check raises first, as it did when the two ran
    back to back."""
    from .functional_verification_sdf import (
        _raise_sdf_unresolvable_interconnect_instances,
        _sdf_interconnect_entries,
    )

    context = _load_sdf_scope_context(sdf_path, source_paths, hdl_toplevel, scope)
    if context is None:
        return
    entries = _sdf_interconnect_entries(context[0])
    _raise_sdf_unresolvable_interconnect_instances(*context, entries=entries)
    _raise_sdf_unresolvable_cell_instances(*context, entries=entries)
