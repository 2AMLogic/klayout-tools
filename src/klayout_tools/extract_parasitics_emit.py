"""SPICE device emitters behind ``_inject_parasitics`` (issue #8384): the
per-net distributed RC ladder, star, Gamma-shunt and lumped ground
capacitor/inductor branches, the reduced-network adapter, and the coupled-pair
``cc_*`` capacitors. They were split out of
:func:`klayout_tools.extract_parasitics._inject_parasitics` so that function is
left as an orchestrator under the complexity ceiling. Issue #6899 had already
moved the fourth per-net branch (``emit_reduced_network``) into
:mod:`klayout_tools.extract_terminal_topology`.

The topology, device naming, parameter values and integrity-record calls
moved verbatim, in their original order. That function's docstring is still
the reference for the model each branch writes. Two values stay in the
orchestrator so the canary tests can patch them on ``extract_parasitics``:

- the ladder's ``(order, segment_r_ohm, node_c_ff)`` split, computed there by
  ``_distributed_rc_segments`` and passed in;
- the capacitor read-back, passed in as ``EmitContext.read_capacitance_ff``.

This module is a leaf. Its import chain is ``extract_base ->
extract_terminal_topology -> extract_parasitic_body -> extract_star_gate_poly
-> this module`` (plus ``extract_abstract`` for instance-name sanitizing), and
it never imports ``extract`` or ``extract_parasitics``
(``tests/test_extract_base_imports.py`` pins that). Like the rest of the
parasitics subsystem it is a **private implementation module, not part of
the public API**.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .extract_abstract import _sanitize_instance_name
from .extract_base import _MIN_PARASITIC_R_OHM, spice_safe_net_name
from .extract_star_gate_poly import star_leg_resistances
from .extract_terminal_topology import (
    _deck_net_names,
    _tag_slice_origin,
    _unique_net_name,
    emit_reduced_network,
)
from .extract_top_cell_pins import circuit_spice_aliases


@dataclass
class EmitContext:
    """State shared by every emitter for one ``_inject_parasitics`` call.

    ``identity_name`` gives a net's unescaped identity spelling (it is
    ``_net_identity_name``, which lives one import level up). Both minting
    namespaces are derived from it once, over the circuit's nets in order,
    before anything is minted: ``existing_names``, the collision-avoidance
    namespace that fresh leg/hub nodes are minted into (mutated as nodes are
    created), and ``deck_names``, each net's name in the written deck, write-time
    aliases included (issue #9557; ``safe_spice_names`` is ``--safe-spice-names``,
    which aliases every duplicate). ``integ`` is the run's
    :class:`klayout_tools.parasitic_integrity.IntegrityRecordBuilder`.
    """

    circuit: Any
    res_class: Any
    cap_class: Any
    ind_class: Any
    ground: Any
    ground_uid: int
    integ: Any
    identity_name: Callable[[Any], str]
    record_slice_topology: bool
    read_capacitance_ff: Callable[[Any], float]
    safe_spice_names: bool = False
    existing_names: set[str] = field(init=False)
    deck_names: dict[int, str] = field(init=False)

    def __post_init__(self) -> None:
        named = [
            (net.cluster_id, self.identity_name(net)) for net in self.circuit.each_net()
        ]
        self.existing_names = {name for _, name in named}
        aliases = circuit_spice_aliases(
            self.circuit, all_duplicates=self.safe_spice_names
        )
        self.deck_names = _deck_net_names(
            [(net_id, aliases.get(net_id, name)) for net_id, name in named]
        )

    def leg_base(self, net_id: int, label: str) -> str:
        """What a leg net of the net ``net_id`` is named after: ``label``, its
        bare layout spelling, unless the written deck spells the net
        otherwise -- ``NAME$1`` on the second of two nets labelled ``NAME``
        (issue #9557). Its legs are then ``NAME$1__t<i>`` instead of
        colliding with the first net's ``NAME__t<i>``."""
        return self.deck_names.get(net_id, label)

    def mint_node(
        self, base: str, origin_id: int, suffix: str = "__par"
    ) -> tuple[str, Any, int]:
        """Create a fresh internal node descended from net ``base``.

        Returns ``(name, net, integrity_uid)``. The node is registered in
        ``existing_names`` and the integrity record, and tagged with its
        origin when slice topology is recorded.
        """
        name = _unique_net_name(base, self.existing_names, suffix=suffix)
        self.existing_names.add(name)
        node = self.circuit.create_net(name)
        _tag_slice_origin(node, origin_id, self.record_slice_topology)
        return name, node, self.integ.add_node(spice_safe_net_name(name), origin_id)

    def add_resistor(
        self, name: str, a: Any, b: Any, ohms: float, uids: tuple[int, int], owner: int
    ) -> None:
        """Create resistor ``name`` from ``a`` to ``b``, and record it."""
        r_dev = self.circuit.create_device(self.res_class, name)
        r_dev.connect_terminal("A", a)
        r_dev.connect_terminal("B", b)
        r_dev.set_parameter("R", ohms)
        self.integ.add_resistor(name, uids[0], uids[1], ohms, owner)

    def add_ground_capacitor(
        self, name: str, node: Any, node_uid: int, farad: float, owner: int
    ) -> None:
        """Create capacitor ``name`` from ``node`` to ground and record the
        value read back from the device."""
        cap = self.circuit.create_device(self.cap_class, name)
        cap.connect_terminal("A", node)
        cap.connect_terminal("B", self.ground)
        cap.set_parameter("C", farad)
        self.integ.add_ground_capacitor(
            name, node_uid, self.ground_uid, self.read_capacitance_ff(cap), owner
        )


@dataclass(frozen=True)
class NetSite:
    """One ``parasitic_nets`` entry resolved to its original net object.

    ``terminal_refs`` is the terminal snapshot taken before any terminal
    moves. ``r_total_ohm`` is the lumped R, already clamped to the
    resistor floor.
    """

    entry: dict[str, Any]
    net: Any
    net_uid: int
    origin_id: int
    instance_name: str
    terminal_refs: list[Any]
    r_total_ohm: float


@dataclass
class NetEmission:
    """What one net's emitter produced, consumed by the report and totals.

    ``hub``/``hub_uid`` is the coupling and ground-capacitor attachment
    point. ``r_count``/``c_count``/``l_count`` are the device counts.
    ``emitted_r_ohm`` is the resistance the netlist carries for this net.
    """

    hub: Any
    hub_name: str
    hub_uid: int
    emitted_r_ohm: float
    rc_model: str = "lumped"
    leg_uids: list[int] = field(default_factory=list)
    terminal_reports: list[dict[str, Any]] = field(default_factory=list)
    segment_reports: list[dict[str, Any]] = field(default_factory=list)
    pin_order: int | None = None
    r_count: int = 0
    c_count: int = 0
    l_count: int = 0
    inductance_nh: float = 0.0


def emit_distributed_ladder(
    ctx: EmitContext,
    site: NetSite,
    order: list[int],
    segment_r_ohm: list[float],
    node_c_ff: list[float],
) -> NetEmission:
    """Distributed (multi-segment) RC ladder (issue #977, Epic #709 Phase
    2b): one ground capacitor per ordered leg and ``N - 1`` series segment
    resistors between adjacent legs.

    The *middle* ladder position reuses the original net object, exactly
    like the star's ``hub = net``. That net may be a promoted top-level pin,
    and moving every position onto a fresh leg would orphan it inside the
    written ``.SUBCKT`` body. The middle leg is also the coupling attachment
    point, which is the "known simplification" in ``_inject_parasitics``'s
    docstring.
    """
    entry, net, origin_id = site.entry, site.net, site.origin_id
    # The legs descend from the node the deck gives this net, not from the
    # bare label two same-named nets share (issue #9557).
    leg_base = ctx.leg_base(origin_id, entry["net"])
    mid_index = len(order) // 2
    legs: list[Any] = [net] * len(order)
    leg_names: list[str] = [entry["net"]] * len(order)
    # Issue #2764: parallel integrity-record uids. The middle position
    # reuses `net_uid` the same way `legs`/`leg_names` reuse the net.
    leg_uids = [site.net_uid] * len(order)
    emission = NetEmission(
        net,
        entry["net"],
        site.net_uid,
        site.r_total_ohm,
        rc_model="distributed",
        leg_uids=leg_uids,
        pin_order=mid_index,
    )
    for position, terminal_index in enumerate(order):
        term_ref = site.terminal_refs[terminal_index]
        device = term_ref.device()
        terminal_def = term_ref.terminal_def()
        if position != mid_index:
            # The middle position is already connected to `net`.
            leg_names[position], legs[position], leg_uids[position] = ctx.mint_node(
                leg_base, origin_id, suffix=f"__t{terminal_index}"
            )
            device.disconnect_terminal(terminal_def.id())
            device.connect_terminal(terminal_def.id(), legs[position])

        ctx.add_ground_capacitor(
            f"{site.instance_name}_n{position}",
            legs[position],
            leg_uids[position],
            node_c_ff[position] * 1e-15,
            origin_id,
        )
        emission.c_count += 1
        emission.terminal_reports.append(
            {
                "device": device.expanded_name(),
                "terminal": terminal_def.name,
                # Report-boundary escape (issue #1162): the leg name is the
                # unescaped identity, and `spice_safe_net_name` makes this
                # JSON value match the netlist's own node spelling.
                "leg_net": spice_safe_net_name(leg_names[position]),
                "order": position,
                "capacitance_ff": round(node_c_ff[position], 6),
            }
        )

    for seg_index, seg_r_ohm in enumerate(segment_r_ohm):
        seg_r_ohm_clamped = max(seg_r_ohm, _MIN_PARASITIC_R_OHM)
        ctx.add_resistor(
            f"{site.instance_name}_seg{seg_index}",
            legs[seg_index],
            legs[seg_index + 1],
            seg_r_ohm_clamped,
            (leg_uids[seg_index], leg_uids[seg_index + 1]),
            origin_id,
        )
        emission.r_count += 1
        emission.segment_reports.append(
            {
                "net_a": spice_safe_net_name(leg_names[seg_index]),
                "net_b": spice_safe_net_name(leg_names[seg_index + 1]),
                "resistance_ohm": round(seg_r_ohm_clamped, 4),
            }
        )

    emission.hub = legs[mid_index]
    emission.hub_name = leg_names[mid_index]
    return emission


def emit_reduced_branch(
    ctx: EmitContext, site: NetSite, network: Any, mapping: Any
) -> NetEmission:
    """Graph-reduced terminal network (issue #6899): adapts
    :func:`klayout_tools.extract_terminal_topology.emit_reduced_network` to
    a :class:`NetEmission`. ``mapping`` and the graph report are non-None
    whenever ``reduced_network_plan`` returned a plan."""
    hub, hub_name, leg_uids, terminal_reports, device_count, emitted_r_ohm = (
        emit_reduced_network(
            ctx.circuit,
            ctx.res_class,
            ctx.cap_class,
            ctx.ground,
            ctx.ground_uid,
            ctx.integ,
            site.entry,
            site.net,
            site.net_uid,
            site.terminal_refs,
            site.entry["resistance_graph"],
            network,
            mapping,
            ctx.existing_names,
            site.instance_name,
            site.origin_id,
            ctx.record_slice_topology,
            read_capacitance_ff=ctx.read_capacitance_ff,
            leg_base=ctx.leg_base(site.origin_id, site.entry["net"]),
        )
    )
    return NetEmission(
        hub,
        hub_name,
        site.net_uid,
        emitted_r_ohm,
        rc_model="reduced",
        leg_uids=leg_uids,
        terminal_reports=terminal_reports,
        r_count=len(network.resistors),
        c_count=device_count - len(network.resistors),
    )


def emit_star_topology(
    ctx: EmitContext, site: NetSite, hub_only: frozenset[int]
) -> NetEmission:
    """Star topology (issue #592). The net itself is the hub, and every
    device terminal moves to a fresh leg net with a series resistor back to
    the hub. The resistor is the net's total R times the terminal's weight
    (poly on the gate legs only, issue #9918 -- ``star_leg_resistances``).

    Terminals in ``hub_only`` stay on the hub with no leg or resistor. These
    are all terminals under ``drop-r`` (issue #3056) and the body-class
    terminals under ``drop-r-body`` (issue #7317).
    """
    entry, net, origin_id = site.entry, site.net, site.origin_id
    emission = NetEmission(net, entry["net"], site.net_uid, site.r_total_ohm)
    leg_ohms = star_leg_resistances(
        site.r_total_ohm, entry.get("by_layer"), site.terminal_refs, hub_only
    )
    for i, (term_ref, leg_r_ohm) in enumerate(
        zip(site.terminal_refs, leg_ohms, strict=True)
    ):
        if i in hub_only:
            emission.terminal_reports.append(
                {
                    "device": term_ref.device().expanded_name(),
                    "terminal": term_ref.terminal_def().name,
                    "leg_net": spice_safe_net_name(emission.hub_name),
                    "resistance_ohm": 0.0,
                }
            )
            continue
        leg_name, leg, leg_uid = ctx.mint_node(
            ctx.leg_base(origin_id, entry["net"]), origin_id, suffix=f"__t{i}"
        )
        device = term_ref.device()
        terminal_def = term_ref.terminal_def()
        device.disconnect_terminal(terminal_def.id())
        device.connect_terminal(terminal_def.id(), leg)

        leg_r_ohm = max(leg_r_ohm, _MIN_PARASITIC_R_OHM)
        ctx.add_resistor(
            f"{site.instance_name}_t{i}",
            leg,
            net,
            leg_r_ohm,
            (leg_uid, site.net_uid),
            origin_id,
        )
        emission.r_count += 1
        emission.leg_uids.append(leg_uid)
        emission.terminal_reports.append(
            {
                "device": device.expanded_name(),
                "terminal": terminal_def.name,
                "leg_net": spice_safe_net_name(leg_name),
                "resistance_ohm": round(leg_r_ohm, 4),
            }
        )
    return emission


def emit_gamma_shunt(ctx: EmitContext, site: NetSite, drop_r: bool) -> NetEmission:
    """The pre-#592 Gamma-shunt fallback, used for a net with no device
    terminal. One resistor runs from the net to a fresh internal hub, and
    the ground capacitor (added later by :func:`emit_lumped_ground_branch`)
    hangs off that hub. Under ``drop-r`` (issue #3056) there is no series R
    and no fresh node, so the net itself is the hub."""
    entry, net = site.entry, site.net
    if drop_r:
        return NetEmission(net, entry["net"], site.net_uid, site.r_total_ohm)
    hub_name, hub, hub_uid = ctx.mint_node(entry["net"], site.origin_id)
    ctx.add_resistor(
        site.instance_name,
        net,
        hub,
        site.r_total_ohm,
        (site.net_uid, hub_uid),
        site.origin_id,
    )
    return NetEmission(hub, hub_name, hub_uid, site.r_total_ohm, r_count=1)


def emit_lumped_ground_branch(
    ctx: EmitContext,
    site: NetSite,
    emission: NetEmission,
    *,
    drop_c: bool,
    mom_rlc_inductor: tuple[str, float] | None,
) -> None:
    """The lumped (star/Gamma-shunt) net's ground capacitor, written as
    ``hub --C--> ground`` and updating ``emission`` in place.

    For the net ``mom_rlc_inductor`` names (issue #988, Epic #709 Phase 3a),
    one series inductor goes in front of the capacitor:
    ``hub --L--> <fresh node> --C--> ground``. ``drop-c-ground`` (issue
    #3056) omits both. The net name in ``mom_rlc_inductor`` is
    caller-supplied, so it is compared against the re-escaped spelling
    (issue #1162).
    """
    entry, origin_id = site.entry, site.origin_id
    c_ground_node, c_ground_uid = emission.hub, emission.hub_uid
    if (
        mom_rlc_inductor is not None
        and not drop_c
        and spice_safe_net_name(entry["net"]) == mom_rlc_inductor[0]
    ):
        emission.inductance_nh = mom_rlc_inductor[1]
        l_node_name, l_node, l_node_uid = ctx.mint_node(
            entry["net"], origin_id, suffix="__l"
        )
        l_dev = ctx.circuit.create_device(ctx.ind_class, f"{site.instance_name}_l")
        l_dev.connect_terminal("A", emission.hub)
        l_dev.connect_terminal("B", l_node)
        l_dev.set_parameter("L", emission.inductance_nh * 1e-9)
        c_ground_node, c_ground_uid = l_node, l_node_uid
        ctx.integ.add_inductor(
            f"{site.instance_name}_l", emission.hub_uid, l_node_uid, origin_id
        )
        emission.l_count = 1
    if not drop_c:
        ctx.add_ground_capacitor(
            site.instance_name,
            c_ground_node,
            c_ground_uid,
            entry["capacitance_ff"] * 1e-15,
            origin_id,
        )
        emission.c_count = 1


def _next_instance_name(counts: dict[str, int], net_name: str) -> str:
    """A unique device instance base name for an entry on ``net_name``
    (issue #765). Two entries can share a ``net`` string, so the first keeps
    the sanitized name and each later one gets a ``_dup<n>`` suffix."""
    base = _sanitize_instance_name(net_name)
    dup_count = counts.get(base, 0)
    counts[base] = dup_count + 1
    return base if dup_count == 0 else f"{base}_dup{dup_count}"


def emit_coupling_capacitors(
    ctx: EmitContext,
    coupled_pairs: list[dict[str, Any]] | tuple[()],
    hub_by_net: dict[int, Any],
    hub_uid_by_net: dict[int, int],
) -> tuple[float, int]:
    """One two-terminal ``cc_*`` capacitor per coupled net pair, written
    between the two nets' **hub** nodes (issue #760). Returns
    ``(total_cc_ff, cc_count)``.

    The hubs are looked up by the pair's ``net_a_id``/``net_b_id`` (issue
    #9516), so two nets sharing a label each get their own capacitors. A
    pair whose ``cc_<net_a>_<net_b>`` name an earlier pair already took --
    two pairs between the same two *names* -- gets ``_dup<n>`` appended, the
    per-net instance-name convention of issue #765, so every capacitor
    reaches the netlist under its own name.

    A pair naming a net with no hub is skipped rather than raised. That
    should not happen, because a net with coupling geometry always reaches
    ``parasitic_nets``. Each capacitor is recorded with
    ``kind="coupling"`` (issue #2764), so it never joins the ground
    capacitance reconciliation.
    """
    total_cc_ff = 0.0
    cc_count = 0
    name_counts: dict[str, int] = {}
    for pair in coupled_pairs:
        hub_a = hub_by_net.get(pair["net_a_id"])
        hub_b = hub_by_net.get(pair["net_b_id"])
        if hub_a is None or hub_b is None:
            continue
        name = "cc_" + _next_instance_name(
            name_counts, f"{pair['net_a']}_{pair['net_b']}"
        )
        cc_dev = ctx.circuit.create_device(ctx.cap_class, name)
        cc_dev.connect_terminal("A", hub_a)
        cc_dev.connect_terminal("B", hub_b)
        cc_dev.set_parameter("C", pair["capacitance_ff"] * 1e-15)
        total_cc_ff += pair["capacitance_ff"]
        cc_count += 1
        ctx.integ.add_coupling_capacitor(
            name,
            hub_uid_by_net[pair["net_a_id"]],
            hub_uid_by_net[pair["net_b_id"]],
            pair["capacitance_ff"],
        )
    return total_cc_ff, cc_count
