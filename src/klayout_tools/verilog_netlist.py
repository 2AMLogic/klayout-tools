"""Convert a `klt place-and-route` `verilog_path` gate-level Verilog netlist
into the plain-element-shaped SPICE `klt lvs` needs on its reference side
(issue #1336).

**The gap this closes.** `klt place-and-route` writes the as-built,
gate-level netlist of a routed digital design as Verilog (`verilog_path`,
issue #996) -- module instantiations of standard-cell library types,
port-connected by name, no expressions, no behavioral statements (OpenROAD's
own `write_verilog`, plain, no `-include_pwr_gnd`). `klt lvs` compares SPICE
netlists only; nothing in `klt` turned that Verilog into a comparable
reference, so `klt lvs` could not run at all against a `klt
place-and-route` result. See `docs/cli/lvs.md`'s "Netlist form: gate-level
Verilog (`reference.form = "gate-level-verilog"`)" section for the
caller-facing contract this module implements.

**Shape of the conversion.** Each standard-cell instance
(`<cell_type> <inst_name> ( .PORT(NET), ... );`) becomes a plain SPICE
subcircuit call, `X<inst> <nets in the cell's own declared pin order>
<cell_type>`, exactly the shape `klt extract --abstract-cells` (issue #620)
already writes for a black-box abstracted cell -- both sides describe a
standard cell as a pin-only black box, never its internal transistors, so
they compare structurally instead of a real-devices-vs-black-box mismatch
that could never be clean. Every distinct instantiated library cell type
gets one pin-only `.SUBCKT <cell_type> ... .ENDS` stub (no devices), and
every parsed Verilog `module` becomes its own `.SUBCKT`/`.ENDS` block -- so a
hierarchical input (unusual for `verilog_path`, which is always a single
flat module post-place-and-route, but not assumed away here) converts
correctly, with an inner module's own `.SUBCKT` boundary standing in for a
"library cell" lookup at any call site that names it.

**Pin order comes from the real PDK library, never hardcoded** (this
issue's own acceptance criterion): the caller resolves each library cell
type's real `.SUBCKT <cell> <pins...>` declaration from the PDK's own
`libs.ref/<library>/spice/<library>.spice` (or `.../cdl/<library>.cdl`) file
-- the same `libs_ref` asset `klt pdk`/`klt place-and-route` already resolve
-- via :func:`parse_subckt_pin_orders`, and hands this module a
`pin_order_lookup(cell_type) -> list[str] | None` callback
(:func:`convert_gate_level_verilog`). A cell type the lookup does not
resolve is a hard error naming the missing cell, never a silent skip (the
gluing/PDK-resolution side of this contract lives in `klt lvs`'s own
`lvs.py`, not here, so this module stays PDK-install-free and unit-testable
without a real PDK on disk). The one exception (issue #8291) is a cell
type of which **every** instance is connectionless (`test_cell
test_instance();`): an instance that names no pin binds none and needs no
pin order, so it is written as a call to a pinless stub rather than
aborting the conversion -- dropping it would hide the instance from the
compare, which does verify its presence. An unknown cell with any named
pin, `.A()` and `.A(net)` alike, still errors.

**No power/ground pins carried, by design.** `docs/cli/place-and-route.md`'s
"As-built netlist" section documents that `verilog_path` is written without
`-include_pwr_gnd`, so it never carries `VPWR`/`VGND`/well-tie connections
with or without `request.power` -- there is nothing in the Verilog to
recover them from. Each stub's declared pin list is therefore the *signal*
subset of the real PDK pin order: whichever of that cell type's real pins
actually appear in at least one Verilog instance connection across the
whole netlist, in the PDK's own declared relative order.

A layout-side abstraction that *does* carry power pins (which `klt extract
--abstract-cells` normally will) still compares cleanly: KLayout's comparer
matches these black-box cell circuits on their common, name-matched signal
pins and tolerates the layout's extra pins and extra power nets (measured
on a real routed sky130 `gcd`: `status: "match"`, no `pin.unmatched`). The
real, disclosed cost is the other side of that coin -- **a power-net defect
is invisible to a Verilog-derived compare**, since the reference has no
power connectivity to contradict it. See `docs/cli/lvs.md`'s "No
power/ground pins" note; power-grid correctness belongs to `klt power`/`klt
drc`, not here.

**A port-to-port (or port-to-internal-net) `assign` alias is tracked, not
resolved, here** (issue #2021). `assign <net> = <net>;` is resolved
transparently for every *instance* connection (an aliased net used as
`.PORT(NET)` reads back as its ultimate target, above), but a module's own
declared *port list* is emitted exactly as written -- an aliased port
becomes its own `.SUBCKT` pin, with nothing inside the body ever
referencing it (every instance that would have used it was rewritten to the
alias's target instead). Left alone, that pin reads back from
`NetlistSpiceReader` as an isolated, disconnected net and `klt lvs` reports
it as an unmatched pin/net even when the layout is completely correct --
gate-level Verilog routinely carries a port-to-port alias like `assign
dbg_uart_byte[i] = rx_byte[i];`, where the layout has exactly one physical
net for both names. This module only *records* which ports are
alias-driven (:func:`collect_gate_level_port_aliases`,
:func:`parse_gate_level_verilog`'s own `port_aliases` field) -- there is no
SPICE-text way to
express "two distinct pin names, one net" (repeating a net name across two
`.SUBCKT` header positions would just drop one of the two declared names).
`klayout_tools.lvs._apply_gate_level_port_aliases` applies the actual fix,
joining the alias pin's net onto its canonical target's net in the real
`kdb.Netlist` object built from this module's SPICE text, after it is read
back -- see that function's docstring, and `docs/cli/lvs.md`'s
`topology.reference_port_alias_joined` finding.

**Deliberately narrow, deliberately loud** (mirrors
`klayout_tools.netlist_normalize`'s own discipline for the sibling
subckt-call conversion): only the structurally simple constructs a
gate-level, already-flattened netlist actually needs are supported --
`module`/`endmodule`, `input`/`output`/`inout` port declarations (with an
optional `[msb:lsb]` bus range), plain instance calls with **named**
(`.PORT(NET)`) connections, a bare identifier or single-index bit-select
(`net`/`bus[3]`) or `1'b0`/`1'b1` constant as a connection expression (or
one of the multi-bit connections described below), a
simple `assign <net> = <net>;` alias, and a plain concatenation `assign
<net> = { <net>, <net>, ... };` (issue #2372 -- Yosys's routine rendering of
a vector alias or tie-off padding), expanded MSB-first into one per-bit
alias using the module's own `wire`/`input`/`output`/`inout` declared
widths; the two sides' total widths must agree exactly. A concatenation
operand must be a plain net, single-index bit-select, fixed part-select of
a declared bus in its declared direction (`a[7:4]`, issue #7822), nested
concatenation or replication with a literal positive count (`{N{x}}`,
issue #4117); literals (`1'b0`) inside a concatenation stay rejected. A
part-select operand on the left-hand side of a concatenation `assign`
stays rejected too. A Verilog escaped identifier
(`\\name`) is accepted wherever a name is, as the single atomic token
Verilog's own whitespace-terminated escape rule defines -- so a
place-and-route-flattened hierarchy path like `\\my_array[0].u_inst/_01_` is
the literal net name `my_array[0].u_inst/_01_`, never re-read as a
bit-select of a bus `my_array` (issue #1371).

**Multi-bit instance connections onto a vector port** (issue #2657) -- the
shapes Yosys and OpenROAD `write_verilog` emit when a black-box hard macro
(an SRAM, any IP with a bus pin) is instantiated -- are also accepted as a
`.PORT(<expr>)` connection: a concatenation `{a, b[3], c[7:4], 2'b01}`, a
multi-bit range slice `bus[7:0]` (also on an escaped base, `\\bus [7:0]`), a
sized constant wider than one bit (`8'h00`, `16'hffff`, `4'b1010`, each bit
tied to the module-scoped `__CONST0__`/`__CONST1__` net), and a whole
declared bus named plainly (`.PORT(bus)`) -- and, so a whole-bus
connection resolves through Yosys's routine `assign dout = _05_;`, a plain
`assign` between two declared buses aliases bit for bit (equal widths
required). Each resolves at parse time to the MSB-first list of per-bit
nets, from the module's own declared widths; a range slice must name a
declared bus in its declared direction, and a plain concatenation operand
must be declared. Replication (`{N{x}}`), a
nested concatenation, an unsized or `x`/`z` constant, a constant whose value
does not fit its width, and any other expression stay rejected. The per-bit
nets are bound to the cell's real per-bit pins only in
:func:`convert_gate_level_verilog`, once the PDK pin order is known: a
library cell's `<PORT>[<index>]` pins are ordered by **numeric bit index,
descending** (the highest index is the MSB -- the `[N-1:0]` convention
every real vector-ported macro checked declares its Verilog ports with:
sky130's OpenRAM `sky130_sram_*` and gf180mcu's `gf180mcu_fd_ip_sram__*`,
whose `.subckt`/`.cdl` pins are named `din0[31]`..`din0[0]` / `D[7]`..`D[0]`).
The index, not the pin's position in the `.subckt` header, decides the
binding, so a library that declares its bits in another header order still
binds correctly; a library whose bus pins are not named `<PORT>[<index>]`
(e.g. `D<7>`) has no per-bit pins to bind and fails loudly rather than
guessing. A width mismatch between the expression and the pin
count is an error naming the instance, port and both widths, never a
silent truncate or pad. (An `assign` right-hand side keeps its own,
narrower concatenation grammar above -- unchanged by this.)

Anything else -- positional instance connections, a non-constant
expression, `always`/`case`/other behavioral statements -- raises
:class:`VerilogNetlistError` naming the offending construct, never a silent
best-effort guess (the same "a wrong conversion in a sign-off tool must
never pass silently" rationale `netlist_normalize.py` documents for its own
scope).
"""

from __future__ import annotations

import re

from ._verilog_netlist_expr import _CONST_NET_NAMES as _CONST_NET_NAMES
from ._verilog_netlist_expr import ParsedVerilogInstance as ParsedVerilogInstance
from ._verilog_netlist_expr import ParsedVerilogModule as ParsedVerilogModule
from ._verilog_netlist_expr import VerilogNetlistError as VerilogNetlistError
from ._verilog_netlist_parse import _parse_header as _parse_header
from ._verilog_netlist_parse import _parse_module_chunk as _parse_module_chunk
from ._verilog_netlist_parse import _parse_with_names as _parse_with_names
from ._verilog_netlist_parse import (
    collect_gate_level_port_aliases as collect_gate_level_port_aliases,
)
from ._verilog_netlist_parse import (
    parse_gate_level_verilog as parse_gate_level_verilog,
)
from .verilog_module_names import apply_module_names as apply_module_names
from .verilog_pin_bind import _bind_all_instances, _sub_module_by_name

#: Matches a `.subckt`/`.SUBCKT` header line (SPICE directives are
#: case-insensitive), capturing the cell name and its declared pin list --
#: empty for a zero-pin `.subckt <name>` header (issue #8291) -- used by
#: :func:`parse_subckt_pin_orders` to read a real PDK library file's own pin
#: order, never a second, hardcoded convention.
_SUBCKT_HEADER_RE = re.compile(r"^\.subckt\s+(\S+)(?:\s+(.*))?$", re.IGNORECASE)


def parse_subckt_pin_orders(text: str) -> dict[str, list[str]]:
    """Parse every ``.subckt <name> <pin> ...`` header in a PDK library's
    ``.spice``/``.cdl`` file ``text`` into ``{<name>: [<pin>, ...]}``, in
    the file's own declared order.

    A zero-pin ``.subckt <name>`` header parses to ``[]`` (issue #8291) -- an
    explicit declaration that the cell has no pins, not a header to skip.

    Ignores everything else in the file (the device-level body of each
    subcircuit, comments, ``.model`` cards) -- this reads pin order only,
    never a full SPICE parse (the file can be tens of thousands of lines for
    a full standard-cell library; a full parse would also require a real
    ``.model``/device library this module has no use for).

    A SPICE `+` continuation line is honored (a `.subckt` header long enough
    to wrap is real, e.g. a large hard macro's pin list), via the same
    join-continuations convention :mod:`klayout_tools.netlist_normalize`
    already uses.
    """
    from ._spice_text import fold_spice_continuations

    pin_orders: dict[str, list[str]] = {}
    for line in fold_spice_continuations(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        match = _SUBCKT_HEADER_RE.match(stripped)
        if match is None:
            continue
        cell_name = match.group(1)
        pins = (match.group(2) or "").split()
        pin_orders[cell_name] = pins
    return pin_orders


def _spice_nodes(nets: list[str]) -> list[str]:
    """Quote literal Verilog backslashes so the SPICE reader retains them."""
    return [net.replace("\\", "\\\\") for net in nets]


def convert_gate_level_verilog(
    text: str,
    *,
    pin_order_lookup,
    port_case_folds: list[dict[str, str]] | None = None,
    master_pin_orders: dict[str, list[str]] | None = None,
) -> str:
    """Convert gate-level Verilog ``text`` to plain-element-shaped SPICE
    ``klt lvs`` can read directly via ``NetlistSpiceReader`` (issue #1336).

    ``pin_order_lookup(cell_type: str) -> list[str] | None`` resolves a
    library cell type's real pin order (see :func:`parse_subckt_pin_orders`
    -- the caller in ``klt lvs`` builds this from the resolved PDK's own
    library file); ``None`` means the cell type is not a resolvable library
    cell.

    Every parsed ``module`` becomes a ``.SUBCKT <name> <ports...> .ENDS``
    block whose instances call either another parsed module (a genuine
    hierarchical reference -- resolved as such automatically, never
    confused with a library cell: a module wins over a lookup hit of the
    same name) or a library cell, resolved via ``pin_order_lookup`` and
    written as its own pin-only stub the first time it is encountered (see
    the module docstring's "Shape of the conversion" and "No power/ground
    pins carried" sections for exactly which pins that stub declares and
    why). A cell type that resolves as neither is :class:`VerilogNetlistError`,
    naming the instance and cell type -- never a silent skip. The one
    exception (issue #8291) is such a cell type of which **every** instance
    is connectionless (`u();`): it is written as a pinless stub
    (``.SUBCKT <cell>`` / ``.ENDS <cell>``) and a call with no nets, since an
    instance that names no pin needs no pin order and dropping it would hide
    it from the compare. An unknown cell with any named pin -- `.A()` and
    `.A(net)` alike -- still errors.

    A multi-bit connection (issue #2657) is bound here, where the real pin
    names are first known, by :func:`_bind_connections`: a library cell's
    `<PORT>[<index>]` pins in descending numeric index order, a parsed
    sub-module's bit-expanded ports in their declared order.

    ``port_case_folds`` (issue #4815), when given, is extended with one
    ``{"cell", "instance", "from", "to"}`` record per library-cell scalar
    port bound to a pin that differs from it only by letter case (see
    :func:`_bind_connections`). When requested, ``master_pin_orders`` records
    the full pin order behind each emitted library stub, including open pins.
    """
    modules, _ = _parse_with_names(text, for_spice=True)
    real_orders = _library_pin_orders(modules, pin_order_lookup)
    bound, stub_pin_order = _bind_all_instances(
        modules, real_orders, port_case_folds=port_case_folds
    )

    out: list[str] = []
    for module, module_bound in zip(modules, bound, strict=True):
        ports = _spice_nodes(module["ports"])
        out.append(f".SUBCKT {module['name']} {' '.join(ports)}".rstrip())
        for instance, connections in zip(
            module["instances"], module_bound, strict=True
        ):
            cell = instance["cell"]
            pins = (
                stub_pin_order[cell]
                if cell in stub_pin_order
                else _sub_module_by_name(modules, cell)["ports"]
            )
            nets = [
                connections.get(pin, f"__NC_{instance['name']}_{pin}__") for pin in pins
            ]
            out.append(
                " ".join([f"X{_sanitize(instance['name'])}", *_spice_nodes(nets), cell])
            )
        out.append(f".ENDS {module['name']}")

    for cell, pins in stub_pin_order.items():
        out.append(f".SUBCKT {cell} {' '.join(pins)}".rstrip())
        out.append(f".ENDS {cell}")

    if master_pin_orders is not None:
        master_pin_orders.update(real_orders)
    return "\n".join(out) + "\n"


#: Pin names a transistor-level library cell declares for its supply rails
#: (ASAP7 CDL: ``VDD``/``VSS``). A cell pin of this name that the Verilog
#: instance does not connect is tied to the module-level rail of the same
#: name by :func:`convert_gate_level_verilog_expanded`; every other
#: unconnected pin gets its own unconnected net.
RAIL_PIN_NAMES = frozenset({"VDD", "VSS", "VNW", "VPW", "GND"})


def parse_subckt_blocks(text: str) -> dict[str, str]:
    """``{<name>: <full .SUBCKT .. .ENDS text>}`` for every subcircuit block
    in a library ``.spice``/``.cdl`` ``text``, keyed by the name as written.
    Continuation lines are kept verbatim inside the block text."""
    blocks: dict[str, str] = {}
    current: list[str] = []
    name = ""
    for line in text.splitlines():
        stripped = line.strip()
        upper = stripped.upper()
        if not current:
            if upper.startswith(".SUBCKT"):
                parts = stripped.split()
                if len(parts) < 2:
                    continue
                name = parts[1]
                current = [line]
        else:
            current.append(line)
            if upper.startswith(".ENDS"):
                blocks[name] = "\n".join(current) + "\n"
                current = []
    return blocks


def convert_gate_level_verilog_expanded(
    text: str,
    *,
    pin_order_lookup,
    cell_body_lookup,
    port_case_folds: list[dict[str, str]] | None = None,
) -> str:
    """Like :func:`convert_gate_level_verilog`, but every library cell is
    written as its real transistor-level ``.SUBCKT`` block (``cell_body_lookup
    (cell) -> str | None``, e.g. :func:`parse_subckt_blocks` over the PDK CDL)
    instead of a pin-only stub, so a FinFET extraction (which compares ``nfin``
    exactly on devices) has a device-level reference to match.

    Each instance calls the cell with its *full* declared pin list: pins the
    Verilog connects are bound as in the stub conversion; an unconnected rail
    pin (:data:`RAIL_PIN_NAMES`) is tied to the module-level net of the same
    name; any other unconnected pin gets its own ``__NC_`` net. A cell with no
    body is :class:`VerilogNetlistError` naming the cell -- never a silent
    skip. For a cell no pin-order source declares (issue #8291's
    connectionless registration, which carries an empty pin order), the error
    says so and names the fix: an explicitly empty ``.SUBCKT`` block for a
    master verified to have no pins and no devices (issue #11570)."""
    modules, _ = _parse_with_names(text, for_spice=True)
    real_orders = _library_pin_orders(modules, pin_order_lookup)
    bound, _ = _bind_all_instances(
        modules, real_orders, port_case_folds=port_case_folds
    )

    bodies: dict[str, str] = {}
    for cell in real_orders:
        body = cell_body_lookup(cell)
        if body is None:
            raise VerilogNetlistError(
                _missing_cell_body_error(cell, pin_order_lookup(cell) is not None)
            )
        bodies[cell] = body

    out: list[str] = []
    for module, module_bound in zip(modules, bound, strict=True):
        ports = _spice_nodes(module["ports"])
        instances = module["instances"]
        out.append(f".SUBCKT {module['name']} {' '.join(ports)}".rstrip())
        for instance, connections in zip(instances, module_bound, strict=True):
            cell = instance["cell"]
            if cell in real_orders:
                pins = real_orders[cell]
                nets = [
                    connections.get(
                        pin,
                        pin
                        if pin.upper() in RAIL_PIN_NAMES
                        else f"__NC_{instance['name']}_{pin}__",
                    )
                    for pin in pins
                ]
            else:
                pins = _sub_module_by_name(modules, cell)["ports"]
                nets = [
                    connections.get(pin, f"__NC_{instance['name']}_{pin}__")
                    for pin in pins
                ]
            out.append(
                " ".join([f"X{_sanitize(instance['name'])}", *_spice_nodes(nets), cell])
            )
        out.append(f".ENDS {module['name']}")

    out.extend(body.rstrip("\n") for body in bodies.values())
    return "\n".join(out) + "\n"


def _missing_cell_body_error(cell: str, declared: bool) -> str:
    """Why :func:`convert_gate_level_verilog_expanded` cannot expand ``cell``:
    a declared cell whose source carries no body, or -- issue #11570 -- one
    no pin-order source declares, every instance of which is connectionless
    (issue #8291); that error names the explicit empty-body declaration."""
    if not declared:
        return (
            f"library cell '{cell}' is instantiated only with empty connection "
            "lists and no pin-order source declares it, so it has no "
            "transistor-level '.subckt' body to expand for a FinFET compare"
            " -- for a master verified to have no pins and no devices (a "
            "filler or tap cell), declare it as an explicitly empty "
            f"'.SUBCKT {cell}' / '.ENDS {cell}' block in a "
            "'reference.pin_order_files' entry beside the library "
            "(see docs/cli/lvs.md, 'Physical-only cells absent from the CDL')"
        )
    return (
        f"library cell '{cell}' has a pin order but no transistor-level "
        "'.subckt' body in the resolved PDK library, so it cannot be "
        "expanded for a FinFET compare"
    )


def _library_pin_orders(
    modules: list[ParsedVerilogModule], pin_order_lookup
) -> dict[str, list[str]]:
    """``{<library cell>: <real PDK pin order>}`` for every instantiated cell
    type that is not a call to another parsed module, in encounter order --
    all resolved before any connection is bound, since a multi-bit
    connection (issue #2657) can only be bound against real pin names.

    A cell type the lookup does not resolve is ``[]`` when every instance of
    it, across all modules, is connectionless (issue #8291) -- an instance
    that names no pin needs no pin order -- and an error otherwise, decided
    per cell type only once every instance has been seen."""
    module_names = {module["name"] for module in modules}
    lookups: dict[str, list[str] | None] = {}
    named_pins: set[str] = set()
    for module in modules:
        for instance in module["instances"]:
            cell = instance["cell"]
            if cell in module_names:
                continue
            if cell not in lookups:
                lookups[cell] = pin_order_lookup(cell)
            if not instance["connectionless"]:
                named_pins.add(cell)
    real_orders: dict[str, list[str]] = {}
    for cell, real_order in lookups.items():
        if real_order is not None:
            real_orders[cell] = list(real_order)
        elif cell not in named_pins:
            real_orders[cell] = []
        else:
            raise VerilogNetlistError(
                f"library cell '{cell}' has no resolvable pin order (no "
                "matching '.subckt' declaration in the resolved PDK "
                "library) -- pass the correct 'reference.library' (and "
                "'reference.pdk'/'reference.pdk_root' if needed), or "
                "confirm this cell type ships in that library"
            )
    return real_orders


#: Mirrors `klayout_tools.extract_abstract._sanitize_instance_name`'s
#: convention -- a device/subcircuit instance name is a cosmetic handle, so
#: mapping every character outside `[A-Za-z0-9_]` to `_` (e.g. a Verilog
#: instance name inherited from RTL hierarchy, `mem/inst_0`) keeps the
#: written SPICE well-formed without inventing a second sanitisation rule.
_INSTANCE_NAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_]")


def _sanitize(name: str) -> str:
    return _INSTANCE_NAME_UNSAFE_RE.sub("_", name)
