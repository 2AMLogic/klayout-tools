"""What the ``klt equiv`` opaque cut's instance elaborates to on each side, and
whether the two sides match (issue #10869).

The cut assumes the same macro on both sides and compares the instance's pins,
so a match has to be established on what is *elaborated*, not on what the
blackbox declares by default: a dependent parameter default, the width of a
parameter or port that follows an override, and a pin left open are all
invisible in the declaration. Equality that cannot be established is refused.

:func:`read_side` reads one side from the planning pass's design dumps (JSON
for structure and RTLIL for parameter values). The elaborated parameter wires
supply signedness. :func:`read_elaboration` replaces the declared ports and
parameters with those of the module derived from the instance's own parameter
values. :func:`matching_interface` compares the two sides.

The Yosys runs themselves are handled by ``equiv_opaque``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD, rtlil_parameters
from .equiv_opaque_pins import (
    check_drivers,
    check_released,
    match_outputs,
    match_pins,
    pin_states,
)
from .equiv_opaque_sources import VERILOG_ATTRIBUTE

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
    #: ``{parameter: RTLIL value}`` at the instance's parameter values.
    parameters: dict[str, str]
    #: Drive states for each port bit, over the declared width.
    pins: dict[str, tuple[str, ...]]
    #: The same states for each bit of the design's own outputs.
    outputs: dict[str, tuple[str, ...]]
    #: The instance's RTLIL cell (header and parameter lines) when it sets
    #: or declares parameters and needs a type-preserving probe, else empty.
    probe: tuple[str, ...]
    from_verilog: bool = False
    signed: frozenset[str] = frozenset()
    #: ``{port: (start offset, ascending)}`` of the default declaration, and
    #: at the instance's parameter values.
    declared_indices: tuple[tuple[str, int, bool], ...] = ()
    indices: tuple[tuple[str, int, bool], ...] = ()


def probe_source(cell: tuple[str, ...]) -> str:
    """An RTLIL module holding only ``cell``, unconnected, so ``hierarchy``
    derives its module from exactly these parameter values."""
    return "\n".join([f"module \\{PROBE_MODULE}", *cell, "  end", "end", ""])


def read_side(
    json_path: str, rtlil_path: str, top: str, instance: str, label: str
) -> Interface:
    """The :class:`Interface` of ``instance`` in one elaborated side, with the
    ports and parameters its module has by default.

    An instance that is not there -- a misspelt name, or the name of a real
    submodule (``flatten`` has already inlined those) -- and an instance of
    anything but a declared blackbox are both request errors here, where they
    can be named, rather than later inside a proof.
    """
    modules = _load_modules(json_path, label)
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
        if kind in modules and _blackbox_ports(modules, kind) is None:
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
    opaque = frozenset(n for n in modules if _blackbox_ports(modules, n) is not None)
    check_released(top_module, instance, ports, connections, opaque, label)
    outputs = {
        name: port["bits"]
        for name, port in top_module.get("ports", {}).items()
        if port["direction"] != "input"
    }
    rtlil = _load_text(rtlil_path, label)
    block = _rtlil_cell(_rtlil_module(rtlil, top), instance)
    parameters = rtlil_parameters(_rtlil_module(rtlil, module), 2)
    rtlil_parameters(block, 4)  # Refuse real overrides before RTLIL rounds them.
    return Interface(
        module=module,
        declared=declared,
        ports=_port_shapes(ports),
        parameters=parameters,
        pins=pin_states(top_module, connections, declared, opaque),
        outputs=pin_states(top_module, outputs, _widths(outputs), opaque),
        probe=block if len(block) > 1 or parameters else (),
        from_verilog=VERILOG_ATTRIBUTE in modules[module]["attributes"],
        declared_indices=_port_indices(ports),
        indices=_port_indices(ports),
    )


def read_elaboration(
    side: Interface, json_path: str, rtlil_path: str, instance: str, label: str
) -> Interface:
    """``side`` with the ports and parameters of the module the probe derived
    from the instance's parameter values. Every override must be resolved."""
    modules = _load_modules(json_path, label)
    cell = get_cell(modules, PROBE_MODULE, instance)
    module = str(cell.get("type"))
    ports = _blackbox_ports(modules, module)
    if ports is None:
        raise EquivError(
            f"{CUT_FIELD} '{instance}': {label}'s '{side.module}' could not be "
            "elaborated at the instance's parameter values"
        )
    shapes = _port_shapes(ports)
    widths = {name: width for name, (_, width) in shapes.items()}
    _refuse_wider(instance, label, side.module, side.declared, widths)
    rtlil = _load_text(rtlil_path, label)
    remaining = _rtlil_cell(_rtlil_module(rtlil, PROBE_MODULE), instance)
    parameters = rtlil_parameters(_rtlil_module(rtlil, module), 2)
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
        indices=_port_indices(ports),
    )


def top_ports(path: str, top: str, label: str) -> frozenset[str]:
    """The names of the top-level ports in a design JSON."""
    module = _load_modules(path, label).get(top)
    ports = module.get("ports") if isinstance(module, dict) else None
    return frozenset(ports if isinstance(ports, dict) else ())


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
    if gold.module != gate.module:
        raise EquivError(
            f"{CUT_FIELD} '{instance}': gold instantiates '{gold.module}' "
            f"but gate instantiates '{gate.module}' -- the cut assumes the "
            "same macro on both sides"
        )
    for label, side in interfaces.items():
        for name, (direction, _) in sorted(side.ports.items()):
            if direction not in _SUPPORTED_DIRECTIONS:
                raise EquivError(
                    f"{CUT_FIELD} '{instance}': {direction} port '{name}' on "
                    f"{label} ('{gold.module}') -- the cut supports input and "
                    "output ports only"
                )
    _match_ports(instance, gold.ports, gate.ports)
    if gold.declared != gate.declared:
        raise EquivError(
            f"{CUT_FIELD} '{instance}': the default widths exposed on gold "
            "and gate differ"
        )
    _match_parameters(instance, gold, gate)
    _match_indices(instance, gold, gate)
    match_pins(instance, gold.ports, gold.pins, gate.pins)
    match_outputs(instance, gold.outputs, gate.outputs)
    return gold.ports


def _match_ports(
    instance: str,
    gold: dict[str, tuple[str, int]],
    gate: dict[str, tuple[str, int]],
) -> None:
    for name in sorted(gold.keys() | gate.keys()):
        if name not in gold or name not in gate:
            present, absent = ("gate", "gold") if name in gate else ("gold", "gate")
            raise EquivError(
                f"{CUT_FIELD} '{instance}': {present} declares port '{name}', "
                f"which {absent} does not"
            )
        difference = _port_difference(name, gold[name], gate[name])
        if difference:
            raise EquivError(f"{CUT_FIELD} '{instance}': {difference}")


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


def _match_indices(instance: str, gold: Interface, gate: Interface) -> None:
    """Refuse equal-width ports whose bits are numbered differently: pins are
    paired by position, and a macro names them by index."""
    for gold_layout, gate_layout in (
        (gold.declared_indices, gate.declared_indices),
        (gold.indices, gate.indices),
    ):
        for gold_port, gate_port in zip(gold_layout, gate_layout, strict=True):
            if gold_port != gate_port:
                raise EquivError(
                    f"{CUT_FIELD} '{instance}': port '{gold_port[0]}' numbers its "
                    f"bits differently -- {_shown_index(gold_port)} on gold but "
                    f"{_shown_index(gate_port)} on gate. Declare the same range "
                    "on both sides"
                )


def _shown_index(port: tuple[str, int, bool]) -> str:
    _, offset, ascending = port
    return f"{'ascending' if ascending else 'descending'} from offset {offset}"


def _port_difference(
    name: str, gold: tuple[str, int], gate: tuple[str, int]
) -> str | None:
    """Why the two sides' port ``name`` disagrees -- direction or width -- or
    ``None`` when they match."""
    (gold_direction, gold_width), (gate_direction, gate_width) = gold, gate
    if gold_direction != gate_direction:
        return (
            f"port '{name}' is {_article(gold_direction)} on gold but "
            f"{_article(gate_direction)} on gate"
        )
    if gold_width != gate_width:
        plural = "" if gold_width == 1 else "s"
        return (
            f"port '{name}' is {gold_width} bit{plural} wide on gold but "
            f"{gate_width} on gate"
        )
    return None


def _article(direction: str) -> str:
    """``"an input"`` / ``"an output"`` for the direction-mismatch message."""
    return f"an {direction}" if direction[0] in "aeiou" else f"a {direction}"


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


def _port_shapes(ports: dict[str, Any]) -> dict[str, tuple[str, int]]:
    return {
        name: (port["direction"], len(port["bits"])) for name, port in ports.items()
    }


def _port_indices(ports: dict[str, Any]) -> tuple[tuple[str, int, bool], ...]:
    return tuple(
        (name, int(port.get("offset", 0)), bool(port.get("upto", 0)))
        for name, port in sorted(ports.items())
    )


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


def _load_modules(path: str, label: str) -> dict[str, Any]:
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


def _rtlil_module(rtlil: str, name: str) -> list[str]:
    """The body lines of the module ``name`` (its design-JSON spelling) in an
    RTLIL dump. A module that is not there is an error: reading it as one
    without parameters would let two sides match unexamined."""
    header = f"module {name if name.startswith('$') else chr(92) + name}"
    lines = rtlil.split("\n")
    if header not in lines:
        raise EquivError(f"{CUT_FIELD} planning pass dumped no '{header}'")
    body = lines[lines.index(header) + 1 :]
    return body[: body.index("end")] if "end" in body else body


def _rtlil_cell(module: list[str], instance: str) -> tuple[str, ...]:
    """The header and ``parameter`` lines of the cell ``instance`` in an RTLIL
    module body; a cell that is not there is an error, as above."""
    block: list[str] = []
    for line in module:
        if line.startswith("  cell ") and line.split()[-1] == f"\\{instance}":
            block.append(line)
        elif block:
            if line == "  end":
                break
            if line.startswith("    parameter "):
                block.append(line)
    if not block:
        raise EquivError(f"{CUT_FIELD} planning pass dumped no cell '{instance}'")
    return tuple(block)


def verify_cut_ports(
    path: str, top: str, instance: str, label: str, iface: Interface
) -> None:
    """Check every proof port on the optimized design that will be stashed."""
    module = _load_modules(path, label).get(top, {})
    if instance in module.get("cells", {}):
        raise EquivError(f"{CUT_FIELD} '{instance}': the cell remains on {label}")
    exposed = _port_shapes(module.get("ports", {}))
    for name, (direction, _) in iface.ports.items():
        pin = f"{instance}.{name}"
        expected = ("output" if direction == "input" else "input", iface.declared[name])
        if exposed.get(pin) != expected:
            raise EquivError(
                f"{CUT_FIELD} '{instance}': {label} lacks the expected "
                f"{expected[1]}-bit {expected[0]} '{pin}' after the cut"
            )
