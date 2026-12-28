"""The register map of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185).

:func:`plan` turns the Yosys JSON export of the two prepared modules into
``(gold, gate, pairs)`` -- the total, one-to-one register correspondence the
proof needs -- or into the reason the pair is unsupported. Two registers
correspond when a *stable* public name aliases both Q nets: a name that is
not private and has no auto-generated ``_<n>_`` hierarchy component, i.e. a
name that comes from the design rather than from the mapper. Each pair must
have the same flip-flop type and input ports and compatible ``init`` values,
and the primary interfaces must be identical. The map is only a hint for the
SAT proof: a wrong hint fails to prove, it cannot prove something false.

A flattened netlist commonly spells hierarchy with ``/`` where this engine's
own preparation writes ``.`` (``u_c/q`` vs ``u_c.q``, issue #11218). The map
is built from the exact names first; only when those leave it unusable is it
built again with every ``/`` read as ``.``, and only a total one-to-one map
from that second attempt is used, recorded as such.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from .equiv_transition_miter import FF_TYPE_RE, Plan, Register

#: State this proof does not model, formal cells and identity cells, coarse
#: and ``simplemap`` form alike: their presence makes the pair unsupported.
_UNSUPPORTED_RE = re.compile(
    r"^\$(?:dff|adff|sdff|aldff|dlatch|adlatch|sr|ff|mem|fsm|any|all|assert|"
    r"assume|cover|live|fair|check|initstate|specify|tribuf|equiv|_DLATCH|"
    r"_ADLATCH|_DLATCHSR|_SR_|_TBUF)"
)

#: An auto-generated hierarchy component, e.g. the ``_34_`` of
#: ``xycontroller._34_.IQ``: an instance index the mapper assigns, which a
#: different mapping renumbers.
_AUTO_COMPONENT_RE = re.compile(r"^_\d+_$")

#: The hierarchy separator a flattened netlist's names commonly carry (P&R
#: tools write ``u_c/q``), read as this engine's own ``.`` when the exact
#: names leave the register map unusable (issue #11218).
_FLAT_SEPARATOR = "/"
_FLATTEN_SEPARATOR = "."

#: Appended to the incomplete-map reason when the gate holds more registers
#: than gold (issue #11130): state was added, so naming alone cannot fix it.
_EXTRA_GATE_REGISTERS_HINT = (
    "; the gate has more registers than gold -- possible causes include "
    "synthesis merging an address register into an inferred ROM's read port "
    "(klt synthesize's request.synthesis.memory_nordff prevents this) and "
    "FSM re-encoding"
)


def _stable_keys(
    module: dict[str, Any], *, normalise_separator: bool = False
) -> dict[int, set[tuple[str, int]]]:
    """``{bit id: {(public stable name, bit index)}}`` for one module. A
    private name, a name with whitespace, or one with an auto-generated
    component identifies nothing across two netlists. With
    ``normalise_separator``, every ``/`` of a name reads as ``.`` first, so
    ``u_c/q`` and ``u_c.q`` are one name and the auto-generated-component
    rule judges the normalised name (``u_c/_34_/q`` identifies nothing)."""

    keys: dict[int, set[tuple[str, int]]] = {}
    for name, info in module["netnames"].items():
        unstable = bool(info.get("hide_name")) or name.startswith("$")
        if normalise_separator:
            name = name.replace(_FLAT_SEPARATOR, _FLATTEN_SEPARATOR)
        if unstable or name.split() != [name]:
            continue
        if any(_AUTO_COMPONENT_RE.match(part) for part in name.split(".")):
            continue
        for index, bit in enumerate(info["bits"]):
            if isinstance(bit, int):
                keys.setdefault(bit, set()).add((name, index))
    return keys


def _ports_of(directions: dict[str, str], way: str) -> list[str]:
    return [port for port, value in directions.items() if value == way]


def _register(
    cell: dict[str, Any], name: str, keys: dict[int, set[tuple[str, int]]]
) -> Register | None:
    """The flip-flop ``cell`` as a :class:`Register`, or ``None`` when its
    ports are not one single-bit output ``Q`` and single-bit inputs."""

    directions = cell.get("port_directions", {})
    connections = cell["connections"]
    if _ports_of(directions, "output") != ["Q"] or len(connections["Q"]) != 1:
        return None
    if set(directions.values()) - {"input", "output"}:
        return None
    inputs: dict[str, Any] = {}
    for port in _ports_of(directions, "input"):
        bits = connections.get(port)
        if not isinstance(bits, list) or len(bits) != 1:
            return None
        inputs[port] = bits[0]
    q = connections["Q"][0]
    if isinstance(q, int):
        return Register(name, cell["type"], q, inputs, frozenset(keys.get(q, ())))
    return None


def _registers(module: dict[str, Any]) -> tuple[list[Register], str | None]:
    """Every flip-flop of ``module``, or the reason the module is outside
    this proof's scope (any unsupported state, formal or identity cell, or a
    flip-flop whose ports are not the expected single-bit shape)."""

    keys = _stable_keys(module)
    registers: list[Register] = []
    for name, cell in module["cells"].items():
        kind = cell["type"]
        if kind == "$scopeinfo":
            continue
        if FF_TYPE_RE.match(kind):
            register = _register(cell, name, keys)
            if register is None:
                return [], f"flip-flop {name!r} ({kind}) has an unexpected port shape"
            registers.append(register)
        elif _UNSUPPORTED_RE.match(kind):
            return [], f"cell {name!r} of type {kind} is not modelled"
    return registers, None


def _normalised(registers: list[Register], module: dict[str, Any]) -> list[Register]:
    """``registers`` keyed by their stable names with every ``/`` read as
    ``.`` (issue #11218); the cells are unchanged, so only the keys move."""

    keys = _stable_keys(module, normalise_separator=True)
    return [
        replace(register, keys=frozenset(keys.get(register.q, ())))
        for register in registers
    ]


def _grouped(
    gold: list[Register], gate: list[Register]
) -> dict[object, dict[str, list[int]]]:
    """Union-find over ``("reg", "gold"|"gate", index)`` nodes joined through
    every shared stable key: ``{root: {"gold": [...], "gate": [...]}}``.

    The ``"reg"`` tag keeps a register node from ever equalling a
    ``(net name, bit index)`` stable key in the shared ``parent`` dict;
    untagged, a public net named ``gold`` or ``gate`` aliased a register
    node and unioned unrelated registers (issue #8272)."""

    parent: dict[object, object] = {}

    def find(node: object) -> object:
        while parent.setdefault(node, node) != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for side, registers in (("gold", gold), ("gate", gate)):
        for index, register in enumerate(registers):
            for key in register.keys:
                parent[find(("reg", side, index))] = find(key)
    groups: dict[object, dict[str, list[int]]] = {}
    for side, registers in (("gold", gold), ("gate", gate)):
        for index in range(len(registers)):
            root = find(("reg", side, index))
            groups.setdefault(root, {"gold": [], "gate": []})[side].append(index)
    return groups


def _map_registers(
    gold: list[Register], gate: list[Register]
) -> list[tuple[Register, Register, str]] | str:
    """The total one-to-one correspondence as ``(gold, gate, label)``
    triples, or the reason none exists."""

    pairs: list[tuple[Register, Register, str]] = []
    for members in _grouped(gold, gate).values():
        left, right = members["gold"], members["gate"]
        if not left or not right:
            continue  # unmatched on one side: the completeness check below reports it
        if len(left) != 1 or len(right) != 1:
            return (
                f"ambiguous register map: {len(left)} gold and {len(right)} "
                "gate registers share a stable name"
            )
        shared = sorted(gold[left[0]].keys & gate[right[0]].keys)
        pairs.append((gold[left[0]], gate[right[0]], f"{shared[0][0]}[{shared[0][1]}]"))
    if len(pairs) != len(gold) or len(pairs) != len(gate):
        nameless = sum(1 for register in gold + gate if not register.keys)
        hint = _EXTRA_GATE_REGISTERS_HINT if len(gate) > len(gold) else ""
        return (
            f"incomplete register map: {len(pairs)} of {len(gold)} gold and "
            f"{len(gate)} gate registers are paired by a shared stable RTL "
            f"name ({nameless} carry no stable name at all){hint}"
        )
    pairs.sort(key=lambda pair: pair[2])
    return pairs


#: What a Q net with no ``init`` attribute on any of its names reads as.
_NO_INIT: frozenset[str] = frozenset()


def _init_index(module: dict[str, Any]) -> dict[Any, set[str]]:
    """``{bit id: init values}``: every ``init`` attribute value recorded for
    a bit over all of its alias names. Built once per module (#10996): the
    pairing consults it for every register pair, and rescanning ``netnames``
    per pair made :func:`plan` quadratic in the register count."""

    index: dict[Any, set[str]] = {}
    for info in module["netnames"].values():
        init = info.get("attributes", {}).get("init")
        if isinstance(init, str):
            for position, bit in enumerate(info["bits"]):
                if position < len(init):
                    index.setdefault(bit, set()).add(init[len(init) - 1 - position])
    return index


def _pair_problem(
    label: str,
    left: Register,
    right: Register,
    gold_init: dict[Any, set[str]],
    gate_init: dict[Any, set[str]],
) -> str | None:
    """Why ``left``/``right`` cannot be paired: a different flip-flop type or
    input-port set, or incompatible initial values."""

    if left.type != right.type or set(left.inputs) != set(right.inputs):
        return f"register {label} is {left.type} in gold but {right.type} in gate"
    before = gold_init.get(left.q, _NO_INIT)
    after = gate_init.get(right.q, _NO_INIT)
    if len(before) > 1 or len(after) > 1 or before != after:
        return (
            f"register {label} has initial value {sorted(before) or 'none'} in "
            f"gold but {sorted(after) or 'none'} in gate"
        )
    return None


def _ports_problem(gold: dict[str, Any], gate: dict[str, Any]) -> str | None:
    """Why the primary interfaces cannot be shared and compared: any
    difference in port names, directions or widths, or an ``inout``."""

    ports, other = gold["ports"], gate["ports"]
    if set(ports) != set(other):
        return "gold and gate have different top-level port sets"
    for name, info in ports.items():
        mate = other[name]
        if info["direction"] not in ("input", "output"):
            return f"top-level port {name!r} is {info['direction']}"
        if mate["direction"] != info["direction"] or len(mate["bits"]) != len(
            info["bits"]
        ):
            return f"top-level port {name!r} differs between gold and gate"
    return None


def plan(document: dict[str, Any]) -> Plan | str:
    """Validate the exported design and return the correspondence plan, or
    the reason the pair is unsupported. The map comes from the exact stable
    names; when those leave no usable map it is built once more with every
    ``/`` of a name read as ``.`` and used only if it is then total and
    one-to-one (issue #11218). A normalisation that would merge two names of
    one side makes that attempt ambiguous, so it is refused too and the
    exact names' own reason stands."""

    try:
        gold, gate = document["modules"]["gold"], document["modules"]["gate"]
        problem = _ports_problem(gold, gate)
        left, problem_left = _registers(gold)
        right, problem_right = _registers(gate)
        inits = _init_index(gold), _init_index(gate)
    except (KeyError, TypeError, AttributeError) as exc:
        return f"the analysis export is not a Yosys design ({exc!r})"
    problem = problem or problem_left or problem_right
    if problem:
        return problem
    pairs = _map_registers(left, right)
    normalised = False
    if isinstance(pairs, str):
        retried = _map_registers(_normalised(left, gold), _normalised(right, gate))
        if not isinstance(retried, str):
            pairs, normalised = retried, True
    if isinstance(pairs, str):
        return pairs
    for left_reg, right_reg, label in pairs:
        problem = _pair_problem(label, left_reg, right_reg, *inits)
        if problem:
            return problem
    return Plan(gold, gate, pairs, normalised)
