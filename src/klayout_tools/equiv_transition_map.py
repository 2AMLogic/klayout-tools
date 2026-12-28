"""The register map of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185).

:func:`plan` turns the Yosys JSON export of the two prepared modules into
``(gold, gate, pairs)`` -- the total correspondence of state bits the proof
needs -- or into the reason the pair is unsupported. Two registers
correspond when a *stable* public name aliases both Q nets: a name that is
not private and has no auto-generated ``_<n>_`` hierarchy component, i.e. a
name that comes from the design rather than from the mapper. Each pair must
have the same flip-flop type and input ports and compatible ``init`` values,
and the primary interfaces must be identical.

A flattened netlist commonly spells hierarchy with ``/`` where this engine's
own preparation writes ``.`` (``u_c/q`` vs ``u_c.q``, issue #11218). The map
is built from the exact names first; only when those leave it unusable is it
built again with every ``/`` read as ``.``, and only a total map from that
second attempt is used, recorded as such.

One stable name can cover several flip-flops on a side only (issue #11227):
synthesis, and the engine's own ``opt -noff``, merge flip-flops whose inputs
are visibly identical and leave ``assign b = a``, so the RTL has two
registers where the netlist has one under both names. Such a group is not
paired as it stands -- a plain N-to-1 map would prove two independent
toggles against one flip-flop. :func:`duplicate_groups` names the groups a
duplicate proof could still turn into one state bit; what the proof shows
to be the same register is recorded in :class:`Sharing`, and :func:`plan`
then pairs it N-to-1. Whatever is not proven stays ``ambiguous register
map``.

Soundness: the name map is only a *hint* for the SAT proof -- a wrong hint
fails to prove, it cannot prove something false. The sharing is not a hint:
it is only ever built from a duplicate proof, and it is what makes a merged
pair's proof a proof of the designs as they are.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace
from typing import Any, NamedTuple

from .equiv_transition_miter import (
    FF_TYPE_RE,
    DuplicateGroup,
    Plan,
    Register,
    Sharing,
    StateBit,
)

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
    gold: list[Register], gate: list[Register], sharing: Sharing
) -> dict[object, dict[str, list[int]]]:
    """Union-find over ``("reg", "gold"|"gate", index)`` nodes joined through
    every shared stable key and through ``sharing``: ``{root: {"gold":
    [...], "gate": [...]}}``.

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
            parent[find(("reg", side, index))] = find(
                ("class", *sharing.find(side, register.q))
            )
    groups: dict[object, dict[str, list[int]]] = {}
    for side, registers in (("gold", gold), ("gate", gate)):
        for index in range(len(registers)):
            root = find(("reg", side, index))
            groups.setdefault(root, {"gold": [], "gate": []})[side].append(index)
    return groups


def _named_first(register: Register) -> tuple[tuple[str, int], int]:
    """``register``'s sort key within a state bit: its first stable name,
    then its Q bit, so a report lists a joined group's flip-flops by the
    names a reader knows them by."""

    return (min(register.keys, default=("", 0)), register.q)


def _state_bits(
    registers: list[Register], indices: list[int], side: str, sharing: Sharing
) -> list[StateBit]:
    """``registers`` at ``indices``, one :class:`StateBit` per class
    ``sharing`` holds them in."""

    classes: dict[object, list[Register]] = {}
    for index in indices:
        classes.setdefault(sharing.find(side, registers[index].q), []).append(
            registers[index]
        )
    return [
        StateBit(tuple(sorted(members, key=_named_first)))
        for members in classes.values()
    ]


def _map_registers(
    gold: list[Register], gate: list[Register], sharing: Sharing
) -> list[tuple[StateBit, StateBit, str]] | str:
    """The total correspondence as ``(gold, gate, label)`` triples -- one
    state bit per side wherever ``sharing`` joined flip-flops -- or the
    reason none exists."""

    pairs: list[tuple[StateBit, StateBit, str]] = []
    for members in _grouped(gold, gate, sharing).values():
        left = _state_bits(gold, members["gold"], "gold", sharing)
        right = _state_bits(gate, members["gate"], "gate", sharing)
        if not left or not right:
            continue  # unmatched on one side: the completeness check below reports it
        if len(left) > 1 or len(right) > 1:
            return (
                f"ambiguous register map: {len(members['gold'])} gold and "
                f"{len(members['gate'])} gate registers share a stable name"
            )
        shared = sorted(left[0].keys & right[0].keys)
        pairs.append((left[0], right[0], f"{shared[0][0]}[{shared[0][1]}]"))
    gold_mapped = sum(len(left.members) for left, _, _ in pairs)
    gate_mapped = sum(len(right.members) for _, right, _ in pairs)
    if gold_mapped != len(gold) or gate_mapped != len(gate):
        nameless = sum(1 for register in gold + gate if not register.keys)
        hint = _EXTRA_GATE_REGISTERS_HINT if len(gate) > len(gold) else ""
        return (
            f"incomplete register map: {gold_mapped} of {len(gold)} gold and "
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


def _difference(
    label: str,
    before: Register,
    after: Register,
    before_init: dict[Any, set[str]],
    after_init: dict[Any, set[str]],
    before_side: str,
    after_side: str,
) -> str | None:
    """Why ``before`` and ``after`` cannot be the same register: a different
    flip-flop type or input-port set, or incompatible initial values."""

    if before.type != after.type or set(before.inputs) != set(after.inputs):
        return (
            f"register {label} is {before.type} in {before_side} "
            f"but {after.type} in {after_side}"
        )
    first = before_init.get(before.q, _NO_INIT)
    second = after_init.get(after.q, _NO_INIT)
    if len(first) > 1 or len(second) > 1 or first != second:
        return (
            f"register {label} has initial value {sorted(first) or 'none'} in "
            f"{before_side} but {sorted(second) or 'none'} in {after_side}"
        )
    return None


def _alike(registers: Iterable[Register], init: dict[Any, set[str]]) -> bool:
    """Whether ``registers`` could all be the same one: the same flip-flop
    type and input ports, and one ``init`` value agreeing across them."""

    first, *others = registers
    return all(
        _difference("", first, other, init, init, "gold", "gold") is None
        for other in others
    )


def _pair_problem(
    label: str,
    left: StateBit,
    right: StateBit,
    gold_init: dict[Any, set[str]],
    gate_init: dict[Any, set[str]],
) -> str | None:
    """Why ``left``/``right`` cannot be paired: the representatives' flip-flop
    type, input ports or ``init`` differ, or a state bit joins flip-flops
    that are not alike -- so not the duplicates a shared name needs."""

    for state_bit, side, init in (
        (left, "gold", gold_init),
        (right, "gate", gate_init),
    ):
        if not _alike(state_bit.members, init):
            return f"register {label} joins {side} flip-flops that are not duplicates"
    return _difference(
        label,
        left.representative,
        right.representative,
        gold_init,
        gate_init,
        "gold",
        "gate",
    )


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


class _Scanned(NamedTuple):
    """Both modules of an export with their flip-flops and ``init`` index,
    or the reason the pair is unsupported."""

    gold: dict[str, Any]
    gate: dict[str, Any]
    left: list[Register]
    right: list[Register]
    gold_init: dict[Any, set[str]]
    gate_init: dict[Any, set[str]]
    problem: str | None


def _scan(document: dict[str, Any]) -> _Scanned:
    try:
        gold, gate = document["modules"]["gold"], document["modules"]["gate"]
        problem = _ports_problem(gold, gate)
        left, problem_left = _registers(gold)
        right, problem_right = _registers(gate)
        gold_init, gate_init = _init_index(gold), _init_index(gate)
    except (KeyError, TypeError, AttributeError) as exc:
        gold = gate = {}
        left, right = [], []
        gold_init = gate_init = {}
        problem = f"the analysis export is not a Yosys design ({exc!r})"
    return _Scanned(
        gold,
        gate,
        left,
        right,
        gold_init,
        gate_init,
        problem or problem_left or problem_right,
    )


def _read_alike(scanned: _Scanned) -> tuple[list[Register], list[Register]]:
    """Both sides' registers keyed with ``/`` read as ``.`` (issue #11218)."""

    return (
        _normalised(scanned.left, scanned.gold),
        _normalised(scanned.right, scanned.gate),
    )


def duplicate_groups(
    document: dict[str, Any], sharing: Sharing
) -> list[dict[str, list[DuplicateGroup]]]:
    """Per side, the groups a duplicate proof could yet turn into one state
    bit (issue #11227): registers sharing stable names with a counterpart
    on the other side, more than one state bit among them on this side, and
    all of the same flip-flop type, input ports and ``init`` value -- which
    is what a proof could equate. A group that fails any of that is not
    worth a solver run and stays ambiguous. One entry per way :func:`plan`
    reads names that finds any, in its order: the exact ones, then with
    ``/`` as ``.`` (issue #11218) where that finds something else."""

    scanned = _scan(document)
    if scanned.problem:
        return []
    exact = _candidates(scanned, scanned.left, scanned.right, sharing)
    alike = _candidates(scanned, *_read_alike(scanned), sharing)
    return [found for found in (exact, alike if alike != exact else {}) if found]


def _candidates(
    scanned: _Scanned,
    left: list[Register],
    right: list[Register],
    sharing: Sharing,
) -> dict[str, list[DuplicateGroup]]:
    """:func:`duplicate_groups` over one reading of the registers' names."""

    registers = {"gold": left, "gate": right}
    inits = {"gold": scanned.gold_init, "gate": scanned.gate_init}
    found: dict[str, list[DuplicateGroup]] = {}
    for members in _grouped(left, right, sharing).values():
        for side in ("gold", "gate"):
            other = "gate" if side == "gold" else "gold"
            if not members[other]:
                continue
            bits = _state_bits(registers[side], members[side], side, sharing)
            if len(bits) < 2 or not _alike(
                (bit.representative for bit in bits), inits[side]
            ):
                continue
            ours = set().union(*(bit.keys for bit in bits))
            theirs = set().union(
                *(registers[other][index].keys for index in members[other])
            )
            name, index = min(ours & theirs)
            found.setdefault(side, []).append(
                DuplicateGroup(
                    tuple(
                        sorted((bit.representative for bit in bits), key=_named_first)
                    ),
                    f"{name}[{index}]",
                )
            )
    return found


def plan(document: dict[str, Any], sharing: Sharing | None = None) -> Plan | str:
    """Validate the exported design and return the correspondence plan, or
    the reason the pair is unsupported. The map comes from the exact stable
    names; when those leave no usable map it is built once more with every
    ``/`` of a name read as ``.`` and used only if it is then total (issue
    #11218). A normalisation that would merge two names of one side makes
    that attempt ambiguous, so it is refused too and the exact names' own
    reason stands. ``sharing`` is the duplicate proofs' result so far (issue
    #11227): none maps one-to-one."""

    scanned = _scan(document)
    if scanned.problem:
        return scanned.problem
    sharing = sharing or Sharing()
    pairs = _map_registers(scanned.left, scanned.right, sharing)
    normalised = False
    if isinstance(pairs, str):
        retried = _map_registers(*_read_alike(scanned), sharing)
        if not isinstance(retried, str):
            pairs, normalised = retried, True
    if isinstance(pairs, str):
        return pairs
    for left, right, label in pairs:
        problem = _pair_problem(
            label, left, right, scanned.gold_init, scanned.gate_init
        )
        if problem:
            return problem
    return Plan(scanned.gold, scanned.gate, pairs, normalised)
