"""Open-input and undriven-net scan of a structural Verilog netlist, shared
verbatim by ``klt synthesize``'s post-run scan and ``klt place-and-route``'s
netlist pre-flight (issue #11674).

An instance input port the RTL never connects -- an instantiation that
omits it outright (``leaf u_leaf(.a(a), .y(y));`` with ``leaf``'s ``b``
unmentioned) or leaves it empty (``.b()``) -- elaborates in Yosys as a
constant ``x`` driver. Its own ``check -assert`` therefore passes, ``synth``'s
log stays silent, and ``write_verilog`` keeps the instance without the port.
Nothing downstream reports it either: OpenSTA links the pin unconnected,
OpenROAD routes every other net and reports ``unrouted_net_count: 0``, and
``klt lvs`` matches. The defect is visible only in a four-state gate
simulation, where every reader of that net is ``x``. The same silence covers
a net that cells read and nothing drives (``wire \\inst/port ;``).

Both shapes are visible in exactly one place, the written netlist, which is
where this module looks -- the same "scan the file both verbs read" design
as :mod:`netlist_construct_scan` (issues #5074/#5792), so the
synthesize-time finding and the P&R rejection cannot drift apart. The scan
is a tolerant structural read of Verilog, deliberately narrower than a
grammar: it recognises module headers (ANSI and non-ANSI), port/net
declarations, continuous assignments, named, positional and ``.*`` instance
connections and the gate primitives, and treats everything else as noise it
steps over without guessing.

What makes a finding, and what deliberately does not:

- **Open input pin** (:func:`scan_open_inputs`'s ``open_input_pins``): an
  instance's *input* pin that the connection list never names, or names with
  an empty connection. Only for a cell whose pin directions are known --
  a module defined in the netlist, or an entry of the ``pin_directions`` map
  the caller builds from Liberty (:func:`liberty_pin_directions`) or LEF
  (:func:`lef_pin_directions`).
- **Undriven net** (``undriven_nets``): a net a cell input or an ``assign``
  reads that nothing drives -- no cell output, no ``assign``, no module
  input/inout port, no ``supply0``/``supply1`` declaration -- bit by bit.
- **Undriven output** (``undriven_outputs``): an output port that nothing
  drives, bit by bit -- which no reader in the netlist can reveal (issue
  #11964: the symptom of a ``synthesis.abc_genlib`` mapping whose generated
  gates named pins the Liberty cells lack, after ``clean`` removed every
  instance). Reported, not judged: ``klt synthesize`` fails a genlib-path
  run on it; the P&R pre-flight does not reject on it.
- Never an unconnected *output* (one an instance leaves unmentioned), an
  ``inout``, or a supply pin (Liberty ``pg_pin`` groups and LEF pins whose
  ``USE`` is ``POWER``/``GROUND`` are not inputs to this scan): gate-level
  netlists omit all three routinely.
- Never a net a cell of *unknown* pin directions touches: with no way to
  tell its drivers from its loads, such a net could be driven, so it is left
  alone and the cell type is named in ``unchecked_cells`` instead.

The scan never raises on netlist text it does not understand; it simply
knows less. An unreadable pin source (``pin_directions`` missing an entry)
costs coverage, which ``unchecked_cells`` discloses.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ._netlist_connectivity_lex import _bits_in_order
from ._netlist_connectivity_parse import (
    _GATE_PRIMITIVES,
    _Instance,
    _Module,
    parse_modules,
)
from .lef_header import lef_bus_pin, read_lef_header
from .liberty_parse import LibertyParseError, parse_liberty

#: How many findings the text renderings name before ``(+N more)`` -- the
#: bound of :func:`summarize_open_inputs`, which the P&R rejection and
#: ``klt synthesize``'s text output share.
FINDINGS_TEXT_MAX = 10


@dataclass(frozen=True)
class CellPins:
    """What a scan knows about one cell type's pins: its signal ``inputs``
    (the pins :func:`scan_open_inputs` reports when unconnected), its
    ``outputs``, and -- when the source has one, as a Verilog module does --
    the ``order`` positional connections bind against. A pin in neither set
    (``inout``, ``internal``, a Liberty ``bus``/``bundle`` member) is a
    connection whose role this scan does not model."""

    inputs: frozenset[str] = frozenset()
    outputs: frozenset[str] = frozenset()
    order: tuple[str, ...] | None = None


#: Each Verilog gate primitive as a cell: its first positional connection
#: the output, up to eight later ones inputs.
_GATE_ORDER = ("o", "i1", "i2", "i3", "i4", "i5", "i6", "i7", "i8")
_GATE_PINS: dict[str, CellPins] = {
    name: CellPins(
        inputs=frozenset(_GATE_ORDER[1:]), outputs=frozenset({"o"}), order=_GATE_ORDER
    )
    for name in _GATE_PRIMITIVES
}


def _module_pins(modules: dict[str, _Module]) -> dict[str, CellPins]:
    """Each defined module as a cell: its ``input``/``output`` ports, and
    its header port order for positional connections."""
    return {
        name: CellPins(
            inputs=frozenset(p for p, d in module.directions.items() if d == "input"),
            outputs=frozenset(p for p, d in module.directions.items() if d == "output"),
            order=tuple(module.port_order) or None,
        )
        for name, module in modules.items()
    }


def _reachable(modules: dict[str, _Module], top: str | None) -> list[_Module]:
    """The modules under ``top`` (itself included), in file order; every
    module when ``top`` is ``None`` or names none of them."""
    if top is None or top not in modules:
        return list(modules.values())
    seen = {top}
    queue = deque([top])
    while queue:
        for instance in modules[queue.popleft()].instances:
            if instance.cell in modules and instance.cell not in seen:
                seen.add(instance.cell)
                queue.append(instance.cell)
    return [module for name, module in modules.items() if name in seen]


def _bind(module: _Module, instance: _Instance, cell: CellPins) -> None:
    """Record what ``instance`` reads and drives through its connections. A
    connection whose pin role is unknown makes its nets uncertain: they may
    be driven, so they are never reported undriven."""
    for port, refs in instance.named.items():
        if port in cell.inputs:
            module.load(refs, instance.line)
        elif port in cell.outputs:
            module.drive(refs)
        else:
            module.uncertain.update(base for base, _ in refs)
    for k, refs in enumerate(instance.positional):
        pin = cell.order[k] if cell.order and k < len(cell.order) else None
        if pin in cell.inputs:
            module.load(refs, instance.line)
        elif pin in cell.outputs:
            module.drive(refs)
        else:
            module.uncertain.update(base for base, _ in refs)
    if instance.wildcard:
        explicit = set(instance.named)
        module.load(((pin, None) for pin in cell.inputs - explicit), instance.line)
        module.drive((pin, None) for pin in cell.outputs - explicit)


def _open_pins(
    module: _Module, instance: _Instance, cell: CellPins
) -> list[dict[str, Any]]:
    """The instance's input pins no connection names, or names empty. A
    positional connection list is trusted to cover the pins it reaches; a
    ``.*`` wildcard connects them all."""
    findings: list[dict[str, Any]] = []
    if instance.wildcard:
        return findings
    connected = set(instance.named)
    for pin in sorted(cell.inputs):
        covered = (
            pin in connected
            or bool(instance.positional)
            or any(port.startswith(f"{pin}[") for port in connected)
        )
        if not covered or pin in instance.empty:
            findings.append(_pin_finding(module, instance, pin))
    for k, refs in enumerate(instance.positional):
        if (
            cell.order
            and k < len(cell.order)
            and cell.order[k] in cell.inputs
            and not refs
        ):
            findings.append(_pin_finding(module, instance, cell.order[k]))
    return findings


def _pin_finding(module: _Module, instance: _Instance, pin: str) -> dict[str, Any]:
    return {
        "kind": "open_input_pin",
        "module": module.name,
        "instance": instance.name,
        "cell": instance.cell,
        "port": pin,
        "line": instance.line,
    }


def _undriven(module: _Module) -> list[dict[str, Any]]:
    """The nets ``module`` reads and nothing drives, one finding per net
    naming its undriven bits (every declared bit of a wholly undriven bus;
    none for a scalar or an undeclared net). Nothing for a module with a
    process: its drivers are not visible here."""
    if module.behavioural:
        return []
    undriven: dict[str, set[int]] = {}
    for base, index in module.read:
        if base in module.uncertain or (base, None) in module.driven:
            continue
        if index is None:
            rng = module.declared.get(base)
            bits = set(_bits_in_order(*rng)) if rng else set()
            missing = {bit for bit in bits if (base, bit) not in module.driven}
            if bits and not missing:
                continue
            undriven[base] = undriven.get(base, set()) | (missing or set())
            continue
        if (base, index) not in module.driven:
            undriven.setdefault(base, set()).add(index)
    findings = []
    for base in sorted(undriven):
        line = min(line for (net, _), line in module.read.items() if net == base)
        findings.append(
            {
                "kind": "undriven_net",
                "module": module.name,
                "net": base,
                "bits": sorted(undriven[base]),
                "line": line,
            }
        )
    return findings


def _undriven_outputs(module: _Module) -> list[dict[str, Any]]:
    """The output ports of ``module`` nothing drives, one finding per port
    naming its undriven bits (every declared bit of a wholly undriven bus;
    none for a scalar or an undeclared net). The same two silences as
    :func:`_undriven`: a module with a process, and a net a cell of unknown
    pin directions touches."""
    if module.behavioural:
        return []
    findings = []
    for port in sorted(module.directions):
        if module.directions[port] != "output":
            continue
        if port in module.uncertain or (port, None) in module.driven:
            continue
        rng = module.declared.get(port)
        bits = set(_bits_in_order(*rng)) if rng else set()
        missing = {bit for bit in bits if (port, bit) not in module.driven}
        if bits and not missing:
            continue
        findings.append(
            {
                "kind": "undriven_output",
                "module": module.name,
                "port": port,
                "bits": sorted(missing),
                "line": module.line,
            }
        )
    return findings


def scan_open_inputs(
    netlist_text: str,
    *,
    pin_directions: dict[str, CellPins],
    top: str | None = None,
) -> dict[str, list[Any]]:
    """The open-input findings of ``netlist_text``::

        {"open_input_pins": [{"kind", "module", "instance", "cell", "port",
                             "line"}, ...],
         "undriven_nets":   [{"kind", "module", "net", "bits", "line"}, ...],
         "unchecked_cells": [cell type, ...],
         "undriven_outputs": [{"kind", "module", "port", "bits", "line"}, ...]}

    Each list is sorted (pins by module, instance and port; nets by module
    and net; cells by name; outputs by module and port) so two scans of one
    netlist compare equal. ``line`` is the 1-based netlist line of the
    instance, of the first read of the net, or of the module for an
    undriven output. Only the modules under ``top`` are scanned -- a netlist
    that bundles several designs is judged on the one being built.
    ``unchecked_cells`` names every cell type instantiated under ``top``
    that neither ``pin_directions`` nor the netlist's own module
    definitions describe: its pins were neither checked for a connection
    nor trusted as drivers or loads. ``undriven_outputs`` is the one list
    no caller rejects on by default (module docstring).

    Never raises on the netlist text; a file this scan cannot read as
    Verilog yields four empty lists rather than a guess.
    """
    modules = parse_modules(netlist_text)
    defined = _module_pins(modules)
    open_pins: list[dict[str, Any]] = []
    undriven: list[dict[str, Any]] = []
    undriven_outputs: list[dict[str, Any]] = []
    unchecked: set[str] = set()
    for module in _reachable(modules, top):
        for instance in module.instances:
            cell = (
                defined.get(instance.cell)
                or pin_directions.get(instance.cell)
                or _GATE_PINS.get(instance.cell)
            )
            if cell is None:
                if instance.cell not in _GATE_PRIMITIVES:
                    unchecked.add(instance.cell)
                for refs in [*instance.named.values(), *instance.positional]:
                    module.uncertain.update(base for base, _ in refs)
                continue
            _bind(module, instance, cell)
            open_pins.extend(_open_pins(module, instance, cell))
        undriven.extend(_undriven(module))
        undriven_outputs.extend(_undriven_outputs(module))
    return {
        "open_input_pins": sorted(
            open_pins, key=lambda f: (f["module"], f["instance"], f["port"])
        ),
        "undriven_nets": sorted(undriven, key=lambda f: (f["module"], f["net"])),
        "unchecked_cells": sorted(unchecked),
        "undriven_outputs": sorted(
            undriven_outputs, key=lambda f: (f["module"], f["port"])
        ),
    }


def describe_finding(finding: dict[str, Any]) -> str:
    """One finding as a single line: ``module 'mid', instance 'u_leaf'
    ('leaf'), port 'b' (line 12)`` or ``module 'top', net 'w' (bits 0, 1;
    line 30)``."""
    if finding["kind"] == "open_input_pin":
        return (
            f"module '{finding['module']}', instance '{finding['instance']}' "
            f"('{finding['cell']}'), port '{finding['port']}' (line {finding['line']})"
        )
    bits = finding["bits"]
    shown = f"bits {', '.join(map(str, bits))}; " if bits else ""
    return (
        f"module '{finding['module']}', net '{finding['net']}' "
        f"({shown}line {finding['line']})"
    )


def summarize_open_inputs(
    netlist_path: str, scan: dict[str, list[Any]], *, max_items: int = FINDINGS_TEXT_MAX
) -> str:
    """``netlist '<path>' has N input pin(s) with no connection and M net(s)
    that cells read and nothing drives:``, then up to ``max_items``
    findings one per line and ``(+K more)`` when the lists are longer -- the
    shared body of the P&R rejection message and of ``klt synthesize``'s
    text output."""
    pins, nets = scan["open_input_pins"], scan["undriven_nets"]
    parts = []
    if pins:
        parts.append(f"{len(pins)} input pin(s) with no connection")
    if nets:
        parts.append(f"{len(nets)} net(s) that cells read and nothing drives")
    shown = [*pins, *nets][:max_items]
    more = len(pins) + len(nets) - len(shown)
    lines = [f"netlist '{netlist_path}' has {' and '.join(parts)}:"]
    lines += [f"  {describe_finding(finding)}" for finding in shown]
    if more > 0:
        lines.append(f"  (+{more} more)")
    return "\n".join(lines)


def liberty_pin_directions(path: str) -> dict[str, CellPins]:
    """``{cell name: CellPins}`` for every ``cell`` group of the Liberty at
    ``path``: ``pin``, ``bus`` and ``bundle`` groups by ``direction``.
    ``pg_pin`` groups are supply and never inputs. ``{}`` when the file
    cannot be read or parsed as Liberty."""
    try:
        library = parse_liberty(path)
    except (LibertyParseError, OSError, UnicodeDecodeError):
        return {}
    cells: dict[str, CellPins] = {}
    for cell in library.children("cell"):
        if not cell.args:
            continue
        inputs: set[str] = set()
        outputs: set[str] = set()
        for kind in ("pin", "bus", "bundle"):
            for group in cell.children(kind):
                if not group.args:
                    continue
                direction = group.attributes.get("direction")
                if direction == "input":
                    inputs.add(group.args[0])
                elif direction == "output":
                    outputs.add(group.args[0])
        cells[cell.args[0]] = CellPins(frozenset(inputs), frozenset(outputs))
    return cells


def cell_pins_from_lef(pins: Iterable[dict[str, Any]]) -> CellPins:
    """One LEF macro's pins, as :func:`lef_header.read_lef_header` records
    them, as a cell: ``INPUT`` pins are inputs, ``OUTPUT`` pins outputs,
    ``INOUT`` pins neither. A pin whose ``USE`` is ``POWER`` or ``GROUND``
    is supply and never an input -- gate-level netlists leave supply pins
    to the floorplan's power grid. A LEF bus (``PIN A[0]``, ``PIN A[1]``,
    ...) folds into its base name when every bit has the same direction and
    no scalar pin claims that name, since a netlist connects it as
    ``.A(bus)``."""
    inputs: set[str] = set()
    outputs: set[str] = set()
    scalars: set[str] = set()
    buses: dict[str, set[str]] = {}
    for pin in pins:
        if (pin.get("use") or "").upper() in {"POWER", "GROUND"}:
            continue
        direction = (pin.get("direction") or "").upper()
        bit = lef_bus_pin(pin["name"])
        if bit is None:
            scalars.add(pin["name"])
            if direction == "INPUT":
                inputs.add(pin["name"])
            elif direction == "OUTPUT":
                outputs.add(pin["name"])
            continue
        buses.setdefault(bit[0], set()).add(direction)
    for base, directions in buses.items():
        if base in scalars:
            continue
        if directions == {"INPUT"}:
            inputs.add(base)
        elif directions == {"OUTPUT"}:
            outputs.add(base)
    return CellPins(frozenset(inputs), frozenset(outputs))


def lef_pin_directions(path: str) -> dict[str, CellPins]:
    """``{LEF macro name: CellPins}`` for the LEF at ``path``, every macro
    through :func:`cell_pins_from_lef`. ``{}`` when the file cannot be
    read."""
    try:
        header = read_lef_header(path)
    except OSError:
        return {}
    return {
        macro["name"]: cell_pins_from_lef(macro["pins"]) for macro in header["macros"]
    }


__all__ = [
    "CellPins",
    "FINDINGS_TEXT_MAX",
    "cell_pins_from_lef",
    "describe_finding",
    "lef_pin_directions",
    "liberty_pin_directions",
    "scan_open_inputs",
    "summarize_open_inputs",
]
