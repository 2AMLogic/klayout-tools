"""The IR solver on grid-like networks (issue #11561): the series/leaf
reduction, the SSOR preconditioner, the iteration bound and the progress
callback of ``solve_ir_drop``.

The networks are synthetic and geometry-free, like ``tests/test_ir_solver.py``:
a square grid with one pad and a load at every node is the shape that made a
~400k-node ``klt power`` solve run past 30 minutes under Jacobi-preconditioned
CG, and its iteration counts are deterministic -- nothing here depends on how
fast the host is.
"""

from __future__ import annotations

import math

import pytest

from klayout_tools._ir_solver_pcg import pcg, relative_residual
from klayout_tools._ir_solver_reduce import MAX_ELIMINATED_DEGREE, SeriesReduction
from klayout_tools._ir_solver_ssor import MAX_OMEGA, MIN_OMEGA, SSOR, ssor_omega
from klayout_tools.ir_solver import (
    _assemble_dirichlet_system,
    _build_supernode_graph,
    _index_nodes,
    _parse_resistors,
    solve_ir_drop,
)

#: A relative residual the solver reaches on every network here.
CONVERGED = 1e-6


def _node(i: int, j: int) -> str:
    return f"n{i}_{j}"


def _single_pad_grid(n: int, *, load_a: float = -1e-6, ohms: float = 1.0):
    """An ``n x n`` grid of ``ohms`` resistors, the pad on the middle of the
    left edge, ``load_a`` drawn from every other node -- "few pads, many
    distributed loads"."""
    node_ids = [_node(i, j) for i in range(n) for j in range(n)]
    edges = []
    for i in range(n):
        for j in range(n):
            if j + 1 < n:
                edges.append(
                    {
                        "id": f"h{i}_{j}",
                        "from": _node(i, j),
                        "to": _node(i, j + 1),
                        "resistance_ohm": ohms,
                    }
                )
            if i + 1 < n:
                edges.append(
                    {
                        "id": f"v{i}_{j}",
                        "from": _node(i, j),
                        "to": _node(i + 1, j),
                        "resistance_ohm": ohms,
                    }
                )
    pad = _node(n // 2, 0)
    pads = {pad: 1.8}
    injections = {u: load_a for u in node_ids if u != pad}
    return node_ids, edges, pads, injections


def _chain(edge_count: int, *, load_at_end: float = -1.0, ohms: float = 1.0):
    """``edge_count`` resistors in a row from the pad ``p`` to the loaded
    end ``e``, nodes ``c0..c<k-1>`` between them."""
    node_ids = ["p"] + [f"c{k}" for k in range(edge_count - 1)] + ["e"]
    edges = [
        {
            "id": f"r{k}",
            "from": node_ids[k],
            "to": node_ids[k + 1],
            "resistance_ohm": ohms,
        }
        for k in range(edge_count)
    ]
    return node_ids, edges, {"p": 1.8}, {"e": load_at_end}


def _solve(network, **kwargs):
    node_ids, edges, pads, injections = network
    return solve_ir_drop(node_ids, edges, pads=pads, injections=injections, **kwargs)


def _first_system(network):
    """The unreduced Dirichlet system of the network's first component, as
    ``solve_ir_drop`` assembles it -- what an unreduced iteration runs on."""
    node_ids, edges, pads, injections = network
    node_list, index = _index_nodes(node_ids, pads, injections)
    uf, resistors, _ = _parse_resistors(edges, index, len(node_list))
    graph = _build_supernode_graph(
        len(node_list), uf, resistors, index, pads, injections
    )
    members = graph.components[0]
    system = _assemble_dirichlet_system(
        graph, members, [u for u in members if graph.pads[u]]
    )
    return node_list, system


# --- series and leaf reduction --------------------------------------------


def test_a_chain_is_solved_exactly_with_no_iteration():
    """Every node of a loaded ladder has two neighbours, so the reduction
    removes the lot: the triangular voltages come out of the expansion, and
    the conjugate-gradient loop has nothing left to run on."""
    k = 50
    result = _solve(_chain(k))
    component = result["components"][0]
    assert component["solved"] and component["iterations"] == 0
    assert component["residual"] <= 1e-12
    # 1 A through every resistor: each node sits one resistor further below
    # the pad than the one before it.
    for index in range(k - 1):
        assert result["voltages"][f"c{index}"] == pytest.approx(
            1.8 - (index + 1) * 1.0, rel=1e-12, abs=1e-12
        )
    assert result["voltages"]["e"] == pytest.approx(1.8 - k, rel=1e-12, abs=1e-12)
    assert result["edge_currents"]["r0"] == pytest.approx(1.0, abs=1e-12)


def test_chain_voltages_match_the_unreduced_iteration():
    """Whatever the reduction recovers is what the full system's own CG
    converges to, to well inside the reported residual."""
    node_ids, edges, pads, injections = _chain(40)
    injections = {f"c{k}": -0.01 * (k + 1) for k in range(39)} | {"e": -1.0}
    result = solve_ir_drop(node_ids, edges, pads=pads, injections=injections)
    node_list, system = _first_system((node_ids, edges, pads, injections))
    plain, _, _ = pcg(system.diag, system.neighbours, system.rhs, 1e-12, 1000)
    for k, u in enumerate(system.unknowns):
        recovered = result["voltages"][node_list[u]] - system.reference
        assert recovered == pytest.approx(plain[k], rel=1e-9, abs=1e-12)


def test_a_leaf_node_takes_its_neighbours_voltage_and_carries_no_current():
    node_ids = ["p", "a", "leaf", "other"]
    edges = [
        {"id": "pa", "from": "p", "to": "a", "resistance_ohm": 2.0},
        {"id": "al", "from": "a", "to": "leaf", "resistance_ohm": 3.0},
        {"id": "ao", "from": "a", "to": "other", "resistance_ohm": 5.0},
    ]
    result = solve_ir_drop(node_ids, edges, pads={"p": 1.8}, injections={"other": -0.1})
    assert result["voltages"]["leaf"] == pytest.approx(
        result["voltages"]["a"], abs=1e-12
    )
    assert result["edge_currents"]["al"] == pytest.approx(0.0, abs=1e-12)
    # 0.1 A through 2 ohm: the pad's side of ``a`` sits 0.2 V below the rail.
    assert result["voltages"]["a"] == pytest.approx(1.8 - 0.2, rel=1e-12)
    assert result["voltages"]["other"] == pytest.approx(1.8 - 0.2 - 0.5, rel=1e-12)


def test_an_eliminated_node_that_touches_a_pad_shares_it_out():
    """``c`` hangs between the pad and the loaded chain, so eliminating it
    is not a plain series merge: its pad conductance must reach ``a``."""
    node_ids = ["p", "c", "a", "b"]
    edges = [
        {"id": "pc", "from": "p", "to": "c", "resistance_ohm": 1.0},
        {"id": "ca", "from": "c", "to": "a", "resistance_ohm": 1.0},
        {"id": "ab", "from": "a", "to": "b", "resistance_ohm": 1.0},
    ]
    result = solve_ir_drop(node_ids, edges, pads={"p": 1.8}, injections={"b": -1.0})
    # Series 3 ohm from pad to load: 1 A, 1 V per resistor.
    assert result["voltages"]["b"] == pytest.approx(1.8 - 3.0, rel=1e-12)
    assert result["voltages"]["c"] == pytest.approx(1.8 - 1.0, rel=1e-12)
    assert result["components"][0]["residual"] <= CONVERGED


def test_reduction_cascades_through_a_centre_port_mesh():
    """The extraction's own shape: every cell centre joins two ports. A row
    of such cells is one chain once the centres are gone, whatever loads
    sit on them."""
    node_ids = ["pad"]
    edges = []
    for k in range(30):
        node_ids += [f"c{k}", f"p{k}"]
        edges += [
            {
                "id": f"a{k}",
                "from": f"c{k}",
                "to": f"p{k - 1}" if k else "pad",
                "resistance_ohm": 0.5,
            },
            {"id": f"b{k}", "from": f"c{k}", "to": f"p{k}", "resistance_ohm": 0.5},
        ]
    injections = {f"c{k}": -0.02 for k in range(30)}
    result = solve_ir_drop(node_ids, edges, pads={"pad": 1.0}, injections=injections)
    component = result["components"][0]
    assert component["solved"] and component["iterations"] == 0
    # A reference by walking the one chain from the pad: each half-ohm edge
    # carries what every centre to its right draws.
    chain = ["pad"] + [node for k in range(30) for node in (f"c{k}", f"p{k}")]
    voltage = {"pad": 1.0}
    current = {}
    for left, right in zip(chain, chain[1:], strict=False):
        current[right] = sum(
            0.02 for node in chain[chain.index(right) :] if node.startswith("c")
        )
        voltage[right] = voltage[left] - 0.5 * current[right]
    for node in chain[1:]:
        assert result["voltages"][node] == pytest.approx(voltage[node], rel=1e-12)
    assert result["edge_currents"]["b0"] == pytest.approx(current["p0"], rel=1e-12)
    assert result["edge_currents"]["a1"] == pytest.approx(-current["c1"], rel=1e-12)


def test_series_reduction_reports_what_it_removed_and_restores_it():
    diag = [3.0] + [4.0] * 10 + [2.0]
    neighbours = (
        [[(1, 2.0)]]
        + [[(k - 1, 2.0), (k + 1, 2.0)] for k in range(1, 11)]
        + [[(10, 2.0)]]
    )
    rhs = [-0.5] * 12
    reduced = SeriesReduction(diag, neighbours, rhs, [1.0] + [0.0] * 11)
    assert reduced.eliminated_count == 12
    assert reduced.kept == [] and reduced.diag == []
    plain, _, _ = pcg(diag, neighbours, rhs, 1e-14, 200)
    assert reduced.expand([]) == pytest.approx(plain, rel=1e-9, abs=1e-12)
    lone = SeriesReduction([4.0], [[]], [1.0], [4.0])
    assert lone.eliminated_count == 1 and lone.expand([]) == [0.25]
    assert MAX_ELIMINATED_DEGREE == 2


# --- SSOR -------------------------------------------------------------------


def test_ssor_omega_stays_in_range_and_rises_with_the_system():
    assert ssor_omega(0) == MIN_OMEGA
    assert ssor_omega(1) == MIN_OMEGA
    assert MIN_OMEGA <= ssor_omega(10_000) <= ssor_omega(400_000) <= MAX_OMEGA
    assert ssor_omega(10**12) == MAX_OMEGA


def _dense_system():
    diag = [4.0, 3.0, 5.0]
    neighbours = [[(1, 1.0), (2, 2.0)], [(0, 1.0), (2, 0.5)], [(0, 2.0), (1, 0.5)]]
    return diag, neighbours


def _dense(m, v):
    return [sum(m[i][j] * v[j] for j in range(len(v))) for i in range(len(m))]


def test_ssor_applies_the_documented_matrix():
    """``apply`` inverts ``M = (D + w L) D^-1 (D + w L**T) / (2 - w)``."""
    diag, neighbours = _dense_system()
    n = len(diag)
    a = [
        [diag[i] if i == j else -dict(neighbours[i]).get(j, 0.0) for j in range(n)]
        for i in range(n)
    ]
    omega = 1.5
    dl = [
        [
            (diag[i] if i == j else 0.0) + omega * (a[i][j] if j < i else 0.0)
            for j in range(n)
        ]
        for i in range(n)
    ]
    du = [
        [
            (diag[i] if i == j else 0.0) + omega * (a[i][j] if j > i else 0.0)
            for j in range(n)
        ]
        for i in range(n)
    ]
    m = [
        [
            sum(dl[i][k] * du[k][j] / diag[k] for k in range(n)) / (2.0 - omega)
            for j in range(n)
        ]
        for i in range(n)
    ]
    precond = SSOR(diag, neighbours, omega)
    for r in ([1.0, 0.0, 0.0], [0.0, -2.0, 3.0], [0.1, 0.2, 0.3]):
        assert _dense(m, precond.apply(r)) == pytest.approx(r, rel=1e-12, abs=1e-12)


def test_ssor_is_symmetric_positive_definite():
    diag, neighbours = _dense_system()
    precond = SSOR(diag, neighbours, 1.9)
    r1, r2 = [1.0, 2.0, -1.0], [0.5, -1.0, 1.0]
    z1, z2 = precond.apply(r1), precond.apply(r2)

    def inner(u, v):
        return sum(a * b for a, b in zip(u, v, strict=True))

    assert inner(r1, z2) == pytest.approx(inner(r2, z1), rel=1e-12)
    assert inner(r1, z1) > 0 and inner(r2, z2) > 0


def test_jacobi_and_ssor_reach_the_same_solution():
    _, system = _first_system(_single_pad_grid(12))
    args = (system.diag, system.neighbours, system.rhs, 1e-12, 5000)
    jacobi, it_jacobi, _ = pcg(*args)
    ssor, it_ssor, _ = pcg(*args, precond=SSOR(system.diag, system.neighbours, 1.9))
    assert ssor == pytest.approx(jacobi, rel=1e-6, abs=1e-12)
    assert it_ssor < it_jacobi


def test_relative_residual_is_recomputed_not_carried():
    diag, neighbours = _dense_system()
    b = [1.0, 1.0, 1.0]
    assert relative_residual(diag, neighbours, b, [0.0, 0.0, 0.0]) == 1.0
    assert relative_residual(diag, neighbours, [0.0] * 3, [1.0, 2.0, 3.0]) == 0.0


# --- the solve on a grid ----------------------------------------------------


def test_single_pad_grid_converges_and_two_runs_are_identical():
    result = _solve(_single_pad_grid(24))
    again = _solve(_single_pad_grid(24))
    assert result == again
    component = result["components"][0]
    assert component["solved"] and component["residual"] <= CONVERGED
    assert all(v is not None for v in result["voltages"].values())


def test_iteration_growth_is_sublinear_on_a_single_pad_grid():
    """The guard for CI: a doubled grid side costs well under twice the
    iterations (Jacobi's doubled with it), and the small grid stays in the
    low hundreds. Deterministic counts, no clock involved."""
    small = _solve(_single_pad_grid(48))["components"][0]["iterations"]
    large = _solve(_single_pad_grid(96))["components"][0]["iterations"]
    assert small <= 120
    assert large <= 2.0 * small
    assert large > small


def test_max_iterations_bound_reports_not_converged():
    """The cap a caller sets is honoured per component; the island comes
    back ``not_converged`` with no voltages rather than a wrong answer."""
    node_ids, edges, pads, injections = _single_pad_grid(96)
    calls = []
    result = solve_ir_drop(
        node_ids,
        edges,
        pads=pads,
        injections=injections,
        max_iterations=7,
        progress=lambda it, r: calls.append((it, r)),
    )
    component = result["components"][0]
    assert component["iterations"] == 7
    assert not component["solved"]
    assert component["reason"] == "not_converged"
    assert component["residual"] > CONVERGED
    assert set(result["voltages"].values()) == {None}
    assert set(result["edge_currents"].values()) == {None}
    assert [it for it, _ in calls] == list(range(1, 8))
    assert calls[-1][1] > CONVERGED


def test_a_cap_above_what_the_solve_needs_changes_nothing():
    grid = _single_pad_grid(24)
    assert _solve(grid, max_iterations=10_000) == _solve(grid)


def test_progress_callback_sees_every_iteration_with_a_falling_residual():
    calls = []
    component = _solve(
        _single_pad_grid(40), progress=lambda it, r: calls.append((it, r))
    )["components"][0]
    assert [it for it, _ in calls] == list(range(1, component["iterations"] + 1))
    residuals = [r for _, r in calls]
    # Not monotone (no CG residual is), but a clear fall to the tolerance.
    assert residuals[0] > CONVERGED and residuals[-1] <= CONVERGED


def test_progress_callback_is_silent_for_a_solve_that_needs_no_iteration():
    calls = []
    _solve(_chain(20), progress=lambda it, r: calls.append(it))
    assert calls == []


def test_two_layer_grid_with_contrast_converges():
    """A high-sheet-resistance local-interconnect grid over a low-resistance
    metal one, joined by sparse vias: the stackup shape of the report."""
    n = 24
    node_ids, edges = [], []
    for layer, ohms in (("li", 10.0), ("met", 0.05)):
        for i in range(n):
            for j in range(n):
                node_ids.append(f"{layer}_{i}_{j}")
                if j + 1 < n:
                    edges.append(
                        {
                            "id": f"h{layer}{i}_{j}",
                            "from": f"{layer}_{i}_{j}",
                            "to": f"{layer}_{i}_{j + 1}",
                            "resistance_ohm": ohms,
                        }
                    )
                if i + 1 < n:
                    edges.append(
                        {
                            "id": f"v{layer}{i}_{j}",
                            "from": f"{layer}_{i}_{j}",
                            "to": f"{layer}_{i + 1}_{j}",
                            "resistance_ohm": ohms,
                        }
                    )
    for i in range(0, n, 3):
        for j in range(0, n, 3):
            edges.append(
                {
                    "id": f"via{i}_{j}",
                    "from": f"li_{i}_{j}",
                    "to": f"met_{i}_{j}",
                    "resistance_ohm": 5.0,
                }
            )
    pads = {f"met_{n // 2}_0": 1.8}
    injections = {f"li_{i}_{j}": -1e-6 for i in range(n) for j in range(n)}
    result = solve_ir_drop(node_ids, edges, pads=pads, injections=injections)
    component = result["components"][0]
    assert component["solved"] and component["residual"] <= CONVERGED
    assert math.isclose(component["injected_current_a"], -n * n * 1e-6, rel_tol=1e-9)


# --- zero conductance (an infinite resistance) ------------------------------


def _from_resistors(resistors, injections):
    """``(from, to, ohms)`` triples, with the pad on node ``p``."""
    node_ids = sorted({node for a, b, _ in resistors for node in (a, b)})
    edges = [
        {"id": f"e{k}", "from": a, "to": b, "resistance_ohm": ohms}
        for k, (a, b, ohms) in enumerate(resistors)
    ]
    return node_ids, edges, {"p": 1.8}, injections


#: ``h`` hangs off a solid core by infinite resistances only: its diagonal is
#: zero and, every core node having three neighbours, nothing is eliminated.
_ISOLATED_HUB = [
    *[("p", u, 1.0) for u in "abc"],
    *[(u, v, 1.0) for u, v in ("ab", "bc", "ca")],
    *[("h", u, math.inf) for u in "abc"],
]


@pytest.mark.parametrize(
    ("resistors", "injections"),
    [
        pytest.param(
            [("p", "a", math.inf), ("a", "b", math.inf), ("b", "c", 1.0)],
            {"b": -1e-3},
            id="chain-the-reduction-cannot-eliminate",
        ),
        pytest.param(_ISOLATED_HUB, {"h": -1e-3}, id="hub-kept-for-the-iteration"),
        # The iteration itself runs out of float range here (NaN), which
        # must not compare as converged.
        pytest.param(
            [("p", "h", 10.0), *[("h", u, math.inf) for u in "abc"]],
            {"a": -2e-3, "b": -1e-3, "h": -3e-3},
            id="diverging-iteration",
        ),
    ],
)
def test_a_load_behind_infinite_resistances_is_not_converged(resistors, injections):
    result = _solve(_from_resistors(resistors, injections))
    component = result["components"][0]
    assert not component["solved"]
    assert component["reason"] == "not_converged"
    assert math.isfinite(component["residual"]) and component["residual"] > CONVERGED
    assert set(result["voltages"].values()) == {None}


def test_an_unloaded_node_behind_infinite_resistances_does_not_stop_the_solve():
    result = _solve(_from_resistors(_ISOLATED_HUB, {"a": -1e-3}))
    assert result["components"][0]["solved"]
    assert result["voltages"]["h"] == 1.8
    assert result["voltages"]["a"] < 1.8
