"""Plan minimum-break complementary diffusion trails for a normalized CMOS row.

The versioned library handoffs are specified in docs/design/cmos-row-contract.md.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from .cmos_row import GatePair, OrientedDevice, RowError, RowInput, RowPlan

DEFAULT_MAX_NODES = 100_000
_POLARITIES = ("n", "p")
_INPUT = "klt.cmos_row.input/1"
_State = tuple[int, int | None, int]
_Label = Literal["D", "S"]
_Move = tuple[int, _Label, int, int, bool]
# Outgoing moves per live state, in topological order. Terminal states have none.
_Automaton = list[list[_Move]]


class RowPlanError(RowError):
    """A planning failure with a stable, machine-readable code."""


class _Budget:
    """Counts search nodes against ``max_nodes``."""

    def __init__(self, max_nodes: int):
        self.max_nodes = max_nodes
        self.left = max_nodes

    def consume(self, what: str, count: int = 1) -> None:
        if count > self.left:
            raise RowPlanError(
                "search_limit",
                f"Search limit {self.max_nodes} reached while {what}; "
                "the optimum is not proven. Raise max_nodes",
            )
        self.left -= count


class _Strip:
    """One polarity's devices as distinct edges between their S and D nets."""

    def __init__(
        self,
        polarity: str,
        devices: Mapping[str, Sequence[str]],
        order: Sequence[str] | None,
        gates: Mapping[str, int],
    ):
        self.polarity = polarity
        self.pinned = order is not None
        self.nets: list[tuple[int, int]] = []
        self.gates: list[int] = []
        if order is not None and sorted(order) != sorted(devices):
            raise RowPlanError(
                "invalid_order",
                f"Expected a permutation of {sorted(devices)}, got {list(order)}",
            )
        self.ids = list(order) if order is not None else sorted(devices)
        vertices: dict[str, int] = {}
        for device_id in self.ids:
            source, drain, gate = devices[device_id]
            ends = tuple(vertices.setdefault(n, len(vertices)) for n in (source, drain))
            self.nets.append((ends[0], ends[1]))
            self.gates.append(gates[gate])
        self.adjacent: list[list[int]] = [[] for _ in vertices]
        for edge, ends in enumerate(self.nets):
            for vertex in dict.fromkeys(ends):
                self.adjacent[vertex].append(edge)
        self.full = (1 << len(self.ids)) - 1
        self._trails: dict[int, int] = {}
        self.segments = self.min_trails(self.full)

    def facing(self, edge: int, label: str) -> int:
        return self.nets[edge][label == "D"]

    def touches(self, remaining: int, vertex: int | None) -> bool:
        """Whether a remaining edge could continue a trail facing ``vertex``."""
        return vertex is not None and any(
            remaining >> edge & 1 for edge in self.adjacent[vertex]
        )

    def min_trails(self, remaining: int) -> int:
        """Minimum edge-disjoint trails covering the remaining edges."""
        if remaining not in self._trails:
            degree = [0] * len(self.adjacent)
            for edge, (source, drain) in enumerate(self.nets):
                if remaining >> edge & 1:
                    degree[source] += 1
                    degree[drain] += 1
            seen: set[int] = set()
            total = 0
            for start in range(len(degree)):
                if start not in seen and self.touches(remaining, start):
                    total += max(1, self._odd(remaining, degree, seen, start) // 2)
            self._trails[remaining] = total
        return self._trails[remaining]

    def _odd(
        self, remaining: int, degree: list[int], seen: set[int], start: int
    ) -> int:
        stack, odd = [start], 0
        seen.add(start)
        while stack:
            vertex = stack.pop()
            odd += degree[vertex] % 2
            for edge in self.adjacent[vertex]:
                if remaining >> edge & 1:
                    for other in self.nets[edge]:
                        if other not in seen:
                            seen.add(other)
                            stack.append(other)
        return odd


def _devices(row: RowInput) -> dict[str, dict[str, Sequence[str]]]:
    """Validate a RowInput and map each polarity's IDs to its S, D and G nets."""
    if not isinstance(row, Mapping) or row.get("schema_version") != _INPUT:
        raise RowPlanError("invalid_input", f"Expected schema_version {_INPUT}")
    devices = row.get("devices")
    if not isinstance(devices, list):
        raise RowPlanError("invalid_input", "Expected a list of devices")
    split: dict[str, dict[str, Sequence[str]]] = {"n": {}, "p": {}}
    seen: set[str] = set()
    for device in devices:
        terminals = device.get("terminals") if isinstance(device, Mapping) else None
        valid = (
            isinstance(terminals, Mapping)
            and device.get("polarity") in _POLARITIES
            and isinstance(device.get("id"), str)
            and all(isinstance(terminals.get(k), str) for k in "DGS")
        )
        if not valid:
            name = device.get("id") if isinstance(device, Mapping) else device
            raise RowPlanError("invalid_input", f"Invalid device {name!r}")
        occurrence = device["id"].upper()
        if occurrence in seen:
            raise RowPlanError("duplicate_device", f"Repeated instance {device['id']}")
        seen.add(occurrence)
        split[device["polarity"]][device["id"]] = [terminals[k] for k in "SDG"]
    return split


def _strips(row: RowInput) -> tuple[dict[str, _Strip], dict[int, str]]:
    """Split a RowInput into strips and map gate indices back to net names."""
    split = _devices(row)
    pinned = row.get("pinned_order", {})
    if not isinstance(pinned, Mapping) or set(pinned) - set(_POLARITIES):
        raise RowPlanError("invalid_input", "Expected pinned orders for n and p only")
    gates: dict[str, int] = {}
    for terms in split.values():
        for _, _, gate in terms.values():
            gates.setdefault(gate, len(gates))
    strips = {}
    for polarity in _POLARITIES:
        order = pinned.get(polarity)
        if polarity in pinned and (
            isinstance(order, str)
            or not isinstance(order, Sequence)
            or not all(isinstance(device_id, str) for device_id in order)
        ):
            raise RowPlanError(
                "invalid_order", f"Expected a list of {polarity} device IDs"
            )
        strips[polarity] = _Strip(polarity, split[polarity], order, gates)
    return strips, {index: gate for gate, index in gates.items()}


def _options(strip: _Strip, edge: int) -> list[tuple[_Label, _Label]]:
    """(left, right) terminal labels in preference order, S on the left first."""
    if strip.nets[edge][0] == strip.nets[edge][1]:
        return [("S", "D")]
    return [("S", "D"), ("D", "S")]


def _pinned(strip: _Strip) -> list[tuple[_Label, _Label]]:
    """Orient a pinned strip so that every adjacency shares diffusion."""
    forward: list[list[tuple[_Label, _Label]]] = []
    for edge in range(len(strip.ids)):
        options = _options(strip, edge)
        if forward:
            facing = {strip.facing(edge - 1, o[1]) for o in forward[-1]}
            options = [o for o in options if strip.facing(edge, o[0]) in facing]
            if not options:
                raise RowPlanError(
                    "pinned_adjacency_conflict",
                    f"{strip.polarity} strip: pinned neighbors "
                    f"{strip.ids[edge - 1]} and {strip.ids[edge]} "
                    "cannot share diffusion",
                )
        forward.append(options)
    for edge in reversed(range(len(strip.ids) - 1)):
        facing = {strip.facing(edge + 1, o[0]) for o in forward[edge + 1]}
        forward[edge] = [o for o in forward[edge] if strip.facing(edge, o[1]) in facing]
    result: list[tuple[_Label, _Label]] = []
    need: int | None = None
    for edge, options in enumerate(forward):
        choice = next(
            o for o in options if need is None or strip.facing(edge, o[0]) == need
        )
        result.append(choice)
        need = strip.facing(edge, choice[1])
    return result


def _starts(strip: _Strip, used: int) -> list[tuple[int, _Label, int, bool]]:
    moves: list[tuple[int, _Label, int, bool]] = []
    for edge, (source, drain) in enumerate(strip.nets):
        if not used >> edge & 1:
            moves.append((edge, "S", drain, True))
            if source != drain:
                moves.append((edge, "D", source, True))
    return moves


def _moves(
    strip: _Strip, used: int, vertex: int | None, segments: int
) -> list[tuple[int, _Label, int, bool]]:
    """Candidate (edge, left label, ending net, segment start) moves, in order."""
    moves: list[tuple[int, _Label, int, bool]] = []
    for edge in strip.adjacent[vertex] if vertex is not None else ():
        if not used >> edge & 1:
            source, drain = strip.nets[edge]
            if source == drain:
                moves.append((edge, "S", source, False))
            elif source == vertex:
                moves.append((edge, "S", drain, False))
            else:
                moves.append((edge, "D", source, False))
    if segments < strip.segments:
        moves += _starts(strip, used)
    return sorted(moves, key=lambda move: (strip.ids[move[0]], move[1] != "S"))


def _promising(strip: _Strip, used: int, vertex: int | None, segments: int) -> bool:
    """Whether a completion could still fit the remaining segment allowance."""
    remaining = strip.full ^ used
    need = strip.min_trails(remaining)
    allowed = strip.segments - segments
    return need - strip.touches(remaining, vertex) <= allowed


def _explore(strip: _Strip, budget: _Budget) -> _Automaton:
    """Build the search automaton of an unpinned strip with minimum breaks."""
    states: list[_State] = [(0, None, 0)]
    index = {states[0]: 0}
    graph: _Automaton = []
    terminals: set[int] = set()
    # Breadth-first discovery uses one more edge per move, so successors
    # always have a higher index, including those reached via multiple paths.
    for state, (used, vertex, segments) in enumerate(states):
        moves: list[_Move] = []
        graph.append(moves)
        if used == strip.full:
            terminals.add(state)
        elif _promising(strip, used, vertex, segments):
            for edge, left, end, started in _moves(strip, used, vertex, segments):
                key = (used | 1 << edge, end, segments + started)
                nxt = index.get(key)
                if nxt is None:
                    budget.consume(f"ordering the {strip.polarity} strip")
                    nxt = index[key] = len(states)
                    states.append(key)
                brk = started and vertex is not None
                moves.append((edge, left, strip.gates[edge], nxt, brk))
    return _prune(graph, terminals)


def _prune(graph: _Automaton, live: set[int]) -> _Automaton:
    """Keep only states that can reach a terminal, preserving their order."""
    for state in reversed(range(len(graph))):
        if any(move[3] in live for move in graph[state]):
            live.add(state)
    if len(live) == len(graph):
        return graph
    index = {state: i for i, state in enumerate(sorted(live))}
    return [
        [
            (edge, left, gate, index[nxt], brk)
            for edge, left, gate, nxt, brk in graph[state]
            if nxt in index
        ]
        for state in index
    ]


def _chain(strip: _Strip, oriented: list[tuple[_Label, _Label]]) -> _Automaton:
    """The single layout of a pinned strip as an automaton."""
    chain: _Automaton = [
        [(edge, left, strip.gates[edge], edge + 1, False)]
        for edge, (left, _) in enumerate(oriented)
    ]
    chain.append([])
    return chain


def _scores(n: _Automaton, p: _Automaton) -> list[list[int]]:
    """Paired-gate optimum for the strips remaining from each pair of states."""
    table = [[0] * len(p) for _ in n]
    paired = []
    for moves in p:
        by_gate: dict[int, list[int]] = {}
        for _, _, gate, nxt, _ in moves:
            by_gate.setdefault(gate, []).append(nxt)
        paired.append(by_gate)

    # Either strip can advance alone, or both can advance on a matched gate.
    # Reverse topological order makes every successor score available here.
    for sn in reversed(range(len(n))):
        row = table[sn]
        for sp in reversed(range(len(p))):
            best = 0
            for _, _, gate, nxt, _ in n[sn]:
                suffix = table[nxt]
                best = max(best, suffix[sp])
                for other in paired[sp].get(gate, ()):
                    best = max(best, 1 + suffix[other])
            for _, _, _, nxt, _ in p[sp]:
                best = max(best, row[nxt])
            row[sp] = best
    return table


def _append(p: _Automaton, scores: list[int], gate: int) -> list[int]:
    """Best paired counts after the N row emits ``gate``, per P state."""
    result = scores[:]
    for state, moves in enumerate(p):
        for _, _, other, nxt, _ in moves:
            if other == gate:
                result[nxt] = max(result[nxt], scores[state] + 1)
            else:
                result[nxt] = max(result[nxt], result[state])
    return result


def _leading(
    n: _Automaton, p: _Automaton, table: list[list[int]], target: int
) -> list[_Move]:
    """Lexicographically first N layout that some P layout pairs to ``target`` gates."""

    def reachable(move: _Move, extended: list[int]) -> bool:
        suffix = table[move[3]]
        return any(a + b >= target for a, b in zip(extended, suffix, strict=True))

    scores = [0] * len(p)
    path: list[_Move] = []
    state = 0
    while n[state]:
        candidates = ((m, _append(p, scores, m[2])) for m in n[state])
        move, extended = next((m, e) for m, e in candidates if reachable(m, e))
        path.append(move)
        scores = extended
        state = move[3]
    return path


def _rest(p: _Automaton, gates: list[int]) -> list[list[int]]:
    """rest[i][s]: most pairs between gates[i:] and any P suffix from state s."""
    rest = [[0] * len(p) for _ in range(len(gates) + 1)]
    for i in reversed(range(len(gates))):
        for state in reversed(range(len(p))):
            best = rest[i + 1][state]
            for _, _, gate, nxt, _ in p[state]:
                best = max(best, rest[i][nxt], rest[i + 1][nxt] + (gate == gates[i]))
            rest[i][state] = best
    return rest


def _extend(scores: list[int], gates: list[int], gate: int) -> list[int]:
    """LCS counts of every N-row prefix after the P row emits ``gate``."""
    result = scores[:]
    for i in range(1, len(scores)):
        matched = scores[i - 1] + 1 if gates[i - 1] == gate else 0
        result[i] = max(result[i], result[i - 1], matched)
    return result


def _following(p: _Automaton, gates: list[int], target: int) -> list[_Move]:
    """Lexicographically first P layout pairing ``target`` gates with the N row."""
    rest = _rest(p, gates)
    scores = [0] * (len(gates) + 1)
    path: list[_Move] = []
    state = 0
    while p[state]:
        candidates = ((m, _extend(scores, gates, m[2])) for m in p[state])
        move, extended = next(
            (m, e)
            for m, e in candidates
            if max(a + rest[i][m[3]] for i, a in enumerate(e)) >= target
        )
        path.append(move)
        scores = extended
        state = move[3]
    return path


def _pairs(n: list[int], p: list[int]) -> list[tuple[int, int]]:
    """Lexicographically first maximum order-preserving pairing by (n, p) position."""
    lcs = [[0] * (len(p) + 1) for _ in range(len(n) + 1)]
    for i in reversed(range(len(n))):
        for j in reversed(range(len(p))):
            lcs[i][j] = max(
                lcs[i + 1][j], lcs[i][j + 1], lcs[i + 1][j + 1] + (n[i] == p[j])
            )
    result = []
    j = 0
    for i in range(len(n)):
        for k in range(j, len(p)):
            if n[i] == p[k] and lcs[i + 1][k + 1] + 1 == lcs[i][j]:
                result.append((i, k))
                j = k + 1
                break
    return result


def _oriented(strip: _Strip, move: _Move) -> OrientedDevice:
    return OrientedDevice(
        id=strip.ids[move[0]], left=move[1], right="D" if move[1] == "S" else "S"
    )


def plan_row(row: RowInput, *, max_nodes: int = DEFAULT_MAX_NODES) -> RowPlan:
    """Order and orient both strips of a normalized row.

    Raise RowPlanError with ``pinned_adjacency_conflict`` or ``search_limit``.
    """
    if type(max_nodes) is not int or max_nodes < 0:
        raise RowPlanError("invalid_limit", "max_nodes must be a non-negative integer")
    strips, names = _strips(row)
    # Orient every pinned strip before searching either unpinned one, so that
    # an impossible pin is never reported as an exhausted search budget.
    automata = {
        pol: _chain(strip, _pinned(strip))
        for pol, strip in strips.items()
        if strip.pinned
    }
    budget = _Budget(max_nodes)
    for polarity, strip in strips.items():
        if not strip.pinned:
            automata[polarity] = _explore(strip, budget)
    n, p = automata["n"], automata["p"]
    # Either strip can advance alone, so every pair of live states is reachable.
    budget.consume("comparing the two strips", len(n) * len(p))
    table = _scores(n, p)
    target = table[0][0]
    n_path = _leading(n, p, table, target)
    n_gates = [m[2] for m in n_path]
    p_path = _following(p, n_gates, target)
    paths = {"n": n_path, "p": p_path}
    return RowPlan(
        schema_version="klt.cmos_row.plan/1",
        rows={
            pol: [_oriented(strips[pol], m) for m in paths[pol]] for pol in _POLARITIES
        },
        breaks_before={
            pol: [strips[pol].ids[m[0]] for m in paths[pol] if m[4]]
            for pol in _POLARITIES
        },
        gate_pairs=[
            GatePair(
                n=strips["n"].ids[n_path[i][0]],
                p=strips["p"].ids[p_path[j][0]],
                net=names[n_gates[i]],
            )
            for i, j in _pairs(n_gates, [m[2] for m in p_path])
        ],
    )
