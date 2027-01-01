"""Terminal-equivalent reduced resistor networks from a solved resistance
graph (issue #6899; Stage 3 netlist step of
``docs/design/extract-fidelity-roadmap.md`` section 3.D3).

:func:`reduce_terminal_network` turns a net's terminal-pair effective
resistance matrix (:class:`~klayout_tools.extract_resistance_graph.
TerminalResistanceMatrix.pair_resistance_ohm`) into the list of
terminal-to-terminal resistors whose nodal network reproduces every pair
value: the Kron reduction of the geometry-derived graph onto its device
terminals. Mathematically, with ``R`` the ``T x T`` pair matrix and
``J = I - 11^T / T`` the centering matrix, the reduced Laplacian is
``L_red = pinv(-0.5 J R J)`` (the Klein-Randic identity ``pinv(L) = -0.5 J
R J`` inverted; ``pinv`` is involutive on symmetric PSD matrices), and one
resistor of ``1 / g_ij`` ohm between terminals ``i`` and ``j`` for every
off-diagonal conductance ``g_ij = -L_red[i][j]``. Because ``L_red`` is a
Schur complement of a Laplacian it is itself a Laplacian, so every
``g_ij >= 0`` and no negative resistor is emitted; the property test proves
it. A full reduction is dense -- ``T`` terminals give at most
``T (T-1) / 2`` resistors (2016 at the graph build's ``MAX_GRAPH_TERMINALS``
= 64 cap) -- and only numerically-zero conductances (``g < 1e-9 * max g``)
are dropped. The emitted resistors must reproduce the input pair matrix to
1e-6 relative tolerance in a grounded DC solve. A disconnected network keeps
its legacy model, as does an inaccurate reduction of an ill-conditioned matrix.
Two cases are resolved before the reduction (issue #10576): card terminals
0 ohm apart become one node, and a device face alone on its conductor is left
out when its card terminal has another, connected face.

:func:`map_device_terminals` reserves graph ports with known extracted
owners before matching the remaining terminals by device placement.
Ambiguous matches keep the legacy network with ``terminal_mismatch``.

:func:`network_written_report` classifies, per net, which network the
emitted netlist actually carried (``reduced`` / ``scalar`` / ``legacy``) and
why any fallback happened, reusing the ``resistance_source_reason``
vocabulary of issues #5747/#2983 and adding only ``terminal_mismatch``,
``mom_rlc_override`` and ``parasitic_variant``, which it cannot express.

"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

from ._time_budget import checked
from .extract_base import _MIN_PARASITIC_R_OHM
from .extract_graph_budget import bounded_network_plan
from .extract_network_mapping import (
    PAIR_RESISTANCE_REL_TOL,
    REDUCIBLE_REASONS,
    TerminalMapping,
    _map_extracted_terminals,
    distinct_ports,
    electrical_nodes,
    leave_out_isolated_faces,
)
from .extract_network_mapping import (
    map_device_terminals as map_device_terminals,
)
from .extract_network_mapping import (
    parse_graph_terminal_position as parse_graph_terminal_position,
)

#: Conductances below this fraction of the largest are numerically zero
#: (terminal pairs the reduction left essentially disconnected) and are
#: dropped rather than emitted as ~1e12-ohm resistors.
_ZERO_CONDUCTANCE_REL = 1e-9

#: A computed negative conductance larger than this fraction of the largest
#: conductance means the input matrix was not a valid resistance matrix
#: (not conditionally negative semidefinite); the reduction reports
#: ``singular_system`` instead of emitting a negative resistor.
_NEGATIVE_CONDUCTANCE_REL = 1e-6

#: The additive ``parasitics.model.resistance_network`` disclosure text
#: (issue #6899), set on the report when the reduced-network emission is on
#: so an ``extraction.model`` citation (e.g. ``klt signoff --manifest``)
#: can tell a graph-derived network extraction from a series-sum one.
RESISTANCE_NETWORK_MODEL_NOTE = (
    "opt-in (klt pex --resistance-network): every net whose resistance "
    "graph solved ok with 3+ terminals and whose graph ports map to "
    "its emitted terminals carries the Kron-reduced terminal "
    "network in place of the star (per net: resistance_graph.network); all "
    "other nets keep the model this block describes"
)


@dataclass(frozen=True)
class NetworkResistor:
    """One emitted terminal-to-terminal resistor (graph-terminal indices)."""

    terminal_a: int
    terminal_b: int
    resistance_ohm: float


@dataclass(frozen=True)
class ReducedNetwork:
    """The reduced terminal network of one solved pair matrix.

    Each ``coincident`` group lists the graph terminals (card representatives
    and the pin) that are one electrical node; ``resistors`` name its first."""

    resistors: tuple[NetworkResistor, ...]
    dropped_conductances: int
    coincident: tuple[tuple[int, ...], ...] = ()


def _invert_spd(matrix: list[list[float]]) -> list[list[float]] | None:
    """The inverse of a small symmetric positive-definite matrix by
    Gauss-Jordan with partial pivoting, or ``None`` when a pivot vanishes
    (numerically singular input -- a disconnected or degenerate terminal
    set). Pure Python: the terminal cap (64) keeps this tiny."""
    n = len(matrix)
    scale = max(abs(v) for row in matrix for v in row)
    work = [
        list(row) + [1.0 if i == j else 0.0 for j in range(n)]
        for i, row in enumerate(matrix)
    ]
    for col in checked(range(n)):
        pivot_row = max(range(col, n), key=lambda r: abs(work[r][col]))
        if abs(work[pivot_row][col]) <= 1e-12 * scale:
            return None
        if pivot_row != col:
            work[col], work[pivot_row] = work[pivot_row], work[col]
        pivot = work[col][col]
        work[col] = [v / pivot for v in work[col]]
        for r in range(n):
            if r != col and work[r][col] != 0.0:
                factor = work[r][col]
                work[r] = [
                    v - factor * w for v, w in zip(work[r], work[col], strict=True)
                ]
    return [row[n:] for row in work]


def _pair_matrix_unavailable(
    pair_resistance_ohm: Sequence[Sequence[float | None]],
) -> bool:
    """Whether any off-diagonal pair is ``null`` or invalid -- terminals in
    more than one connected component, or a non-finite/negative entry the
    reduction cannot treat as a resistance."""
    return any(
        (i != j) and (value is None or not math.isfinite(value) or value < 0)
        for i, row in enumerate(pair_resistance_ohm)
        for j, value in enumerate(row)
    )


def _double_centered(matrix: Sequence[Sequence[float]]) -> list[list[float]]:
    """``J M J`` (row/column means and the grand mean removed) -- for
    ``M = -0.5 R`` this is ``-0.5 J R J``, for the padded grounded inverse
    it is the entrywise pseudoinverse of that matrix."""
    n = len(matrix)
    row_means = [sum(row) / n for row in matrix]
    grand_mean = sum(row_means) / n
    return [
        [matrix[i][j] - row_means[i] - row_means[j] + grand_mean for j in range(n)]
        for i in range(n)
    ]


def _reduced_laplacian(
    pair_resistance_ohm: Sequence[Sequence[float]],
) -> list[list[float]] | None:
    """The reduced Laplacian ``pinv(-0.5 J R J)`` of one validated pair
    matrix, or ``None`` when the centered matrix is not invertible on the
    terminal subspace (a degenerate matrix, e.g. duplicate terminals).

    ``pinv(C) = J G J`` with ``G`` the grounded inverse (``C[1:,1:]``
    inverted, padded with a zero reference row/column): ``G`` solves
    ``C x = w`` on ``span{1}^perp``, and the double centering strips the
    null-space component, making the result the entrywise pseudoinverse --
    a symmetric PSD matrix with null space ``span{1}``, whose off-diagonal
    conductances ``g_ij = -pinv(C)[i][j]`` define the emitted resistors.
    """
    centered = _double_centered(
        [[-0.5 * float(value) for value in row] for row in pair_resistance_ohm]
    )
    sub_inverse = _invert_spd([row[1:] for row in centered[1:]])
    if sub_inverse is None:
        return None
    n = len(centered)
    grounded = [[0.0] * n for _ in range(n)]
    for i in range(1, n):
        for j in range(1, n):
            grounded[i][j] = sub_inverse[i - 1][j - 1]
    return _double_centered(grounded)


def reduce_terminal_network(
    pair_resistance_ohm: Sequence[Sequence[float | None]], *, minimum_ohm: float = 0.0
) -> tuple[ReducedNetwork | None, str | None]:
    """The Kron-reduced terminal network of one solved pair matrix.

    Returns ``(network, None)`` or ``(None, reason)``:
    ``pair_resistance_unavailable`` when any off-diagonal pair is ``null``
    or invalid (terminals in more than one connected component) and
    ``singular_system`` when the centered matrix is not invertible on the
    terminal subspace (a degenerate matrix, e.g. duplicate terminals, or
    one that is not conditionally negative semidefinite and would demand a
    negative resistor). The returned resistors are in sorted ``(a, b)``
    index order. DC verification includes the optional SPICE resistor floor.
    """
    n = len(pair_resistance_ohm)
    if n < 2 or _pair_matrix_unavailable(pair_resistance_ohm):
        return None, "pair_resistance_unavailable"
    finite = [
        [float(value) if value is not None else 0.0 for value in row]
        for row in pair_resistance_ohm
    ]
    gamma = _reduced_laplacian(finite)
    if gamma is None:
        return None, "singular_system"
    conductances = [(i, j, -gamma[i][j]) for i in range(n) for j in range(i + 1, n)]
    largest = max(g for _i, _j, g in conductances)
    if largest <= 0.0:
        return None, "singular_system"
    return _resistors_from_conductances(conductances, largest, finite, minimum_ohm)


def _short_device_ports(
    matrix: list[list[float]], groups: Sequence[Sequence[int]]
) -> bool:
    """Update the effective resistances for the ideal shorts within each group."""
    for group in groups:
        a = group[0]
        for b in checked(group[1:]):
            r_ab = matrix[a][b]
            if r_ab == 0:
                continue
            if r_ab < 0:
                return False
            # Store the columns before updating any entry in-place.
            delta = [row[a] - row[b] for row in matrix]
            for i in range(len(matrix)):
                for j in range(i):
                    voltage = 0.5 * delta[i] - 0.5 * delta[j]
                    r = matrix[i][j] - voltage * (voltage / r_ab)
                    matrix[i][j] = matrix[j][i] = r
    return True


def _reduce_mapped_network(
    pairs: Sequence[Sequence[float | None]], mapping: TerminalMapping
) -> tuple[ReducedNetwork | None, str | None]:
    """Short each node's ports and eliminate open landings before Kron reduction.

    A node is one card terminal or the pin, or several of them 0 ohm apart.
    Isolated faces take no part: only the pairs between connected ports are
    read, so their null rows never reach a retained entry.

    For unit current from i to j, V(a)-V(b) is half the difference of
    R_ib + R_ja and R_ia + R_jb (reciprocity). Shorting a to b subtracts
    (V(a)-V(b))² / R_ab from R_ij. Apply each short to the updated matrix.
    An open port draws zero current, so removing its row/column from an
    effective-resistance matrix already eliminates it electrically.
    """
    connected = [i for i in range(len(pairs)) if i not in mapping.isolated_faces]
    if _pair_matrix_unavailable([[pairs[i][j] for j in connected] for i in connected]):
        return None, "pair_resistance_unavailable"
    terminals = list(mapping.connected_groups)
    pins = {(pin,) for pin in mapping.pin_indices}
    terminals.extend((pin,) for pin in mapping.pin_indices)
    if len(terminals) < 2:
        return None, "terminal_mismatch"
    nodes = electrical_nodes(pairs, terminals)
    if nodes is None:
        return None, "singular_system"
    if any(len(pins.intersection(node)) > 1 for node in nodes):
        return None, "coincident_labels"  # two pins cannot be one node
    matrix = [[float(v or 0.0) for v in row] for row in pairs]
    if not _short_device_ports(matrix, [distinct_ports(pairs, n) for n in nodes]):
        return None, "singular_system"
    coincident = tuple(
        tuple(terminal[0] for terminal in node) for node in nodes if len(node) > 1
    )
    keep = sorted(node[0][0] for node in nodes)
    if len(keep) == 1:
        return ReducedNetwork((), 0, coincident), None
    projected = [[matrix[i][j] for j in keep] for i in keep]
    reduced, reason = reduce_terminal_network(
        projected, minimum_ohm=_MIN_PARASITIC_R_OHM
    )
    if reduced is None:
        return None, reason
    return ReducedNetwork(
        tuple(
            NetworkResistor(keep[r.terminal_a], keep[r.terminal_b], r.resistance_ohm)
            for r in reduced.resistors
        ),
        reduced.dropped_conductances,
        coincident,
    ), None


def _verify_pair_resistances(
    resistors: Sequence[NetworkResistor], expected: Sequence[Sequence[float]]
) -> str | None:
    """Check the as-written network against each input pair by a grounded DC solve."""
    n = len(expected)
    laplacian = [[0.0] * n for _ in range(n)]
    for resistor in resistors:
        a, b = resistor.terminal_a, resistor.terminal_b
        g = 1.0 / resistor.resistance_ohm
        laplacian[a][a] += g
        laplacian[b][b] += g
        laplacian[a][b] -= g
        laplacian[b][a] -= g
    grounded = _invert_spd([row[1:] for row in laplacian[1:]])
    if grounded is None:
        return "pair_resistance_unavailable"
    impedance = [[0.0] * n, *[[0.0, *row] for row in grounded]]
    for i in checked(range(n)):
        for j in range(i):
            resistance = math.fsum(
                (impedance[i][i], impedance[j][j], -impedance[i][j], -impedance[j][i])
            )
            if not math.isclose(
                resistance, expected[i][j], rel_tol=PAIR_RESISTANCE_REL_TOL
            ):
                return "singular_system"
    return None


def _resistors_from_conductances(
    conductances: list[tuple[int, int, float]],
    largest: float,
    expected: Sequence[Sequence[float]],
    minimum_ohm: float,
) -> tuple[ReducedNetwork | None, str | None]:
    """Drop numerically zero conductances, then verify the surviving network."""
    resistors: list[NetworkResistor] = []
    dropped = 0
    for i, j, g in conductances:
        if g < -_NEGATIVE_CONDUCTANCE_REL * largest:
            return None, "singular_system"
        if g < _ZERO_CONDUCTANCE_REL * largest:
            dropped += 1
            continue
        resistors.append(NetworkResistor(i, j, max(minimum_ohm, 1.0 / g)))
    if not resistors:
        return None, "singular_system"
    refusal = _verify_pair_resistances(resistors, expected)
    if refusal:
        return None, refusal
    return ReducedNetwork(tuple(resistors), dropped), None


def network_written_report(
    graph: Mapping[str, Any],
    *,
    emit_selected_resistance: bool,
    reduced: bool,
    resistor_count: int | None,
    fallback_reason: str | None,
) -> dict[str, Any]:
    """The additive ``resistance_graph.network`` block for one net (present
    only when the emission mode is on): which network the written netlist
    carried and, for anything but ``reduced``, why not.

    ``scalar`` is the two-terminal graph net whose
    ``selected_resistance_ohm`` issue #4037's ``emit_selected_resistance``
    writes; ``reduced`` is this issue's terminal network; every other net is
    ``legacy`` with a reason -- the emission-time token
    (``terminal_mismatch`` / ``singular_system`` / ``mom_rlc_override`` /
    ``parasitic_variant``) when the mode itself caused the fallback, else
    the net's established fallback vocabulary (first ``unsupported``
    diagnostic code, else ``resistance_source_reason``)."""
    written = "reduced" if reduced else "legacy"
    if not reduced and graph.get("resistance_source") == "graph":
        written = "scalar" if emit_selected_resistance else "legacy"
    if fallback_reason is None and written == "legacy":
        fallback_reason = _legacy_fallback_reason(graph)
    return {
        "written": written,
        "resistor_count": resistor_count if reduced else None,
        "fallback_reason": fallback_reason,
    }


def _legacy_fallback_reason(graph: Mapping[str, Any]) -> str | None:
    """Why a non-reduced net kept the legacy network, in the established
    vocabulary: the first diagnostic ``code`` for an ``unsupported`` graph
    (``klt extract`` sorts them by code, so this is deterministic), else the
    graph's own ``resistance_source_reason``."""
    if graph.get("status") == "unsupported":
        for diagnostic in graph.get("diagnostics") or []:
            code = diagnostic.get("code") if isinstance(diagnostic, dict) else None
            if code:
                return str(code)
    return graph.get("resistance_source_reason")


def _legacy_star_comparison(graph: Mapping[str, Any]) -> dict[str, Any] | None:
    """Compare the whole-net series sum to the largest solved terminal pair."""
    if graph["network"]["written"] != "legacy" or graph["status"] != "ok":
        return None
    pairs = graph["pair_resistance_ohm"]
    if len(pairs) < 2 or _pair_matrix_unavailable(pairs):
        return None
    a, b = max(combinations(range(len(pairs)), 2), key=lambda ij: pairs[ij[0]][ij[1]])
    return {
        "terminal_pair": [graph["terminals"][a], graph["terminals"][b]],
        "max_pair_resistance_ohm": pairs[a][b],
        "legacy_resistance_ohm": graph["legacy_resistance_ohm"],
    }


def reduced_network_report(
    graph_report: dict[str, Any],
    network: ReducedNetwork | None,
    reason: str | None,
    *,
    emit_selected_resistance: bool,
) -> None:
    """Stamp the written network and legacy-star comparison
    onto a net's graph report -- present only when the emission mode is on,
    so every other run's report is byte-identical."""
    graph_report["network"] = network_written_report(
        graph_report,
        emit_selected_resistance=emit_selected_resistance,
        reduced=network is not None,
        resistor_count=len(network.resistors) if network else None,
        fallback_reason=reason if network is None else None,
    )
    graph_report["legacy_star_comparison"] = _legacy_star_comparison(graph_report)


@bounded_network_plan
def reduced_network_plan(
    entry: dict[str, Any],
    terminal_refs: list[Any],
    *,
    emit_resistance_network: bool,
    variant_dropped_r: bool,
    variant_dropped_c: bool,
    emit_selected_resistance: bool,
) -> tuple[ReducedNetwork | None, TerminalMapping | None]:
    """The per-net plan for ``--resistance-network`` (issue #6899):
    ``(network, mapping)``, plus the additive ``resistance_graph.network``
    report block stamped onto the net's graph report.

    Only a solved multi-terminal graph with a verified terminal mapping and
    reduction replaces the star. MoM and parasitic-variant overrides take
    precedence. All other nets retain their existing model and report why.
    A net whose labels can be separate pins takes its graph with one port per
    pin instead (issue #10720, :mod:`klayout_tools.extract_pin_split`).
    """
    if not emit_resistance_network:
        return None, None
    from .extract_pin_split import split_pin_plan

    reason: str | None = None
    network: ReducedNetwork | None = None
    mapping: TerminalMapping | None = None
    if entry.get("mom_rlc_r_override"):
        reason = "mom_rlc_override"
    elif variant_dropped_r or variant_dropped_c:
        reason = "parasitic_variant"
    else:
        network, mapping = split_pin_plan(entry, terminal_refs)
    override = reason
    graph_report = entry.get("resistance_graph")
    if (
        reason is None
        and network is None
        and isinstance(graph_report, dict)
        and graph_report.get("status") == "ok"
        and graph_report.get("resistance_source_reason") in REDUCIBLE_REASONS
        and terminal_refs
    ):
        mapping, reason = _map_extracted_terminals(
            graph_report["terminals"],
            terminal_refs,
            entry.get("_device_port_owners", ()),
            entry.get("_network_external_pins", 0),
        )
        if mapping is not None:
            pairs = graph_report["pair_resistance_ohm"]
            mapping = leave_out_isolated_faces(
                mapping, graph_report["terminals"], pairs
            )
            network, reason = _reduce_mapped_network(pairs, mapping)
    if isinstance(graph_report, dict):
        reduced_network_report(
            graph_report,
            network,
            reason,
            emit_selected_resistance=emit_selected_resistance
            and not (entry.get("mom_rlc_r_override") or variant_dropped_r),
        )
        if "_split_pins" in entry:
            graph_report["network"]["pin_labels"] = entry["_split_pins"].report(
                override
            )
    return network, mapping
