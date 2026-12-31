"""What the ``klt equiv`` opaque cut's instance elaborates to on each side, and
whether the two sides match (issue #10869).

The planning pass reads ports and connections from JSON and parameter values
from RTLIL. A parameter probe supplies the instance's effective widths and
parameter types. The proof requires matching elaborated interfaces.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD, rtlil_parameters
from .equiv_opaque_pins import (
    Feedback,
    check_drivers,
    check_released,
    match_feedback,
    match_outputs,
    match_pins,
    pin_states,
)
from .equiv_opaque_ports import (
    match_indices,
    match_ports,
    match_signedness,
    port_indices,
    port_shapes,
    signed_ports,
)
from .equiv_opaque_sources import VERILOG_ATTRIBUTE
from .equiv_rtlil_names import resolve_names

#: The one-cell module the planning pass derives the macro under.
PROBE_MODULE = "__klt_opaque_probe"

#: Ports the cut can turn into module ports; an ``inout`` has no shared-free
#: or compared counterpart and is refused.
_SUPPORTED_DIRECTIONS = ("input", "output")

#: A sized RTLIL constant, printed Verilog-style in a diagnostic.
_SIZED_RE = re.compile(r"(\d+'s?)([01xz]+)")


@dataclass(frozen=True)
class Interface:
    """The cut instance on one side."""

    #: The module the instance instantiates.
    module: str
    #: ``{port: width}`` as the proof will expose it (default parameters).
    declared: dict[str, int]
    #: ``{port: (direction, width)}`` at the instance's parameter values.
    ports: dict[str, tuple[str, int]]
    #: The top-level interface after applying any request port map.
    top_ports: dict[str, tuple[str, int]]
    #: ``{parameter: RTLIL value}`` for every parameter the module declares:
    #: defaults from ``read_side``, this instance's values after the probe.
    parameters: dict[str, str]
    #: Drive states for each port bit, over the declared width.
    pins: dict[str, tuple[str, ...]]
    #: The same states for each bit of the design's own outputs.
    outputs: dict[str, tuple[str, ...]]
    feedback: Feedback
    #: The instance's RTLIL cell (header and parameter lines) when it sets
    #: or declares parameters and needs a type-preserving probe, else empty.
    probe: tuple[str, ...]
    from_verilog: bool = False
    signed: frozenset[str] = frozenset()
    #: ``{port: (start offset, ascending)}`` of the default declaration, and
    #: at the instance's parameter values.
    declared_indices: tuple[tuple[str, int, bool], ...] = ()
    indices: tuple[tuple[str, int, bool], ...] = ()
    signed_ports: frozenset[str] = frozenset()


def probe_source(*cells: tuple[str, ...]) -> str:
    """An RTLIL module holding each ``cell`` unconnected, under its instance
    name, so ``hierarchy`` derives its module from exactly these parameter
    values (issue #11639: every selected instance in one probe)."""
    body = [line for cell in cells for line in (*cell, "  end")]
    return "\n".join([f"module \\{PROBE_MODULE}", *body, "end", ""])


class DesignDump:
    """The JSON and indexed RTLIL of one planning or parameter-probe snapshot.

    ``two_state`` (issue #12039) is the request's assumption that no cut macro
    output is ever ``z`` or ``x``, so no released-value path needs checking.
    """

    def __init__(
        self, paths: tuple[str, str], label: str, *, two_state: bool = False
    ) -> None:
        json_path, self._rtlil_path = paths
        self.label = label
        self.two_state = two_state
        self.modules = load_modules(json_path, label)
        self._cells: dict[str, dict[str, list[str]]] = {}

    @cached_property
    def opaque(self) -> frozenset[str]:
        return frozenset(n for n in self.modules if _blackbox_ports(self.modules, n))

    @cached_property
    def _rtlil(self) -> dict[str, list[str]]:
        text = resolve_names(_load_text(self._rtlil_path, self.label))
        return {
            name: body.splitlines()
            for name, body in re.findall(
                r"^module (\S+)\n(.*?)^end$", text, re.M | re.S
            )
        }

    def module_lines(self, name: str) -> list[str]:
        escaped = name if name.startswith("$") else "\\" + name
        try:
            return self._rtlil[escaped]
        except KeyError as exc:
            raise EquivError(
                f"{CUT_FIELD} planning pass dumped no 'module {escaped}'"
            ) from exc

    def cell_lines(self, module: str, instance: str) -> tuple[str, ...]:
        if module not in self._cells:
            self._cells[module] = _rtlil_cells(self.module_lines(module))
        try:
            return tuple(self._cells[module]["\\" + instance])
        except KeyError as exc:
            raise EquivError(
                f"{CUT_FIELD} planning pass dumped no cell '{instance}'"
            ) from exc


def read_side(dump: DesignDump, top: str, instance: str) -> Interface:
    """The :class:`Interface` of ``instance`` in one elaborated side, with the
    ports and parameters its module has by default.

    An instance that is not there -- a misspelt name, or the name of a real
    submodule (``flatten`` has already inlined those) -- and an instance of
    anything but a declared blackbox are both request errors here, where they
    can be named, rather than later inside a proof.
    """
    modules, label = dump.modules, dump.label
    top_module: Any = modules.get(top)
    cells = top_module.get("cells") if isinstance(top_module, dict) else None
    cell = cells.get(instance) if isinstance(cells, dict) else None
    if not isinstance(cells, dict) or not isinstance(cell, dict):
        raise EquivError(
            f"{CUT_FIELD} '{instance}': no instance named '{instance}' in "
            f"{label} top '{top}' after flattening"
            f"{_opaque_instances(modules, top_module)} -- name the instance "
            "by its flattened path ('u_a.u_sram' for a nested one)"
        )
    module = str(cell.get("type"))
    ports = _blackbox_ports(modules, module)
    if ports is None:
        raise EquivError(
            f"{CUT_FIELD} '{instance}': {label} instantiates '{module}', "
            "which has no blackbox declaration -- the cut needs an instance "
            "of a module declared opaque (blackbox_verilog, blackbox_liberty "
            "or an empty stub)"
        )
    for name, other in cells.items():
        kind = other["type"]
        if kind in modules and kind not in dump.opaque:
            raise EquivError(
                f"{CUT_FIELD} '{instance}': {label} still instantiates '{name}' "
                f"('{kind}') after flattening. The proof requires a flattened top"
            )
    for name in ports:
        if f"{instance}.{name}" in top_module.get("netnames", {}):
            raise EquivError(
                f"{CUT_FIELD} '{instance}': {label} already has a wire named "
                f"'{instance}.{name}'"
            )
    declared = {name: len(port["bits"]) for name, port in ports.items()}
    connections = cell.get("connections", {})
    _refuse_wider(instance, label, module, declared, _widths(connections))
    check_drivers(top_module, instance, ports, connections, label)
    opaque = dump.opaque
    # Only a released output makes feedback something to refuse or match.
    feedback = (
        {}
        if dump.two_state
        else check_released(top_module, instance, ports, opaque, label)
    )
    top_ports = top_module.get("ports", {})
    outputs = {
        name: port["bits"]
        for name, port in top_ports.items()
        if port["direction"] != "input"
    }
    block = dump.cell_lines(top, instance)
    parameters = rtlil_parameters(dump.module_lines(module), 2)
    rtlil_parameters(block, 4)  # Refuse real overrides before RTLIL rounds them.
    return Interface(
        module=module,
        declared=declared,
        ports=port_shapes(ports),
        top_ports=port_shapes(top_ports),
        parameters=parameters,
        pins=pin_states(top_module, connections, declared, opaque),
        outputs=pin_states(top_module, outputs, _widths(outputs), opaque),
        feedback=feedback,
        probe=block if len(block) > 1 or parameters else (),
        from_verilog=VERILOG_ATTRIBUTE in modules[module]["attributes"],
        declared_indices=port_indices(ports),
        indices=port_indices(ports),
        signed_ports=signed_ports(ports),
    )


def read_elaboration(side: Interface, dump: DesignDump, instance: str) -> Interface:
    """``side`` with the ports and parameters of the module the probe derived
    from the instance's parameter values. Every override must be resolved."""
    modules, label = dump.modules, dump.label
    cell = get_cell(modules, PROBE_MODULE, instance)
    module = str(cell.get("type"))
    ports = _blackbox_ports(modules, module)
    if ports is None:
        raise EquivError(
            f"{CUT_FIELD} '{instance}': {label}'s '{side.module}' could not be "
            "elaborated at the instance's parameter values"
        )
    shapes = port_shapes(ports)
    widths = {name: width for name, (_, width) in shapes.items()}
    _refuse_wider(instance, label, side.module, side.declared, widths)
    remaining = dump.cell_lines(PROBE_MODULE, instance)
    parameters = rtlil_parameters(dump.module_lines(module), 2)
    # RTLIL prints positive 32-bit signed and unsigned module parameters as
    # the same decimal. -pwires retains the elaborated sign on the wire.
    if parameters.keys() != side.parameters.keys() or len(remaining) > 1:
        raise EquivError(
            f"{CUT_FIELD} '{instance}': {label} could not resolve every parameter "
            f"of '{side.module}'"
        )
    signed = set()
    nets = modules[module]["netnames"]
    for name in parameters:
        net = nets.get(name, {})
        if not net.get("attributes", {}).get("parameter"):
            raise EquivError(
                f"{CUT_FIELD} '{instance}': cannot establish the type of "
                f"parameter '{name}' on {label}"
            )
        if net.get("signed"):
            signed.add(name)
    return replace(
        side,
        ports=shapes,
        parameters=parameters,
        signed=frozenset(signed),
        indices=port_indices(ports),
        signed_ports=signed_ports(ports),
    )


def top_ports(path: str, top: str, label: str) -> frozenset[str]:
    """The names of the top-level ports in a design JSON."""
    module = load_modules(path, label).get(top)
    ports = module.get("ports") if isinstance(module, dict) else None
    return frozenset(ports if isinstance(ports, dict) else ())


def check_port_map(
    port_map: dict[str, str],
    originals: dict[str, str],
    sides: dict[str, dict[str, Any]],
) -> None:
    """With a cut, ``port_map`` may only rename top-level ports: renaming a
    cell would let a missing instance be supplied by another one."""
    ports = {
        label: top_ports(originals[label], side["top"], label)
        for label, side in sides.items()
    }
    for gate_name, gold_name in port_map.items():
        for label, name in (("gate", gate_name), ("gold", gold_name)):
            if name not in ports[label]:
                raise EquivError(
                    f"{CUT_FIELD}: request.port_map names '{name}', which is not "
                    f"a top-level port of {label} -- with a cut, port_map may "
                    "only rename top-level ports"
                )


def get_cell(modules: dict[str, Any], module: str, instance: str) -> dict[str, Any]:
    """The cell ``instance`` of ``module`` in a design JSON's modules, or
    ``{}``."""
    holder = modules.get(module)
    cells = holder.get("cells") if isinstance(holder, dict) else None
    cell = cells.get(instance) if isinstance(cells, dict) else None
    return cell if isinstance(cell, dict) else {}


def matching_interface(
    instance: str, interfaces: dict[str, Interface]
) -> dict[str, tuple[str, int]]:
    """The one set of ports both sides elaborate for the cut instance (gold's),
    or :class:`EquivError` naming what differs: the module, an unsupported
    port direction, a port one side lacks, a port's direction or width, a
    parameter value, or how an input pin is fed.

    Yosys cannot be relied on to notice any of these -- after the cut it
    would simply pair the same-named exposed bits that happen to line up.
    """
    gold, gate = interfaces["gold"], interfaces["gate"]
    where = f"{CUT_FIELD} '{instance}'"
    if gold.module != gate.module:
        raise EquivError(
            f"{where}: gold instantiates '{gold.module}' "
            f"but gate instantiates '{gate.module}' -- the cut assumes the "
            "same macro on both sides"
        )
    for label, side in interfaces.items():
        for name, (direction, _) in sorted(side.ports.items()):
            if direction not in _SUPPORTED_DIRECTIONS:
                raise EquivError(
                    f"{where}: {direction} port '{name}' on "
                    f"{label} ('{gold.module}') -- the cut supports input and "
                    "output ports only"
                )
    match_ports(where, gold.ports, gate.ports)
    match_signedness(where, gold.signed_ports, gate.signed_ports)
    match_ports(f"{where}: top-level interface", gold.top_ports, gate.top_ports)
    if gold.declared != gate.declared:
        raise EquivError(f"{where}: the default widths exposed on gold and gate differ")
    _match_parameters(instance, gold, gate)
    match_indices(
        instance,
        (gold.declared_indices, gate.declared_indices),
        (gold.indices, gate.indices),
    )
    match_feedback(instance, gold.feedback, gate.feedback)
    match_pins(instance, gold.ports, gold.pins, gate.pins)
    match_outputs(instance, gold.outputs, gate.outputs)
    return gold.ports


def _match_parameters(instance: str, gold: Interface, gate: Interface) -> None:
    for name in sorted(gold.parameters.keys() | gate.parameters.keys()):
        gold_value = gold.parameters.get(name)
        gate_value = gate.parameters.get(name)
        if gold_value != gate_value:
            raise EquivError(
                f"{CUT_FIELD} '{instance}': parameter '{name}' of "
                f"'{gold.module}' is {_shown_parameter(gold_value)} on gold but "
                f"{_shown_parameter(gate_value)} on gate -- the cut assumes the "
                "same macro on both sides. Values are compared as elaborated, "
                "with their width and signedness (a macro can observe both): "
                "write an override the same way on both sides"
            )
        if (name in gold.signed) != (name in gate.signed):
            raise EquivError(
                f"{CUT_FIELD} '{instance}': parameter '{name}' of '{gold.module}' "
                "differs in signedness"
            )


def _shown_parameter(value: str | None) -> str:
    """``value`` as the parameter-mismatch message prints it."""
    if value is None:
        return "not declared or set"
    sized = _SIZED_RE.fullmatch(value)
    return f"{sized[1]}b{sized[2]}" if sized else value


def _refuse_wider(
    instance: str,
    label: str,
    module: str,
    declared: dict[str, int],
    widths: dict[str, int],
) -> None:
    """Refuse an instance port wider than the proof will expose: for a
    parameterized width (``[W-1:0]``) Yosys sizes the connection to the
    instance's parameters but ``expose`` uses the module's default, so the
    extra bits would silently drop out of the comparison."""
    for name, width in sorted(widths.items()):
        if name in declared and width > declared[name]:
            raise EquivError(
                f"{CUT_FIELD} '{instance}': port '{name}' is {width} "
                f"bits wide on {label}'s instance, but '{module}' declares it "
                f"{declared[name]} wide at its default parameter values -- "
                "the cut exposes only the declared bits, so the rest would not "
                "be compared. Declare the width the instance uses as the "
                "parameter's default"
            )


def _widths(connections: dict[str, list[Any]]) -> dict[str, int]:
    return {name: len(bits) for name, bits in connections.items()}


def _opaque_instances(modules: dict[str, Any], top_module: Any) -> str:
    """``"; instances of a declared blackbox there: 'a', 'b'"`` for the
    missing-instance message -- the names the request could have meant --
    or ``""`` when there is none to suggest."""
    cells = top_module.get("cells") if isinstance(top_module, dict) else None
    if not isinstance(cells, dict):
        return ""
    names = sorted(
        name
        for name, cell in cells.items()
        if isinstance(cell, dict) and _blackbox_ports(modules, cell.get("type"))
    )
    if not names:
        return ""
    return "; instances of a declared blackbox there: " + ", ".join(
        f"'{name}'" for name in names
    )


def _blackbox_ports(modules: dict[str, Any], name: Any) -> dict[str, Any] | None:
    """The ``ports`` of the module ``name`` in a Yosys design JSON when it is a
    blackbox with ports, else ``None`` -- for any input shape, including a
    design that does not define the module at all.

    The attribute's *value* decides: ``(* blackbox = 0 *)`` is a module with
    real logic, which the cut must not discard."""
    module = modules.get(name)
    if not isinstance(module, dict) or not isinstance(module.get("attributes"), dict):
        return None
    flag = str(module["attributes"].get("blackbox", ""))
    if set(flag) - {"0", "1"} or "1" not in flag:
        return None
    ports = module.get("ports")
    return ports if isinstance(ports, dict) and ports else None


def _load_text(path: str, label: str) -> str:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, ValueError) as exc:
        raise EquivError(
            f"{CUT_FIELD} planning pass wrote no readable design dump "
            f"for {label} ({exc})"
        ) from exc


def load_modules(path: str, label: str) -> dict[str, Any]:
    """The ``modules`` of a design JSON, ``{}`` for any other shape."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as exc:
        raise EquivError(
            f"{CUT_FIELD} planning pass wrote no readable design JSON "
            f"for {label} ({exc})"
        ) from exc
    modules = document.get("modules") if isinstance(document, dict) else None
    return modules if isinstance(modules, dict) else {}


def _rtlil_cells(module: list[str]) -> dict[str, list[str]]:
    """Index each cell's header and parameter lines within an RTLIL module."""
    cells: dict[str, list[str]] = {}
    block: list[str] = []
    for line in module:
        if line.startswith("  cell "):
            block = cells[line.split()[-1]] = [line]
        elif line == "  end":
            block = []
        elif block and line.startswith("    parameter "):
            block.append(line)
    return cells


def verify_cut_ports(
    module: dict[str, Any], instance: str, label: str, iface: Interface
) -> None:
    """Check every proof port on the optimized design that will be stashed."""
    if instance in module.get("cells", {}):
        raise EquivError(f"{CUT_FIELD} '{instance}': the cell remains on {label}")
    exposed = module.get("ports", {})
    for name, (direction, _) in iface.ports.items():
        pin = f"{instance}.{name}"
        expected = ("output" if direction == "input" else "input", iface.declared[name])
        port = exposed.get(pin, {})
        if (port.get("direction"), len(port.get("bits", ()))) != expected:
            raise EquivError(
                f"{CUT_FIELD} '{instance}': {label} lacks the expected "
                f"{expected[1]}-bit {expected[0]} '{pin}' after the cut"
            )
