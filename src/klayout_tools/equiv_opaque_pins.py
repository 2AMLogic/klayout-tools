"""How each bit the ``klt equiv`` opaque cut compares is fed, on each side
(issue #10869).

``expose -evert`` turns the instance's inputs into outputs the two-state proof
compares, beside the design's own outputs, and its outputs into shared binary
inputs. Inspect the elaborated design before the cut can hide an open bit, a
conditional high-impedance or unknown value, a second driver, or logic that
tells a released macro output from a 0 or 1.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_decode import deciding_ports, is_register, mux_defined
from .equiv_opaque_parameters import CUT_FIELD, TWO_STATE_HINT

#: Cells that drive their output only while enabled.
_TRISTATE_CELLS = ("$tribuf", "$_TBUF_")


# Operations whose outputs are binary for binary operands. For sequential
# cells the reset values are operands too. Other operations need their own
# definedness check (e.g. a division by zero is X even with binary inputs).
_BINARY_CELLS = frozenset(
    """
    $not $pos $buf $neg $and $or $xor $xnor $reduce_and $reduce_or
    $reduce_xor $reduce_xnor $reduce_bool $shl $shr $sshl $sshr $shift
    $lt $le $eq $ne $eqx $nex $ge $gt $add $sub $mul $logic_not
    $logic_and $logic_or $concat $mux $bmux $bwmux $bweqx $demux
    $_AOI3_ $_OAI3_ $_AOI4_ $_OAI4_
    $_BUF_ $_NOT_ $_AND_ $_NAND_ $_OR_ $_NOR_ $_XOR_ $_XNOR_ $_ANDNOT_
    $_ORNOT_ $_MUX_ $_NMUX_ $_MUX4_ $_MUX8_ $_MUX16_
    """.split()
)


def check_drivers(
    top_module: dict[str, Any],
    instance: str,
    ports: dict[str, Any],
    connections: dict[str, list[Any]],
    label: str,
) -> None:
    """Check distinct drivers while assignments are still directional buffers."""
    drivers = _driver_counts(top_module)
    for name, port in ports.items():
        if port["direction"] == "output":
            for index, bit in enumerate(connections.get(name, ())):
                # JSON shares bit IDs for aliases and uses strings for
                # constants. Count before expose or opt can lose a driver.
                if isinstance(bit, str) or drivers[bit] > 1:
                    raise EquivError(
                        f"{CUT_FIELD} '{instance}': output '{name}' bit {index} "
                        f"on {label} shares its net with another driver; "
                        "the cut needs the macro to drive this net alone"
                    )

    # Even an unused multi-driver wire can short its source nets together
    # when Yosys eliminates aliases (e.g. assign unused=d; assign unused=r).
    conflicts = {bit for bit, count in drivers.items() if count > 1}
    if conflicts:
        for name, net in top_module["netnames"].items():
            for index, bit in enumerate(net["bits"]):
                if bit in conflicts:
                    raise EquivError(
                        f"{CUT_FIELD} '{instance}': {label} net '{name}' bit {index} "
                        "has conflicting drivers. The cut requires a single driver "
                        "per net before Yosys resolves aliases"
                    )
        raise EquivError(f"{CUT_FIELD} '{instance}': conflicting drivers on {label}")


def _driver_counts(top_module: dict[str, Any]) -> Counter[Any]:
    drivers = Counter(_top_inputs(top_module))
    for cell in top_module["cells"].values():
        for name, bits in cell.get("connections", {}).items():
            if cell["port_directions"][name] != "input":
                drivers.update(bit for bit in bits if isinstance(bit, int))
    return drivers


def _top_inputs(top_module: dict[str, Any]) -> Iterator[Any]:
    return (
        bit
        for port in top_module.get("ports", {}).values()
        if port.get("direction") != "output"
        for bit in port["bits"]
    )


_Cell = tuple[str, list[Any], list[Any]]
Feedback = dict[tuple[str, int], tuple[str, int]]


def pin_states(
    top_module: dict[str, Any],
    connections: dict[str, list[Any]],
    declared: dict[str, int],
    opaque: frozenset[str],
) -> dict[str, tuple[str, ...]]:
    """How each declared bit of the instance is fed: ``"driven"`` (a constant
    0/1, a top input or some cell's output), ``"x"``, ``"open"`` (not
    connected, ``z``, or a net nothing drives), ``"floating"`` (logic that
    a ``z``, an undriven net or a tristate buffer feeds), or ``"unknown"``
    (logic that can receive an ``x``).

    ``opaque`` names the blackbox module types, which neither float nor pass
    floating on: their outputs are not functions of anything known.
    """
    raw_cells = list(top_module.get("cells", {}).values())
    roots = _wire_sources(raw_cells)
    inputs = set(_top_inputs(top_module))
    logic = [cell for cell in raw_cells if cell["type"] != "$_BUF_"]
    decoders = _decoders(logic, roots)
    cells = [_cell_bits(cell, roots, decoders) for cell in logic]
    driven = {bit for _, _, outputs in cells for bit in outputs}
    transparent = [cell for cell in cells if cell[0] not in opaque]
    sourced = driven | inputs
    undriven = {
        bit
        for _, read, _ in transparent
        for bit in read
        if isinstance(bit, int) and bit not in sourced
    }
    floating = _downstream(
        transparent, undriven | _initial_bits(top_module, "z", roots) | {"z"}
    )
    unknown = _downstream(transparent, _initial_bits(top_module, "x", roots) | {"x"})

    def state(bit: Any) -> str:
        bit = roots.get(bit, bit)
        if bit in ("0", "1"):
            return "driven"
        if bit == "x":
            return "x"
        if bit == "z" or bit in undriven:
            return "open"
        if bit in floating:
            return "floating"
        if bit in unknown:
            return "unknown"
        if bit in driven or bit in inputs:
            return "driven"
        return "open"

    pins: dict[str, tuple[str, ...]] = {}
    for name, width in declared.items():
        bits = list(connections.get(name, ()))[:width]
        pins[name] = tuple(map(state, bits)) + ("open",) * (width - len(bits))
    return pins


def _wire_sources(cells: list[dict[str, Any]]) -> dict[Any, Any]:
    """Resolve single-driver assignment chains after checking for conflicts.

    A pin tied to Z through wire aliases is still statically open. A cycle
    of aliases with no external driver is also open.
    """
    source = {
        output: cell["connections"]["A"][0]
        for cell in cells
        if cell["type"] == "$_BUF_"
        for output in cell["connections"]["Y"]
        if isinstance(output, int)
    }
    roots: dict[Any, Any] = {}
    for bit in source:
        chain: set[Any] = set()
        while bit in source and bit not in roots and bit not in chain:
            chain.add(bit)
            bit = source[bit]
        roots.update(dict.fromkeys(chain, "z" if bit in chain else roots.get(bit, bit)))
    return roots


def _resolved(cell: dict[str, Any], roots: dict[Any, Any]) -> dict[str, list[Any]]:
    return {
        name: [roots.get(bit, bit) for bit in bits]
        for name, bits in cell.get("connections", {}).items()
    }


def _decoders(cells: list[dict[str, Any]], roots: dict[Any, Any]) -> dict[Any, _Cell]:
    """``{bit: (type, A, B)}`` for the compares that can drive a mux select."""
    decoders: dict[Any, _Cell] = {}
    for cell in cells:
        if cell["type"] in ("$eq", "$eqx", "$logic_not", "$logic_or") or cell[
            "type"
        ] in ("$reduce_or", "$reduce_bool"):
            ports = _resolved(cell, roots)
            decoded = (cell["type"], ports["A"], ports.get("B", []))
            decoders[ports["Y"][0]] = decoded
    return decoders


def _cell_bits(
    cell: dict[str, Any], roots: dict[Any, Any], decoders: dict[Any, _Cell]
) -> _Cell:
    """A cell's ``(type, input bits, driven bits)``; constants drive nothing."""
    directions = cell.get("port_directions", {})
    connections = _resolved(cell, roots)
    parameters = cell.get("parameters", {})
    kind = str(cell.get("type"))
    one_hot = False
    if kind in ("$mux", "$pmux"):
        one_hot, exhaustive = mux_defined(connections.get("S", []), decoders)
        if exhaustive:  # A full 'case' leaves an 'x' default nothing selects.
            connections["A"] = [bit for bit in connections["A"] if bit != "x"]
    read: list[Any] = []
    written: list[Any] = []
    for name, bits in connections.items():
        if directions.get(name) == "input":
            read += bits
        else:
            written += [bit for bit in bits if isinstance(bit, int)]
    # Memory read clocks and their stored reset/init words may contain
    # placeholders for inactive features. Ordinary flop reset values are
    # treated conservatively as possible data.
    if kind == "$mem_v2":
        read = _memory_inputs(connections, directions, parameters)
    elif kind in _TRISTATE_CELLS:
        read.append("z")
    elif kind == "$pmux":
        read.extend([] if one_hot else ["x"])
    elif not _binary_output(kind, connections, parameters):
        read.append("x")
    stored = parameters.get("ARST_VALUE", "") + parameters.get("SRST_VALUE", "")
    read.extend(value for value in ("x", "z") if value in stored)
    return kind, read, written


def _binary_output(
    kind: str, connections: dict[str, list[Any]], parameters: dict[str, str]
) -> bool:
    if kind in ("$div", "$divfloor", "$mod", "$modfloor"):
        return "1" in connections["B"]  # At least one set bit excludes zero.
    if kind != "$shiftx":
        return kind in _BINARY_CELLS or is_register(kind)
    # A variable part-select fills out-of-bounds bits with X. Bound its
    # highest selected bit, including the width of a multi-bit result.
    index = connections["B"]
    if int(parameters["B_SIGNED"], 2) and index[-1] != "0":
        return False
    return _max_unsigned(index) + len(connections["Y"]) <= len(connections["A"])


def _max_unsigned(bits: list[Any]) -> int:
    return sum(1 << i for i, bit in enumerate(bits) if bit != "0")


def _read_addresses_defined(
    connections: dict[str, list[Any]], parameters: dict[str, str]
) -> bool:
    """Every possible read address must select a word within the declared range."""
    width = int(parameters["ABITS"], 2)
    offset = int(parameters["OFFSET"], 2)
    stop = offset + int(parameters["SIZE"], 2)
    addresses = connections["RD_ADDR"]
    if not addresses:
        return True
    for start in range(0, len(addresses), width):
        address = addresses[start : start + width]
        minimum = sum(1 << i for i, bit in enumerate(address) if bit == "1")
        if minimum < offset or _max_unsigned(address) >= stop:
            return False
    return True


def _memory_inputs(
    connections: dict[str, list[Any]],
    directions: dict[str, str],
    parameters: dict[str, str],
) -> list[Any]:
    """Include memory contents and the values of active clock and reset ports."""
    clocks = {
        "RD_CLK": parameters["RD_CLK_ENABLE"],
        "WR_CLK": parameters["WR_CLK_ENABLE"],
    }
    read = [
        bit
        for name, bits in connections.items()
        if directions[name] == "input"
        for index, bit in enumerate(bits)
        if name not in clocks or clocks[name][-1 - index] == "1"
    ]
    width = int(parameters["WIDTH"], 2)
    stored = parameters["INIT"]
    for name, enables in (
        ("RD_INIT_VALUE", reversed(clocks["RD_CLK"])),
        ("RD_ARST_VALUE", connections["RD_ARST"]),
        ("RD_SRST_VALUE", connections["RD_SRST"]),
    ):
        words = parameters[name]
        for index, enable in enumerate(enables, start=1):
            if enable != "0":
                end = len(words) - (index - 1) * width
                stored += words[end - width : end]
    read.extend(value for value in ("x", "z") if value in stored)
    if "1" in parameters["RD_COLLISION_X_MASK"] or not _read_addresses_defined(
        connections, parameters
    ):
        read.append("x")
    return read


def _initial_bits(
    module: dict[str, Any], state: str, roots: dict[Any, Any]
) -> set[Any]:
    """Yosys puts a register's initial value on its Q net, MSB first."""
    return {
        roots.get(bit, bit)
        for net in module.get("netnames", {}).values()
        for bit, value in zip(
            net["bits"],
            reversed(net.get("attributes", {}).get("init", "")),
            strict=False,
        )
        if value == state
    }


def _downstream(cells: list[_Cell], sources: set[Any]) -> set[Any]:
    """All bits a source can reach. Visit each cell once, including around feedback."""
    readers: dict[Any, list[int]] = {}
    for index, (_, read, _) in enumerate(cells):
        for bit in read:
            readers.setdefault(bit, []).append(index)
    affected = sources.copy()
    pending = list(sources)
    visited: set[int] = set()
    while pending:
        for index in readers.get(pending.pop(), ()):
            if index in visited:
                continue
            visited.add(index)
            for bit in cells[index][2]:
                if bit not in affected:
                    affected.add(bit)
                    pending.append(bit)
    return affected


def _transparent(
    cells: dict[str, Any], roots: dict[Any, Any], opaque: frozenset[str]
) -> list[_Cell]:
    """The cells an unknown value passes through changed: everything but
    assignments (already resolved) and declared macros, whose outputs are
    not functions of anything known."""
    transparent: list[_Cell] = []
    for cell in cells.values():
        if cell["type"] != "$_BUF_" and cell["type"] not in opaque:
            read: list[Any] = []
            written: list[Any] = []
            for name, bits in _resolved(cell, roots).items():
                (read if cell["port_directions"][name] == "input" else written).extend(
                    bits
                )
            transparent.append((str(cell["type"]), read, written))
    return transparent


def check_released(
    top_module: dict[str, Any],
    instance: str,
    ports: dict[str, Any],
    opaque: frozenset[str],
    label: str,
) -> Feedback:
    """Refuse observable X/Z decisions and record direct output-to-input wires.

    The cut shares binary values, but the real macro can observe X/Z on its
    inputs and act on those values. Only matching direct feedback preserves
    those values without requiring a four-state proof of the intervening logic.
    """
    cells = top_module["cells"]
    roots = _wire_sources(list(cells.values()))
    resolved = {name: _resolved(cell, roots) for name, cell in cells.items()}
    transparent = _transparent(cells, roots, opaque)
    output_bits = {
        bit: (name, index)
        for name, port in ports.items()
        if port["direction"] == "output"
        for index, bit in enumerate(resolved[instance].get(name, ()))
    }
    released = _downstream(transparent, set(output_bits))
    _check_released_decisions(cells, resolved, released, instance, label)
    feedback: Feedback = {}
    for name, port in sorted(ports.items()):
        if port["direction"] != "input":
            continue
        for index, bit in enumerate(resolved[instance].get(name, ())):
            if bit in output_bits:
                feedback[name, index] = output_bits[bit]
            elif bit in released:
                raise EquivError(
                    f"{CUT_FIELD} '{instance}': on {label}, a macro output reaches "
                    f"input '{name}' bit {index} through logic. The macro may "
                    "observe a released ('z') or unknown value there, which "
                    "the two-state proof cannot compare. Use matching direct "
                    f"feedback wiring or remove the cut{TWO_STATE_HINT}"
                )
    return feedback


def _check_released_decisions(
    cells: dict[str, Any],
    resolved: dict[str, dict[str, list[Any]]],
    released: set[Any],
    instance: str,
    label: str,
) -> None:
    for cell_name, cell in cells.items():
        what, decides = deciding_ports(cell_name, cell)
        used = resolved[cell_name]
        if any(bit in released for name in decides for bit in used.get(name, ())):
            source = cell.get("attributes", {}).get("src", "")
            raise EquivError(
                f"{CUT_FIELD} '{instance}': on {label}, a macro output reaches "
                f"{what}{f' at {source}' if source else ''}. A released ('z') or "
                "unknown macro output can decide it differently from any 0 or "
                "1, which the two-state proof cannot model. Use logic "
                "operators, '==' or '?:' on the macro's outputs instead"
                f"{TWO_STATE_HINT}"
            )


def match_feedback(instance: str, gold: Feedback, gate: Feedback) -> None:
    """A wire feeding back into the macro must preserve the same output bit."""
    for name, index in sorted(gold.keys() | gate.keys()):
        if gold.get((name, index)) != gate.get((name, index)):
            raise EquivError(
                f"{CUT_FIELD} '{instance}': input '{name}' bit {index} has "
                "different direct feedback on gold and gate. Connect it to the "
                "same macro output bit on both sides or remove the cut"
            )


def _refuse_undefined(where: str, label: str, state: str) -> None:
    if state == "floating":
        raise EquivError(
            f"{where} is fed on {label} through a tristate, 'z' or undriven net "
            "-- the two-state proof cannot tell when it floats, so it cannot "
            "compare it. Drive it with logic that always has a value"
        )
    if state == "unknown":
        raise EquivError(
            f"{where} is fed on {label} through logic that can produce an "
            "unknown 'x' -- the two-state proof cannot compare it. Drive it "
            "with a defined value"
        )


def match_pins(
    instance: str,
    ports: dict[str, tuple[str, int]],
    gold: dict[str, tuple[str, ...]],
    gate: dict[str, tuple[str, ...]],
) -> None:
    """Refuse conditional floating or unknown pins and mismatched static drives."""
    for name, (direction, width) in sorted(ports.items()):
        if direction != "input":
            continue
        states = zip(gold[name][:width], gate[name][:width], strict=True)
        for bit, (gold_state, gate_state) in enumerate(states):
            where = f"{CUT_FIELD} '{instance}': input '{name}' bit {bit}"
            _refuse_undefined(where, "gold", gold_state)
            _refuse_undefined(where, "gate", gate_state)
            if gold_state != gate_state:
                raise EquivError(
                    f"{where} is {gold_state} on gold but {gate_state} on gate "
                    "-- the cut would tie an open or x input to a constant and "
                    "hide the difference. Connect the pin the same way on both "
                    "sides"
                )


def match_outputs(
    instance: str,
    gold: dict[str, tuple[str, ...]],
    gate: dict[str, tuple[str, ...]],
) -> None:
    """Check drives on the top-level outputs after matching both interfaces."""
    for name in sorted(gold):
        states = zip(gold[name], gate[name], strict=True)
        for bit, (gold_state, gate_state) in enumerate(states):
            where = f"{CUT_FIELD} '{instance}': design output '{name}' bit {bit}"
            _refuse_undefined(where, "gold", gold_state)
            _refuse_undefined(where, "gate", gate_state)
            if gold_state != gate_state:
                raise EquivError(
                    f"{where} is {gold_state} on gold but {gate_state} on gate -- "
                    "the cut cannot compare an open or x bit with a driven one"
                )
