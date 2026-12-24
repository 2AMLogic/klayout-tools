"""The per-net terminal-topology models shared by the star, the
``--distributed-rc`` ladder and ``klt pex --resistance-network``'s reduced
terminal network (issue #6899).

``_terminal_star_positions_um``/``_terminal_star_weights``/
``_distributed_rc_order``/``_distributed_rc_segments`` moved verbatim from
``extract_parasitics.py`` (issues #592/#977; issue #6899 pays for its
emission growth with the move -- behavior unchanged, and
``extract_parasitics`` re-imports them for its own and the test suite's
existing call sites). ``emit_reduced_network`` is #6899's emission adapter:
it instantiates one net's Kron-reduced terminal network
(:mod:`klayout_tools.extract_resistance_network`) inside the circuit
``_inject_parasitics`` hands it.

The slice-topology property keys and node helpers every emitter shares
(:data:`PARASITIC_ORIGIN_PROPERTY`, :data:`PARASITIC_HUB_PROPERTY`,
:func:`_tag_slice_origin`, :func:`_tag_slice_hub`,
:func:`_emitted_capacitance_ff`, :func:`_unique_net_name`) moved here from
``extract_parasitics.py`` (issue #8384) so this module and
:mod:`klayout_tools.extract_parasitics_emit` import them at top level
instead of reaching back into ``extract_parasitics`` at call time.
``extract_parasitics`` re-exports every one of them, so existing importers
(``extract_subcircuit``, the tests) keep working unchanged. The import
chain is one-way: ``extract_base -> extract_terminal_topology ->
extract_parasitic_body -> extract_parasitics_emit -> extract_parasitics``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any

from .extract_base import _MIN_PARASITIC_R_OHM, spice_safe_net_name

#: ``kdb.Net`` property key tagging every node ``_inject_parasitics``
#: creates (and the original net it descends from) with the *identity of that
#: original net* -- the pre-injection electrical net whose measured R/C the
#: node is part of (issue #2245). The value is the original net's
#: ``net_id``/``Net.cluster_id``, which is unique per extracted net object
#: within a circuit (see ``_inject_parasitics``'s own "resolved by
#: ``net_id``, not by name" docstring paragraph, issue #765) -- unlike
#: ``Net.name``, which two genuinely distinct nets can share.
#:
#: Written only when ``_inject_parasitics`` is called with
#: ``record_slice_topology=True`` (i.e. only for a ``--subcircuit`` run), and
#: never observable in output: ``kdb.NetlistSpiceWriter`` has no net-property
#: syntax and ignores these entirely (verified against a live writer run).
#: ``klt extract --subcircuit`` reads them back to tell a *per-terminal leg*
#: node apart from the electrical net it hangs off, which is the only way to
#: decide whether a parasitic element belongs inside a sliced sub-circuit or
#: to its parent -- see :mod:`klayout_tools.extract_subcircuit`.
PARASITIC_ORIGIN_PROPERTY = "klt_parasitic_origin"

#: ``kdb.Net`` property key marking the one node per original net that is its
#: parasitic **hub** -- the star's centre, or the distributed ladder's middle
#: leg (issue #2245). Same value as :data:`PARASITIC_ORIGIN_PROPERTY` (the
#: original net's ``net_id``), same "only under ``record_slice_topology``"
#: gating. The hub is the attachment point everything that used to sit
#: directly on the net now uses (coupling capacitors, the lumped ground
#: capacitor), so it is also the node a sliced sub-circuit promotes to a pin
#: when the net crosses the slice boundary.
PARASITIC_HUB_PROPERTY = "klt_parasitic_hub"


def _tag_slice_origin(node: Any, origin_id: int, enabled: bool) -> None:
    """Tag ``node`` as part of original net ``origin_id``'s parasitic chain
    (issue #2245) -- a no-op unless ``enabled``."""
    if enabled:
        node.set_property(PARASITIC_ORIGIN_PROPERTY, origin_id)


def _tag_slice_hub(hub: Any, origin_id: int, enabled: bool) -> None:
    """Mark ``hub`` as original net ``origin_id``'s parasitic **hub** -- its
    coupling/ground-capacitor attachment point, and the node a sliced
    sub-circuit promotes to a pin when the net crosses the slice boundary
    (issue #2245). A no-op unless ``enabled``."""
    if enabled:
        hub.set_property(PARASITIC_HUB_PROPERTY, origin_id)


def _emitted_capacitance_ff(cap_device: Any) -> float:
    """The capacitance (fF) ``cap_device`` actually carries, read back from
    the created device's own ``C`` parameter (Farads).

    The integrity record (issue #2764) records this read-back value -- not
    the Farad value injection *intended* to set -- so the declared-vs-
    emitted reconciliation covers what the netlist writer will emit: a
    capacitor whose device value went wrong (a mis-scaled or overwritten
    ``C``) shows up as a ``mismatch`` instead of the declared total being
    compared to a copy of itself.

    Emitters never bind this function directly: ``_inject_parasitics``
    looks it up on ``extract_parasitics`` at call time and passes it down
    as ``read_capacitance_ff``, so the corrupted-capacitor canary test's
    monkeypatch of ``extract_parasitics._emitted_capacitance_ff`` reaches
    every capacitor emitter.
    """
    return cap_device.parameter("C") * 1e15


def _unique_net_name(base: str, existing: set[str], suffix: str = "__par") -> str:
    """A SPICE-safe internal parasitic-node name derived from ``base`` that
    does not collide with any already-present net name (an underscore suffix,
    not a dot, so ngspice never mistakes it for a hierarchy separator).

    ``suffix`` defaults to the original ``__par`` shunt-node suffix (issue
    #216/#283); the star topology (issue #592) also derives per-terminal
    "leg" net names from this same collision-avoidance logic with a
    ``__t<i>``-style suffix."""
    candidate = f"{base}{suffix}"
    if candidate not in existing:
        return candidate
    counter = 2
    while f"{base}{suffix}{counter}" in existing:
        counter += 1
    return f"{base}{suffix}{counter}"


def _deck_net_names(named: Iterable[tuple[int, str]]) -> dict[int, str]:
    """``{net_id: the node name the written deck gives that net}`` for
    ``named`` -- each net's id and the name it is written under (its identity
    name, or its write-time alias), in circuit order (issue #9557).

    ``NetlistSpiceWriter`` hands every net ``tl::unique_name`` of its name
    over the names it has already given out, so a label drawn on several
    disconnected nets is written ``NAME``, ``NAME$1``, ``NAME$2``, ... The
    suffix exists only in the deck: in the circuit every one of those nets is
    still ``NAME``, so a leg minted from the bare label could not be told
    apart. This is the writer's own rule, its bitwise search for the next
    free ``$<n>`` included (a drawn ``NAME$1`` label takes part in the
    numbering); ``tests/test_pex_device_only_split_label.py`` keeps the two
    in step by comparing against a live writer run. A net the deck renames
    through a write-time alias (``spice_net_aliases``) is passed under that
    alias: the caller puts it in ``named`` in place of the identity name.
    """
    taken: set[str] = set()
    deck_names: dict[int, str] = {}
    for net_id, name in named:
        deck_name = name
        if deck_name in taken:
            # The writer's search: keep every high bit whose candidate is
            # already taken and drop the rest -- `t` for a run of taken
            # suffixes ``1..t``, so the next free one is ``t + 1``.
            index = 0
            for bit in range(30, -1, -1):
                index |= 1 << bit
                if f"{name}${index}" not in taken:
                    index &= ~(1 << bit)
            deck_name = f"{name}${index + 1}"
        taken.add(deck_name)
        deck_names[net_id] = deck_name
    return deck_names


def _terminal_star_positions_um(terminal_refs: list[Any]) -> list[tuple[float, float]]:
    """The approximate ``(x_um, y_um)`` location of each of ``terminal_refs``,
    read from its owning device's ``Device.trans`` (already reported in real
    micrometres -- unlike most of this module, no ``dbu`` scaling is needed).

    This is a **coarse** proxy for a terminal's true physical location
    (issue #592): KLayout's connectivity extraction records one placement
    transform per *device* (typically the center of its recognition shape),
    not a distinct position per terminal, so every terminal on the same
    device instance shares that device's single location. Good enough to
    rank a net's terminals by their approximate spread for the star-topology
    resistance split; not a substitute for true per-segment routing
    measurement (out of scope -- issue #592's deferred Option 2)."""
    positions: list[tuple[float, float]] = []
    for ref in terminal_refs:
        disp = ref.device().trans.disp
        positions.append((disp.x, disp.y))
    return positions


def _terminal_star_weights(positions: list[tuple[float, float]]) -> list[float]:
    """Normalized (sum to ``1.0``) per-terminal resistance-split weights for
    the star topology: proportional to each position's Euclidean distance
    from the centroid of ``positions``, so a terminal placed farther from a
    net's other terminals is assigned more of that net's total resistance --
    a coarse, position-aware stand-in for "farther terminals see more
    interconnect" without a full per-segment routing model (issue #592).

    Degenerates to an equal ``1/N`` split when every position coincides
    (including ``N == 1``, where the lone terminal necessarily sits at the
    "centroid") -- this is what makes a single-terminal net's star reduce to
    exactly the pre-#592 Gamma-shunt's one lumped resistor: same total value,
    not a smaller or larger one."""
    n = len(positions)
    if n == 0:
        return []
    cx = sum(p[0] for p in positions) / n
    cy = sum(p[1] for p in positions) / n
    distances = [math.hypot(x - cx, y - cy) for x, y in positions]
    total = sum(distances)
    if total <= 0.0:
        return [1.0 / n] * n
    return [d / total for d in distances]


def _distributed_rc_order(positions: list[tuple[float, float]]) -> list[int]:
    """An index permutation of ``positions`` approximating a physical tap
    order along a net's dominant spread axis (``--distributed-rc``, issue
    #977, Epic #709 Phase 2b): a ladder needs a linear chain, not an
    unordered set, so terminals must be placed in *some* sequence before
    :func:`_distributed_rc_segments` can derive adjacent-pair segment R/C.

    Finds the pair of positions with the greatest pairwise Euclidean
    distance (the same coarse "how spread out is this net" signal
    :func:`_terminal_star_weights` already leans on), projects every
    position onto the axis between that pair, and sorts by the projection
    -- a deterministic, position-only proxy for "which end is which" that
    needs no routing/skeleton geometry (:func:`_terminal_star_positions_um`'s
    own docstring: terminal position is a device-placement proxy, not true
    routed geometry).

    Degenerates to the input order (``[0, 1, ..., n - 1]``) for ``n <= 2``
    (nothing to order between two points) and whenever every position
    coincides (the projection axis is undefined) -- harmless, since every
    segment length is then ``0.0`` too and :func:`_distributed_rc_segments`'s
    equal-split fallback takes over regardless of order.
    """
    n = len(positions)
    if n <= 2:
        return list(range(n))

    best_pair = (0, 1)
    best_dist = -1.0
    for i in range(n):
        xi, yi = positions[i]
        for j in range(i + 1, n):
            xj, yj = positions[j]
            dist = math.hypot(xj - xi, yj - yi)
            if dist > best_dist:
                best_dist = dist
                best_pair = (i, j)
    if best_dist <= 0.0:
        return list(range(n))

    ai, aj = best_pair
    ax, ay = positions[ai]
    bx, by = positions[aj]
    ux, uy = bx - ax, by - ay
    norm = math.hypot(ux, uy)
    ux, uy = ux / norm, uy / norm
    projections = [
        ((x - ax) * ux + (y - ay) * uy, idx) for idx, (x, y) in enumerate(positions)
    ]
    projections.sort(key=lambda item: (item[0], item[1]))
    return [idx for _, idx in projections]


def _distributed_rc_segments(
    positions: list[tuple[float, float]],
    r_total_ohm: float,
    c_total_ff: float,
) -> tuple[list[int], list[float], list[float]]:
    """Break one net's total lumped resistance/capacitance into a chain
    ("ladder") along ``positions``' approximate physical order, for
    ``--distributed-rc`` (issue #977, Epic #709 Phase 2b) -- the multi-
    segment alternative to :func:`_inject_parasitics`'s star topology.

    Returns ``(order, segment_r_ohm, node_c_ff)``, all keyed to
    ``positions``' own indices:

    - ``order``: :func:`_distributed_rc_order`'s index permutation (length
      ``N``, one entry per terminal) -- the ladder's node sequence.
    - ``segment_r_ohm``: ``N - 1`` per-segment series resistances, one
      between each adjacent pair in ``order``. Each segment's share of
      ``r_total_ohm`` is proportional to that pair's Euclidean distance
      (its approximate physical length), so the segments always sum back
      to exactly ``r_total_ohm`` -- the same "legs sum back to the net's
      total" invariant :func:`_terminal_star_weights` already guarantees
      for the star topology.
    - ``node_c_ff``: ``N`` per-terminal ground capacitances, in ``order``'s
      sequence. Each terminal's share of ``c_total_ff`` is the *average* of
      its one or two adjacent segments' length share (an interior node
      touches two segments, an end node touches one) -- the standard "half
      the capacitance of each adjoining segment" lumped-element
      discretization of a distributed RC line. Node capacitances also sum
      back to exactly ``c_total_ff``.

    Degenerates to an equal split (``r_total_ohm / (N - 1)`` per segment,
    ``c_total_ff / N`` per node) when every position coincides -- the same
    "no spatial signal available" fallback :func:`_terminal_star_weights`
    already uses, and still conserves both totals.

    ``positions`` must have at least 2 entries -- a distributed ladder needs
    at least one segment; a net with 0 or 1 terminal has nothing to chain
    and stays on the star/Gamma-shunt path in :func:`_inject_parasitics`.
    """
    order = _distributed_rc_order(positions)
    n = len(order)
    ordered = [positions[i] for i in order]
    seg_lengths = [
        math.hypot(ordered[i + 1][0] - ordered[i][0], ordered[i + 1][1] - ordered[i][1])
        for i in range(n - 1)
    ]
    total_length = sum(seg_lengths)

    if total_length <= 0.0:
        segment_r_ohm = [r_total_ohm / (n - 1)] * (n - 1)
        node_c_ff = [c_total_ff / n] * n
        return order, segment_r_ohm, node_c_ff

    segment_r_ohm = [r_total_ohm * (length / total_length) for length in seg_lengths]
    node_c_ff = []
    for i in range(n):
        adjacent_lengths = seg_lengths[max(i - 1, 0) : min(i + 1, n - 1)]
        share = sum(adjacent_lengths) / (2.0 * total_length)
        node_c_ff.append(c_total_ff * share)
    return order, segment_r_ohm, node_c_ff


def _separate_pin_nets(circuit: Any, net: Any, names: tuple[str, ...]) -> list[Any]:
    """One pin net per name (issue #10720): ``net`` and its pin take the first,
    and each other name gets a new net and a pin after the existing ports, so
    ``nets[].pin_index`` keeps matching the written port positions."""
    net.name = names[0]
    for pin_id in [ref.pin().id() for ref in net.each_pin()]:
        circuit.rename_pin(pin_id, names[0])
    pin_nets = [net]
    for name in names[1:]:
        pin_nets.append(circuit.create_net(name))
        circuit.connect_pin(circuit.create_pin(name), pin_nets[-1])
    return pin_nets


def _node_holders(
    mapping: Any, coincident: tuple[tuple[int, ...], ...], hub_index: int
) -> tuple[list[int], dict[int, int]]:
    """The graph node of every leg (device legs, then pins), and the leg that
    holds each node: the hub, else a pin, else the node's first device leg. A
    pin comes before a device leg, so 0 ohm never leaves a pin unconnected."""
    graph_of_leg = [*mapping.graph_indices, *mapping.pin_indices]
    for group in coincident:
        graph_of_leg = [group[0] if g in group else g for g in graph_of_leg]
    first_pin = len(mapping.graph_indices)
    leg_of_graph = {graph_of_leg[hub_index]: hub_index}
    for i in (*range(first_pin, len(graph_of_leg)), *range(first_pin)):
        leg_of_graph.setdefault(graph_of_leg[i], i)
    return graph_of_leg, leg_of_graph


def emit_reduced_network(
    circuit: Any,
    res_class: Any,
    cap_class: Any,
    ground: Any,
    ground_uid: int,
    integ: Any,
    entry: dict[str, Any],
    net: Any,
    net_uid: int,
    terminal_refs: list[Any],
    graph_report: dict[str, Any],
    network: Any,
    mapping: Any,
    existing_names: set[str],
    instance_name: str,
    origin_id: int,
    record_slice_topology: bool,
    *,
    read_capacitance_ff: Callable[[Any], float],
    leg_base: str,
) -> tuple[Any, str, list[int], list[dict[str, Any]], int, float]:
    """Emit one net's Kron-reduced terminal network (issue #6899; the Stage
    3 netlist step of ``docs/design/extract-fidelity-roadmap.md`` 3.D3):
    one resistor per surviving terminal pair between per-terminal leg nets
    -- no hub, no star legs, no series-summed stub resistance in the
    current path.

    An explicitly mapped pin keeps the original net and its own node. A net
    with several pins gets one more pin net for each of the others (issue
    #10720). Otherwise the middle device terminal keeps the original net, which
    also serves as the coupling attachment point. Terminals the network
    calls coincident (0 ohm apart, issue #10576) share one leg net, a pin's
    net when a pin is among them, else the original net when the middle
    terminal is. The net's
    ground capacitance splits equally across the N emitted nodes (the
    documented first-increment rule; per-node capacitance from the graph
    itself is the roadmap's open question). Returns ``(hub, hub_name,
    leg_uids, terminal_reports, device_count, emitted_r_ohm)``.
    ``read_capacitance_ff`` reads each node capacitor's value back for the
    integrity record (see :func:`_emitted_capacitance_ff`). Each fresh leg
    is named after ``leg_base``, the node the written deck gives the net
    (issue #9557).
    """
    first_pin = len(terminal_refs)
    terminal_count = first_pin + len(mapping.pin_indices)
    hub_index = first_pin if mapping.pin_indices else terminal_count // 2
    legs = [net] * terminal_count
    leg_names = [entry["net"]] * terminal_count
    leg_uids = [net_uid] * terminal_count
    graph_of_leg, leg_of_graph = _node_holders(mapping, network.coincident, hub_index)
    if mapping.pin_names:
        legs[first_pin:] = _separate_pin_nets(circuit, net, mapping.pin_names)
        leg_names[first_pin:] = mapping.pin_names
        for i in range(first_pin + 1, terminal_count):
            _tag_slice_origin(legs[i], origin_id, record_slice_topology)
            leg_uids[i] = integ.add_node(spice_safe_net_name(leg_names[i]), origin_id)
    node_c_farad = entry["capacitance_ff"] * 1e-15 / len(leg_of_graph)
    device_count = 0
    terminal_reports: list[dict[str, Any]] = []
    for i, term_ref in enumerate(terminal_refs):
        device = term_ref.device()
        terminal_def = term_ref.terminal_def()
        holder = leg_of_graph[graph_of_leg[i]]
        if holder != hub_index:
            if holder == i:
                leg_name = _unique_net_name(leg_base, existing_names, suffix=f"__t{i}")
                existing_names.add(leg_name)
                legs[i] = circuit.create_net(leg_name)
                leg_names[i] = leg_name
                _tag_slice_origin(legs[i], origin_id, record_slice_topology)
                leg_uids[i] = integ.add_node(spice_safe_net_name(leg_name), origin_id)
            legs[i], leg_names[i] = legs[holder], leg_names[holder]
            leg_uids[i] = leg_uids[holder]
            device.disconnect_terminal(terminal_def.id())
            device.connect_terminal(terminal_def.id(), legs[i])
        terminal_reports.append(
            {
                "device": device.expanded_name(),
                "terminal": terminal_def.name,
                # Report-boundary escape (issue #1162), same rationale as
                # the star/ladder paths' own entries.
                "leg_net": spice_safe_net_name(leg_names[i]),
                # The geometry-derived graph terminal this leg was matched
                # to (issue #6899's terminal mapping).
                "graph_terminal": graph_report["terminals"][mapping.graph_indices[i]],
            }
        )
        if len(mapping.device_groups[i]) > 1:
            terminal_reports[-1]["graph_terminals"] = [
                graph_report["terminals"][j] for j in mapping.device_groups[i]
            ]
    for i in sorted(leg_of_graph.values()):
        node_cap = circuit.create_device(cap_class, f"{instance_name}_n{i}")
        node_cap.connect_terminal("A", legs[i])
        node_cap.connect_terminal("B", ground)
        node_cap.set_parameter("C", node_c_farad)
        device_count += 1
        integ.add_ground_capacitor(
            f"{instance_name}_n{i}",
            leg_uids[i],
            ground_uid,
            read_capacitance_ff(node_cap),
            origin_id,
        )
    emitted = 0.0
    for k, resistor in enumerate(network.resistors):
        resistor_ohm = max(resistor.resistance_ohm, _MIN_PARASITIC_R_OHM)
        r_dev = circuit.create_device(res_class, f"{instance_name}_g{k}")
        r_dev.connect_terminal("A", legs[leg_of_graph[resistor.terminal_a]])
        r_dev.connect_terminal("B", legs[leg_of_graph[resistor.terminal_b]])
        r_dev.set_parameter("R", resistor_ohm)
        device_count += 1
        emitted += resistor_ohm
        integ.add_resistor(
            f"{instance_name}_g{k}",
            leg_uids[leg_of_graph[resistor.terminal_a]],
            leg_uids[leg_of_graph[resistor.terminal_b]],
            resistor_ohm,
            origin_id,
        )
    return (
        legs[hub_index],
        leg_names[hub_index],
        leg_uids,
        terminal_reports,
        device_count,
        emitted,
    )
