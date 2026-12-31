"""The register map of the ``"yosys-sequential"`` engine's
register-transition correspondence proof (issue #8185).

:func:`plan` turns the Yosys JSON export of the two prepared modules into
``(gold, gate, pairs)`` -- the total correspondence of state bits the proof
needs -- or into the reason the pair is unsupported. Two registers
correspond when a *stable* public name aliases both Q nets: a name that is
not private and has no auto-generated ``_<n>_`` hierarchy component, i.e. a
name that comes from the design rather than from the mapper. Each pair must
have the same flip-flop type and input ports and compatible ``init`` values,
and the primary interfaces must be identical. A set/reset flip-flop with an
inactive control is compared as its effective single-control type. A pair may
differ in its reset value alone, the two ``init`` values then being
complements, and is compared as one bit stored inverted (issue #12065).
Flip-flops no name pairs can be handed to a ``pairer``, which guesses
(:mod:`klayout_tools.equiv_transition_inversion`).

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

A request can state pairs that no name makes
(:mod:`klayout_tools.equiv_transition_register_map`, issue #12115).

Soundness: the name map, the stated pairs and a pairer's guess are only
*hints* for the SAT
proof -- a wrong hint fails to prove, it cannot prove something false. The
sharing is not a hint: it is only ever built from a duplicate proof, and it is
what makes a merged pair's proof a proof of the designs as they are.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from .equiv_transition_inversion import inversion_hint, inverted_type
from .equiv_transition_miter import (
    DuplicateGroup,
    Register,
    Sharing,
    StateBit,
)
from .equiv_transition_register_map import RegisterNames, identify
from .equiv_transition_registers import AsyncControls, _normalised, _registers

#: Appended to the incomplete-map reason when the gate holds more registers
#: than gold (issue #11130): state was added, so naming alone cannot fix it.
_EXTRA_GATE_REGISTERS_HINT = (
    "; the gate has more registers than gold -- possible causes include "
    "synthesis merging an address register into an inferred ROM's read port "
    "(klt synthesize's request.synthesis.memory_nordff prevents this) and "
    "FSM re-encoding"
)


class Plan(NamedTuple):
    """What an established register map hands the proof: the gold and gate
    modules, the ``(gold state bit, gate state bit, label)`` pairs, and
    whether the pairs were matched through stable names with ``/`` read as
    ``.`` (issue #11218), which the report then records. ``as_stored`` marks
    a map made on the registers as stored (issue #11227), ``stated`` one that
    also rests on ``request.register_map`` (issue #12115)."""

    gold: dict[str, Any]
    gate: dict[str, Any]
    pairs: list[tuple[StateBit, StateBit, str]]
    separator_normalised: bool = False
    as_stored: bool = False
    stated: bool = False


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


_Pair = tuple[StateBit, StateBit, str]

#: Guesses pairs for the state bits no name pairs: ``(name pairs, gold's
#: leftovers, gate's leftovers)`` to more pairs.
Pairer = Callable[[list[_Pair], list[StateBit], list[StateBit]], list[_Pair]]


def _map_registers(
    gold: list[Register],
    gate: list[Register],
    sharing: Sharing,
    names: RegisterNames,
    pairer: Pairer | None = None,
) -> list[_Pair] | str:
    """The total correspondence as ``(gold, gate, label)`` triples -- one
    state bit per side wherever ``sharing`` joined flip-flops -- or the
    reason none exists. ``pairer`` is asked for what the names leave over."""

    pairs: list[_Pair] = []
    unpaired: dict[str, list[StateBit]] = {"gold": [], "gate": []}
    for members in _grouped(gold, gate, sharing).values():
        left = _state_bits(gold, members["gold"], "gold", sharing)
        right = _state_bits(gate, members["gate"], "gate", sharing)
        if not left or not right:
            # Unmatched on one side: the completeness check below reports it.
            unpaired["gold"] += left
            unpaired["gate"] += right
            continue
        if len(left) > 1 or len(right) > 1:
            return (
                f"ambiguous register map: {len(members['gold'])} gold and "
                f"{len(members['gate'])} gate registers share {names.shared_by}"
            )
        shared = sorted(left[0].keys & right[0].keys)
        pairs.append((left[0], right[0], f"{shared[0][0]}[{shared[0][1]}]"))
    if pairer is not None:
        pairs += pairer(pairs, unpaired["gold"], unpaired["gate"])
    gold_mapped = sum(len(left.members) for left, _, _ in pairs)
    gate_mapped = sum(len(right.members) for _, right, _ in pairs)
    if gold_mapped != len(gold) or gate_mapped != len(gate):
        hint = _EXTRA_GATE_REGISTERS_HINT if len(gate) > len(gold) else ""
        hint += inversion_hint(*([b.type for b in bits] for bits in unpaired.values()))
        return names.incomplete(gold, gate, pairs, hint)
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
    *,
    inverted: bool = False,
) -> str | None:
    """Why ``before`` and ``after`` cannot be the same register: a different
    flip-flop type or input-port set, or incompatible initial values. With
    ``inverted``, ``after`` holds ``before``'s bit complemented: it has the
    other reset value and ``init`` value."""

    kind = inverted_type(before.type) if inverted else before.type
    if kind != after.type or set(before.inputs) != set(after.inputs):
        return (
            f"register {label} is {before.type} in {before_side} "
            f"but {after.type} in {after_side}"
        )
    first = before_init.get(before.q, _NO_INIT)
    second = after_init.get(after.q, _NO_INIT)
    flip = {"0": "1", "1": "0"} if inverted else {}
    if len(first) > 1 or len(second) > 1 or first != {flip.get(v, v) for v in second}:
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
        inverted=inverted_type(left.type) == right.type,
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
    names: RegisterNames


def _scan(
    document: dict[str, Any], register_map: dict[str, str] | None = None
) -> _Scanned:
    try:
        gold, gate = document["modules"]["gold"], document["modules"]["gate"]
        problem = _ports_problem(gold, gate)
        left, problem_left = _registers(gold)
        right, problem_right = _registers(gate)
        gold_init, gate_init = _init_index(gold), _init_index(gate)
        names, misfit = identify(register_map, (gold, gate), (left, right))
    except (KeyError, TypeError, AttributeError) as exc:
        gold = gate = {}
        left, right = [], []
        gold_init = gate_init = {}
        names, misfit = RegisterNames(({}, {}), ([], [])), None
        problem = f"the analysis export is not a Yosys design ({exc!r})"
    return _Scanned(
        gold,
        gate,
        left,
        right,
        gold_init,
        gate_init,
        problem or problem_left or problem_right or misfit,
        names,
    )


def _read_exact(scanned: _Scanned) -> tuple[list[Register], list[Register]]:
    """Both sides' registers keyed by their names and the stated pairs."""

    return scanned.names.paired(scanned.left, scanned.right)


def _read_alike(scanned: _Scanned) -> tuple[list[Register], list[Register]]:
    """:func:`_read_exact` with ``/`` read as ``.`` (issue #11218)."""

    return scanned.names.paired(
        _normalised(scanned.left, scanned.gold),
        _normalised(scanned.right, scanned.gate),
    )


def duplicate_groups(
    document: dict[str, Any],
    sharing: Sharing,
    register_map: dict[str, str] | None = None,
) -> list[dict[str, list[DuplicateGroup]]]:
    """Per side, the groups a duplicate proof could yet turn into one state
    bit (issue #11227): registers sharing stable names with a counterpart
    on the other side, more than one state bit among them on this side, and
    all of the same flip-flop type, input ports and ``init`` value -- which
    is what a proof could equate. A group that fails any of that is not
    worth a solver run and stays ambiguous. One entry per way :func:`plan`
    reads names that finds any, in its order: the exact ones, then with
    ``/`` as ``.`` (issue #11218) where that finds something else."""

    scanned = _scan(document, register_map)
    if scanned.problem:
        return []
    exact = _candidates(scanned, *_read_exact(scanned), sharing)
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


def plan(
    document: dict[str, Any],
    sharing: Sharing | None = None,
    pairer: Pairer | None = None,
    register_map: dict[str, str] | None = None,
) -> Plan | str:
    """Validate the exported design and return the correspondence plan, or
    the reason the pair is unsupported. The map comes from the exact stable
    names; when those leave no usable map it is built once more with every
    ``/`` of a name read as ``.`` and used only if it is then total (issue
    #11218). A normalisation that would merge two names of one side makes
    that attempt ambiguous, so it is refused too and the exact names' own
    reason stands. ``sharing`` is the duplicate proofs' result so far (issue
    #11227): none maps one-to-one. ``pairer`` guesses the pairs no name
    gives, under either reading (issue #12065)."""

    scanned = _scan(document, register_map)
    if scanned.problem:
        return scanned.problem
    sharing, names = sharing or Sharing(), scanned.names
    pairs = _map_registers(*_read_exact(scanned), sharing, names, pairer)
    normalised = False
    if isinstance(pairs, str):
        retried = _map_registers(*_read_alike(scanned), sharing, names, pairer)
        if not isinstance(retried, str):
            pairs, normalised = retried, True
    if isinstance(pairs, str):
        return pairs
    gold_controls = AsyncControls(scanned.gold)
    gate_controls = AsyncControls(scanned.gate)
    for index, (left, right, label) in enumerate(pairs):
        left, right = (
            gold_controls.reduced(left, right),
            gate_controls.reduced(right, left),
        )
        pairs[index] = left, right, label
        problem = _pair_problem(
            label, left, right, scanned.gold_init, scanned.gate_init
        )
        if problem:
            return problem
    return Plan(
        scanned.gold, scanned.gate, pairs, normalised, stated=bool(names.stated)
    )
