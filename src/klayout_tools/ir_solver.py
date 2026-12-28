"""Solve a resistive network for its DC operating point -- the static
IR-drop core behind ``klt power`` (issue #845, Phase 1b of the power/IR-drop
+ EM signoff epic #712).

Deliberately **geometry-free**: this module knows nothing about layouts,
layers, or microns. Its input is a graph -- node ids, resistor edges, pad
(fixed-voltage) nodes and current injections -- exactly the shape
``power.py``'s Phase 1a extraction already emits, and exactly the shape a
canonical closed-form resistive network can be written down in by hand. That
separation is what makes the epic's own reality-grounding discipline
testable: ``tests/test_ir_solver.py`` validates the solver against
hand-solvable ladders/meshes and the infinite-square-lattice Green's function
with no layout in sight, and ``tests/test_power_ir_cross_check.py``
cross-checks the same solver against ngspice's own DC operating point.

Method (stated plainly, because "the solver is right" is the whole claim):

- **Zero-resistance edges are merged, not divided by.** ``power.py``'s spec
  permits ``resistance_ohm: 0`` (an ideal short -- e.g. a via a caller does
  not want to model). Those edges union their endpoints into one *supernode*
  via union-find rather than contributing an infinite conductance. A shorted
  edge's own branch current is not recoverable from node voltages, so it is
  reported as ``None``.
- **Modified nodal analysis, Dirichlet form.** For every node ``u`` that is
  not held at a pad voltage, KCL is ``sum_v g_uv (V_u - V_v) = I_u``, where
  ``I_u`` is the current *injected into* ``u`` (an instance drawing current
  off a supply net injects a negative current; the same instance returning
  it to a ground net injects a positive one). Pad nodes are eliminated into
  the right-hand side rather than solved for, which leaves a symmetric
  positive-definite system whenever the component touches at least one pad.
- **Solved as a deviation from the pad reference, not as an absolute
  voltage.** The unknown is ``w = V - V_ref`` (``V_ref`` = the largest pad
  voltage in the component), so the iterative solver's convergence tolerance
  is relative to the *droop* rather than to the supply rail -- a 1 mV droop
  on a 1.8 V rail is resolved to the solver's full relative precision instead
  of being swamped by the rail it rides on.
- **Preconditioned conjugate gradients.** The matrix is a weighted graph
  Laplacian with a Dirichlet boundary: symmetric positive definite, so CG
  applies and (in exact arithmetic) terminates in at most ``n`` steps. No
  numpy/scipy: ``klayout-tools``'s runtime dependency set is deliberately
  just ``klayout``/``jsonschema``, and a power grid is sparse enough that
  pure-Python CG over adjacency lists is the honest trade. Series and leaf
  nodes are eliminated first and the rest is SSOR-preconditioned (issue
  #11561). The kernel lives in :mod:`klayout_tools._ir_solver_pcg`; the
  achieved relative residual is reported per component, never hidden.
- **A component with no pad is reported unsolved, never guessed.** An
  un-strapped power island has no DC path to a supply and genuinely has no
  operating point; ``power.py`` turns that into a warning naming the island
  (see that module's docstring on why a routed design without a PDN is
  mostly such islands).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from ._ir_solver_reduce import solve_component
from ._ir_solver_report import worst_deviation as worst_deviation
from ._unionfind import UnionFind

#: Relative residual the conjugate-gradient iteration aims for.
DEFAULT_TOLERANCE = 1e-12

#: A component whose achieved relative residual is worse than this is
#: reported as ``solved: False`` / ``reason: "not_converged"`` rather than
#: returning numbers nobody should trust. It is deliberately far looser than
#: :data:`DEFAULT_TOLERANCE`: CG stalling a couple of digits short of 1e-12
#: on an ill-conditioned grid is normal floating-point behaviour, not a
#: failed solve, and the achieved residual is reported either way.
UNSOLVED_RESIDUAL = 1e-6

#: Two pads on the same (super)node whose voltages differ by more than this
#: are a contradiction -- a short between two different supplies -- and the
#: component is reported unsolved rather than silently picking one.
PAD_VOLTAGE_EPSILON = 1e-12


class IRSolverError(Exception):
    """Raised when the network handed to :func:`solve_ir_drop` is not a
    well-formed resistive network: a duplicate node id, an edge/pad/injection
    naming a node that does not exist, or a negative resistance.

    This is a *programming/contract* error in the caller's network, not a
    modelling outcome -- a network that is merely unsolvable (an island with
    no pad) is reported per component in the result, not raised.
    """


@dataclass(frozen=True)
class _SupernodeGraph:
    """The network with its zero-resistance edges collapsed into supernodes.

    ``super_of[i]`` is the supernode node ``i`` belongs to; ``adjacency``,
    ``injection`` and ``pads`` are indexed by supernode; ``component_of`` maps
    a supernode to its index in ``components``.
    """

    super_of: list[int]
    adjacency: list[dict[int, float]]
    injection: list[float]
    pads: list[list[float]]
    component_of: list[int]
    components: list[list[int]]


class _DirichletSystem(NamedTuple):
    """One component's unknowns, pinned pads and reduced Laplacian."""

    reference: float
    pinned: dict[int, float]
    unknowns: list[int]
    local: dict[int, int]
    diag: list[float]
    neighbours: list[list[tuple[int, float]]]
    rhs: list[float]
    #: The share of ``diag`` that comes from pinned (pad) neighbours.
    ground: list[float]


def _index_nodes(
    node_ids: Iterable[str],
    pads: Mapping[str, float],
    injections: Mapping[str, float],
) -> tuple[list[str], dict[str, int]]:
    """Number the nodes in first-seen order and reject duplicate ids or a
    pad/injection naming a node that does not exist."""
    node_list = list(node_ids)
    index: dict[str, int] = {}
    for node_id in node_list:
        if node_id in index:
            raise IRSolverError(f"duplicate node id {node_id!r}")
        index[node_id] = len(index)
    for node_id in pads:
        if node_id not in index:
            raise IRSolverError(f"pad references unknown node {node_id!r}")
    for node_id in injections:
        if node_id not in index:
            raise IRSolverError(
                f"current injection references unknown node {node_id!r}"
            )
    return node_list, index


def _parse_resistors(
    edges: Iterable[Mapping[str, Any]],
    index: Mapping[str, int],
    node_count: int,
) -> tuple[UnionFind, list[tuple[str, int, int, float]], list[str]]:
    """Validate every edge and return the union-find over nodes (zero-
    resistance edges already unioned), the ``(id, a, b, resistance)`` tuples
    and the ids of the shorted edges."""
    uf = UnionFind(range(node_count))
    resistors: list[tuple[str, int, int, float]] = []
    shorted: list[str] = []
    for edge in edges:
        edge_id = str(edge["id"])
        for key in ("from", "to"):
            if edge[key] not in index:
                raise IRSolverError(
                    f"edge {edge_id!r} references unknown node {edge[key]!r}"
                )
        resistance = float(edge["resistance_ohm"])
        if resistance < 0 or math.isnan(resistance):
            raise IRSolverError(
                f"edge {edge_id!r} has a negative/NaN resistance ({resistance!r})"
            )
        a, b = index[edge["from"]], index[edge["to"]]
        if resistance == 0.0:
            uf.union(a, b)
            shorted.append(edge_id)
        resistors.append((edge_id, a, b, resistance))
    return uf, resistors, shorted


def _find_components(
    adjacency: list[dict[int, float]],
) -> tuple[list[int], list[list[int]]]:
    """Connected components of an adjacency-list graph: the component index
    of every node, and each component's sorted member list."""
    component_of = [-1] * len(adjacency)
    components: list[list[int]] = []
    for start in range(len(adjacency)):
        if component_of[start] != -1:
            continue
        comp_index = len(components)
        stack = [start]
        component_of[start] = comp_index
        members = []
        while stack:
            u = stack.pop()
            members.append(u)
            for v in adjacency[u]:
                if component_of[v] == -1:
                    component_of[v] = comp_index
                    stack.append(v)
        components.append(sorted(members))
    return component_of, components


def _build_supernode_graph(
    node_count: int,
    uf: UnionFind,
    resistors: list[tuple[str, int, int, float]],
    index: Mapping[str, int],
    pads: Mapping[str, float],
    injections: Mapping[str, float],
) -> _SupernodeGraph:
    """Collapse the union-find into supernodes, aggregate conductances and
    injections onto them, and split the result into components."""
    super_of: list[int] = []
    super_index: dict[int, int] = {}
    for i in range(node_count):
        root = uf.find(i)
        if root not in super_index:
            super_index[root] = len(super_index)
        super_of.append(super_index[root])
    super_count = len(super_index)

    adjacency: list[dict[int, float]] = [{} for _ in range(super_count)]
    for _edge_id, a, b, resistance in resistors:
        if resistance == 0.0:
            continue
        sa, sb = super_of[a], super_of[b]
        if sa == sb:
            # A self-loop (or a loop closed by a short): carries no current
            # in a nodal formulation and contributes nothing to the matrix.
            continue
        g = 1.0 / resistance
        adjacency[sa][sb] = adjacency[sa].get(sb, 0.0) + g
        adjacency[sb][sa] = adjacency[sb].get(sa, 0.0) + g

    injection = [0.0] * super_count
    for node_id, current in injections.items():
        injection[super_of[index[node_id]]] += float(current)
    super_pads: list[list[float]] = [[] for _ in range(super_count)]
    for node_id, voltage in pads.items():
        super_pads[super_of[index[node_id]]].append(float(voltage))

    component_of, components = _find_components(adjacency)
    return _SupernodeGraph(
        super_of, adjacency, injection, super_pads, component_of, components
    )


def _assemble_dirichlet_system(
    graph: _SupernodeGraph, members: list[int], pad_supers: list[int]
) -> _DirichletSystem:
    """Build the reduced Laplacian of one component: pads are pinned and
    eliminated into the right-hand side, every other supernode is an unknown
    expressed as a deviation from the largest pad voltage."""
    reference = max(max(graph.pads[u]) for u in pad_supers)
    pinned = {u: max(graph.pads[u]) for u in pad_supers}
    unknowns = [u for u in members if u not in pinned]
    local = {u: i for i, u in enumerate(unknowns)}

    diag = [0.0] * len(unknowns)
    ground = [0.0] * len(unknowns)
    neighbours: list[list[tuple[int, float]]] = [[] for _ in unknowns]
    rhs = [0.0] * len(unknowns)
    for u in unknowns:
        i = local[u]
        rhs[i] = graph.injection[u]
        for v, g in graph.adjacency[u].items():
            diag[i] += g
            if v in pinned:
                rhs[i] += g * (pinned[v] - reference)
                ground[i] += g
            else:
                neighbours[i].append((local[v], g))
    return _DirichletSystem(
        reference, pinned, unknowns, local, diag, neighbours, rhs, ground
    )


def _solve_component(
    system: _DirichletSystem,
    tolerance: float,
    max_iterations: int | None,
    progress: Callable[[int, float], None] | None = None,
) -> tuple[list[float], int, float]:
    """Solve one component's reduced system (see
    :mod:`klayout_tools._ir_solver_reduce`). The iteration budget defaults
    to ``max(500, 10 * unknowns)``."""
    iters = max_iterations
    if iters is None:
        iters = max(500, 10 * len(system.unknowns))
    return solve_component(system, tolerance, iters, progress)


def _compute_pad_current(
    graph: _SupernodeGraph,
    pinned: dict[int, float],
    super_voltage: list[float | None],
) -> float:
    """What the pads together deliver into a solved component."""
    # KCL at a pinned node ``u`` reads ``P_u + I_u = sum_v g_uv (V_u - V_v)``:
    # the pad sources ``P_u`` and the current model injects ``I_u``, and
    # together they supply what leaves ``u`` through the resistors. So the
    # pad's own contribution is the resistive outflow *minus* any injection
    # attached to that same node -- dropping that second term silently loses
    # every load whose nearest node happens to be the pad's own (common on a
    # short rail fed at one end), which is exactly the conservation law
    # `power.py` reports per island.
    pad_current = 0.0
    for u in pinned:
        v_u = super_voltage[u]
        assert v_u is not None
        pad_current -= graph.injection[u]
        for v, g in graph.adjacency[u].items():
            v_v = super_voltage[v]
            assert v_v is not None
            pad_current += g * (v_u - v_v)
    return pad_current


def _build_solution(
    node_list: list[str],
    index: Mapping[str, int],
    graph: _SupernodeGraph,
    resistors: list[tuple[str, int, int, float]],
    shorted: list[str],
    super_voltage: list[float | None],
    super_reference: list[float | None],
    component_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    """Map the per-supernode results back onto nodes and edges, attach each
    component's node list to its report, and return the result dict."""
    voltages: dict[str, float | None] = {}
    deviations: dict[str, float | None] = {}
    node_component: dict[str, int] = {}
    for node_id in node_list:
        u = graph.super_of[index[node_id]]
        node_component[node_id] = graph.component_of[u]
        voltage = super_voltage[u]
        voltages[node_id] = voltage
        reference = super_reference[u]
        deviations[node_id] = (
            None if voltage is None or reference is None else voltage - reference
        )

    shorted_set = set(shorted)
    edge_currents: dict[str, float | None] = {}
    for edge_id, a, b, resistance in resistors:
        if edge_id in shorted_set:
            edge_currents[edge_id] = None
            continue
        v_a = super_voltage[graph.super_of[a]]
        v_b = super_voltage[graph.super_of[b]]
        edge_currents[edge_id] = (
            None if v_a is None or v_b is None else (v_a - v_b) / resistance
        )

    component_nodes: list[list[str]] = [[] for _ in graph.components]
    for node_id in node_list:
        component_nodes[node_component[node_id]].append(node_id)
    for comp_index, member_nodes in enumerate(component_nodes):
        component_reports[comp_index]["node_ids"] = member_nodes
        component_reports[comp_index]["node_count"] = len(member_nodes)

    return {
        "voltages": voltages,
        "deviations": deviations,
        "edge_currents": edge_currents,
        "components": component_reports,
        "node_component": node_component,
        "shorted_edge_ids": shorted,
    }


def solve_ir_drop(
    node_ids: Iterable[str],
    edges: Iterable[Mapping[str, Any]],
    *,
    pads: Mapping[str, float] | None = None,
    injections: Mapping[str, float] | None = None,
    tolerance: float = DEFAULT_TOLERANCE,
    max_iterations: int | None = None,
    progress: Callable[[int, float], None] | None = None,
) -> dict[str, Any]:
    """Solve one resistive network for its DC node voltages.

    ``node_ids`` is every node in the network. ``edges`` is an iterable of
    mappings with ``id``/``from``/``to``/``resistance_ohm`` -- exactly the
    edge shape ``klt power``'s extraction emits (``docs/cli/power.md``).
    ``pads`` maps a node id to the voltage it is held at; ``injections`` maps
    a node id to the current (amps) injected *into* that node (negative for a
    load drawing current off the net).

    ``max_iterations`` caps the CG iteration per component (default
    ``max(500, 10 * unknowns)``); a component out of budget is reported
    ``solved: False`` / ``reason: "not_converged"``. ``progress``, when
    given, is called after every iteration with ``(iteration, relative
    residual)``.

    Returns a dict:

    - ``voltages``: ``{node_id: volts | None}`` -- ``None`` for a node in a
      component that could not be solved.
    - ``deviations``: ``{node_id: volts | None}`` -- each node's voltage
      minus its component's ``reference_voltage_v``. Negative on a supply
      net (droop), positive on a ground net (bounce); ``abs()`` of it is the
      IR drop.
    - ``edge_currents``: ``{edge_id: amps | None}`` -- signed ``from -> to``
      branch current, ``None`` for an unsolved component or a
      zero-resistance (shorted) edge.
    - ``components``: one entry per electrically connected component, in
      first-seen node order -- see the keys built below.
    - ``node_component``: ``{node_id: component_index}``.

    Raises :class:`IRSolverError` for a malformed network (duplicate node
    ids, dangling edge/pad/injection references, negative resistance).
    """
    pads = dict(pads or {})
    injections = dict(injections or {})

    node_list, index = _index_nodes(node_ids, pads, injections)
    uf, resistors, shorted = _parse_resistors(edges, index, len(node_list))
    graph = _build_supernode_graph(
        len(node_list), uf, resistors, index, pads, injections
    )

    super_count = len(graph.component_of)
    super_voltage: list[float | None] = [None] * super_count
    super_reference: list[float | None] = [None] * super_count
    component_reports: list[dict[str, Any]] = []

    for comp_index, members in enumerate(graph.components):
        pad_supers = [u for u in members if graph.pads[u]]
        report: dict[str, Any] = {
            "index": comp_index,
            "solved": False,
            "reason": None,
            "reference_voltage_v": None,
            "pad_count": sum(len(graph.pads[u]) for u in members),
            "injected_current_a": sum(graph.injection[u] for u in members),
            "pad_current_a": None,
            "unknown_count": 0,
            "iterations": 0,
            "residual": 0.0,
        }

        conflicted = any(
            max(graph.pads[u]) - min(graph.pads[u]) > PAD_VOLTAGE_EPSILON
            for u in pad_supers
        )
        if not pad_supers:
            report["reason"] = "no_pad"
            component_reports.append(report)
            continue
        if conflicted:
            report["reason"] = "conflicting_pad_voltage"
            component_reports.append(report)
            continue

        system = _assemble_dirichlet_system(graph, members, pad_supers)
        solution, iterations, residual = _solve_component(
            system, tolerance, max_iterations, progress
        )

        report["unknown_count"] = len(system.unknowns)
        report["iterations"] = iterations
        report["residual"] = residual
        if residual > UNSOLVED_RESIDUAL:
            report["reason"] = "not_converged"
            component_reports.append(report)
            continue

        report["solved"] = True
        report["reference_voltage_v"] = system.reference
        for u in system.unknowns:
            super_voltage[u] = system.reference + solution[system.local[u]]
        for u, voltage in system.pinned.items():
            super_voltage[u] = voltage
        for u in members:
            super_reference[u] = system.reference
        report["pad_current_a"] = _compute_pad_current(
            graph, system.pinned, super_voltage
        )
        component_reports.append(report)

    return _build_solution(
        node_list,
        index,
        graph,
        resistors,
        shorted,
        super_voltage,
        super_reference,
        component_reports,
    )
