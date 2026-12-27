"""Whether flip-flops the register-transition check joined may start apart
(issue #11227).

A duplicate proof shows that the members of a group compute one next state,
so they agree once they have been loaded. Members sharing a declared ``init``
value agree from the start and need nothing more. Without one they may hold
different values until then, and logic can record that difference: a sticky
bit ``s <= s | (a ^ b)`` keeps it for good, and a clock ``clk & (a ~^ b)``
keeps the members from ever loading.

:func:`flush_problem` accepts a join only when the difference washes out. It
is a structural test of each side. Taking one member of a group that
flip-flops read as the value the group starts from, the others are tainted,
and so is every flip-flop a tainted one feeds. No tainted flip-flop may feed
back into itself, and none may have an input other than ``D`` (clock,
enable, set, reset, load) that depends on any flip-flop. No member's clock or
enable may depend on one either, or it might never be loaded. Running clocks
and enables then reload every tainted flip-flop from settled values, after
which the side behaves as it does from members that started equal. Until
then outputs may differ. The test over-approximates: what it cannot establish
is refused, and the check falls back.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .equiv_transition_map import _init_index
from .equiv_transition_miter import FF_TYPE_RE, Plan, Register, StateBit

#: A node of one side's signal graph: a net's bit id, or ``("cell", name)``.
_Node = Any
_Graph = dict[_Node, list[_Node]]

#: ``init`` values under which members are equal from the start.
_DEFINED = ({"0"}, {"1"})

#: The inputs that decide whether a flip-flop is loaded at all.
_LOADING = ("C", "E")


def _graph(cells: dict[str, Any]) -> _Graph:
    """``{node: successors}`` from each cell's input nets through the cell to
    its output nets. A port of unknown direction counts as both."""

    successors: _Graph = {}
    for name, cell in cells.items():
        directions = cell.get("port_directions", {})
        for port, bits in cell.get("connections", {}).items():
            for bit in bits:
                if not isinstance(bit, int):
                    continue
                if directions.get(port) != "output":
                    successors.setdefault(bit, []).append(("cell", name))
                if directions.get(port) != "input":
                    successors.setdefault(("cell", name), []).append(bit)
    return successors


def _reached(graph: _Graph, start: Iterable[_Node]) -> set[_Node]:
    """``start`` and every node reachable from it."""

    seen = set(start)
    pending = list(seen)
    while pending:
        for node in graph.get(pending.pop(), ()):
            if node not in seen:
                seen.add(node)
                pending.append(node)
    return seen


def _cyclic(graph: _Graph, nodes: set[_Node]) -> set[_Node]:
    """The members of ``nodes`` (closed under successors) that lie on a cycle
    or after one: what a topological sort cannot order."""

    waiting = dict.fromkeys(nodes, 0)
    for node in nodes:
        for successor in graph.get(node, ()):
            waiting[successor] += 1
    ready = [node for node, count in waiting.items() if not count]
    while ready:
        for successor in graph.get(ready.pop(), ()):
            waiting[successor] -= 1
            if not waiting[successor]:
                ready.append(successor)
    return {node for node, count in waiting.items() if count}


def _seeds(
    state_bits: list[StateBit], graph: _Graph, flip_flops: dict[str, Any]
) -> dict[int, StateBit]:
    """``{Q bit: state bit}`` of the members that may differ from the member
    their group is taken to start from: every member flip-flops read but the
    first."""

    backwards: _Graph = {}
    for node, successors in graph.items():
        for successor in successors:
            backwards.setdefault(successor, []).append(node)
    read = _reached(backwards, (("cell", name) for name in flip_flops))
    return {
        member.q: state_bit
        for state_bit in state_bits
        for member in [m for m in state_bit.members if m.q in read][1:]
    }


def _names(members: Iterable[Register]) -> str:
    return ", ".join(member.label for member in members)


def _side_problem(module: dict[str, Any], state_bits: list[StateBit]) -> str | None:
    """Why the joined flip-flops of one side are not shown to wash out a
    difference they start with, or ``None``."""

    init = _init_index(module)
    apart = [
        state_bit
        for state_bit in state_bits
        if len(state_bit.members) > 1 and init.get(state_bit.q) not in _DEFINED
    ]
    if not apart:
        return None
    cells = module["cells"]
    flip_flops = {n: c for n, c in cells.items() if FF_TYPE_RE.match(c["type"])}
    graph = _graph(cells)
    seeds = _seeds(apart, graph, flip_flops)
    tainted = _reached(graph, seeds)
    state_fed = _reached(
        {n: s for n, s in graph.items() if not _is_state(n, flip_flops)},
        (cell["connections"]["Q"][0] for cell in flip_flops.values()),
    )
    looping = _cyclic(graph, tainted)
    members = {m.q: state_bit for state_bit in apart for m in state_bit.members}
    labels = {m.q: m.label for state_bit in state_bits for m in state_bit.members}
    for name, cell in flip_flops.items():
        q = cell["connections"]["Q"][0]
        if q in tainted:
            ports = [p for p in cell["connections"] if p not in ("D", "Q")]
        elif q in members:
            ports = [p for p in cell["connections"] if p in _LOADING]
        else:
            continue
        fed = [p for p in ports if cell["connections"][p][0] in state_fed]
        if fed:
            reason = (
                f"the {fed[0]} input of {labels.get(q, name)} depends on a flip-flop"
            )
        elif ("cell", name) in looping:
            reason = f"it reaches {labels.get(q, name)} through a feedback loop"
        else:
            continue
        group = members.get(q) or next(iter(seeds.values()))
        return (
            f"registers {_names(group.members)} agree only once loaded, "
            f"and a difference before then may persist: {reason}"
        )
    return None


def _is_state(node: _Node, flip_flops: dict[str, Any]) -> bool:
    return isinstance(node, tuple) and node[1] in flip_flops


def flush_problem(plan: Plan) -> str | None:
    """Why the flip-flops ``plan`` joins cannot count as one state bit from
    the start, or ``None``: see the module docstring. A one-to-one plan joins
    nothing and is not examined."""

    for side, module, state_bits in (
        ("gold", plan.gold, [left for left, _, _ in plan.pairs]),
        ("gate", plan.gate, [right for _, right, _ in plan.pairs]),
    ):
        if all(len(state_bit.members) == 1 for state_bit in state_bits):
            continue
        problem = _side_problem(module, state_bits)
        if problem:
            return f"ambiguous register map: {side} {problem}"
    return None
