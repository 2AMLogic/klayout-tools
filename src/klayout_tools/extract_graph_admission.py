"""Ownership-grouped admission of a net's ports to the resistance-graph
builder (issue #10135).

:func:`klayout_tools.extract_resistance_graph.build_resistance_graph` refuses
a net with more terminals than ``max_terminals``, counting every port. On a
deck without curated diffusion contacts (sky130) a MOS source or drain is not
a graph conductor, so each of its one-sided contacts is a port of its own: a
contacted parallel-finger net is refused before the card-terminal grouping
that ``klt pex --resistance-network`` applies at emission (issue #9965) can
reduce it.

Over the cap, :func:`group_owned_ports` builds the contacts and faces owned
by one extracted card terminal as one port, the way a deck with
diffusion contacts builds a device face: an equipotential reaching the
conductor through several patches. The card terminals on one diffusion
region shared by abutting fingers hold its contacts together, as one port
(issue #12535). Unowned landings and pins keep counting individually. A port
contested for any other reason prevents grouping. A card whose ports
reach separate conductors retains those individual ports.
:func:`build_admitted_graph` runs the whole admission and names both counts
on a terminal-cap refusal, and why when the adjusted count is unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ._unionfind import UnionFind
from .extract_graph_budget import note_graph_size
from .extract_graph_mesh import MeshLines, exceeded_caps
from .extract_network_mapping import SharedPortOwner, shared_port_holders
from .extract_resistance_graph_caps import ResistanceGraphCaps, size_caps

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .extract_network_mapping import PortOwner
    from .extract_resistance_graph import (
        GraphDiagnostic,
        LandingInput,
        PortInput,
        ResistanceGraph,
        RoleInput,
    )

_Card = tuple[int, int]
#: The card terminals holding a port: one, or all those on a shared region.
_Holder = tuple[_Card, ...]


@dataclass(frozen=True)
class PortGrouping:
    """One net's ports with each card terminal's contacts counted once.

    ``owners`` is the card ownership of every owned port, or ``None`` when a
    safe grouping cannot be verified. ``cards`` maps each merged port to
    its original contacts and faces. Without ``owners``, ``unverified_reason``
    says why and ``unverified_limits`` names the caps of a ``build_limit``."""

    ports: tuple[PortInput, ...]
    owners: tuple[PortOwner, ...] | None
    raw_terminals: int
    cards: tuple[tuple[str, tuple[PortInput, ...]], ...]
    unverified_reason: str | None = None
    unverified_limits: tuple[str, ...] = ()

    @property
    def adjusted_terminals(self) -> int | None:
        return None if self.owners is None else len(self.ports)


def _port_holders(owners: Sequence[PortOwner]) -> dict[str, _Holder] | None:
    """Port name -> the card terminals holding it: the one claiming it, or
    those on its shared diffusion region. ``None`` when a port has several
    owners for any other reason."""
    shared = shared_port_holders(owners)
    if shared is None:
        return None
    return {
        name: shared.get(name, ((device, terminal),))
        for device, terminal, name in owners
    }


def _claim(card: _Card, name: str, shared: bool) -> PortOwner:
    """``card``'s claim on port ``name``: ``shared`` with the other card
    terminals on its diffusion region, or its own."""
    return SharedPortOwner(*card, name) if shared else (*card, name)


def _card_port(members: Sequence[PortInput]) -> PortInput:
    """The card's port: every contact patch of ``members``, named after the
    first contact in the device-terminal vocabulary."""
    from .extract_resistance_graph import PortInput

    first = min(members, key=lambda port: port.name)
    patches = sorted(
        (patch for port in members for patch in port.patches),
        key=lambda patch: (
            patch[1].bottom,
            patch[1].left,
            patch[1].top,
            patch[1].right,
        ),
    )
    return PortInput(first.name.replace("via@", "device@", 1), tuple(patches))


def group_owned_ports(
    ports: Sequence[PortInput], owners: Sequence[PortOwner]
) -> PortGrouping:
    """Combine contacts and faces owned by the same card terminal, or by
    the card terminals on one shared diffusion region.

    A port with several owners for any other reason leaves every port
    ungrouped. A holder whose port name an existing port (a device-body edge)
    already has keeps its contacts as individually owned ports."""
    claimed = _port_holders(owners)
    if claimed is None:
        return PortGrouping(tuple(ports), None, len(ports), (), "conflicting_owners")
    by_name = {port.name: port for port in ports}
    by_holder: dict[_Holder, list[PortInput]] = {}
    for name, holder in sorted(claimed.items()):
        if name in by_name:
            by_holder.setdefault(holder, []).append(by_name[name])
    merged: list[tuple[PortInput, tuple[PortInput, ...]]] = []
    card_owners: list[PortOwner] = []
    for holder, members in sorted(by_holder.items()):
        port = _card_port(members)
        shared = len(holder) > 1
        if port.name in by_name and claimed.get(port.name) != holder:
            card_owners.extend(
                _claim(card, member.name, shared)
                for card in holder
                for member in members
            )
            continue
        merged.append((port, tuple(members)))
        card_owners.extend(_claim(card, port.name, shared) for card in holder)
    grouped = {member.name for _port, members in merged for member in members}
    return PortGrouping(
        tuple(
            sorted(
                (
                    *(port for port in ports if port.name not in grouped),
                    *(port for port, _members in merged),
                ),
                key=lambda port: port.name,
            )
        ),
        tuple(card_owners),
        len(ports),
        tuple((port.name, members) for port, members in merged if len(members) > 1),
    )


def _reached_roots(graph: ResistanceGraph, joined: set[str]) -> dict[str, set[str]]:
    """Merged node -> the conductor components its own attachments reach,
    with every merged node removed from the graph's connectivity."""
    components = UnionFind()
    for edge in graph.edges:
        if edge.a not in joined and edge.b not in joined:
            components.union(edge.a, edge.b)
    # Removing a card node also removes any physical via edges that reused
    # it. Restore connectivity only among pieces touched by the same cut.
    for pieces in graph.shared_landing_pieces:
        for piece in pieces[1:]:
            components.union(pieces[0], piece)
    reached: dict[str, set[str]] = {node: set() for node in joined}
    for edge in graph.edges:
        if edge.kind == "in_plane":
            for port, piece in ((edge.a, edge.b), (edge.b, edge.a)):
                if port in joined:
                    reached[port].add(components.find(piece))
    return reached


def split_card_ports(graph: ResistanceGraph, grouping: PortGrouping) -> PortGrouping:
    """``grouping`` with every merged port whose patches reach more than one
    conductor component -- the merged port nodes aside -- replaced by its
    contacts. The raw graph reports such a card ``terminals_disconnected``
    and emission keeps the legacy star; merged, the port would tie the
    conductors through the card."""
    cards = dict(grouping.cards)
    if not cards:
        return grouping
    node_of = dict(graph.terminals)
    reached = _reached_roots(graph, {node_of[name] for name in cards})
    split = {
        name
        for name, node in node_of.items()
        if name in cards and len(reached[node]) > 1
    }
    # A merged node with one unattached patch can otherwise hide an isolated port.
    split.update(
        d.detail["port"]
        for d in graph.diagnostics
        if d.code == "unattached_port" and d.detail.get("port") in cards
    )
    if not split:
        return grouping
    owners: list[PortOwner] = []
    for owner in grouping.owners or ():
        device, terminal, name = owner
        owned = [member.name for member in cards[name]] if name in split else [name]
        # A shared region's terminals keep sharing each of its contacts.
        shared = isinstance(owner, SharedPortOwner)
        owners.extend(_claim((device, terminal), port, shared) for port in owned)
    return PortGrouping(
        tuple(
            sorted(
                (
                    *(port for port in grouping.ports if port.name not in split),
                    *(member for name in split for member in cards[name]),
                ),
                key=lambda port: port.name,
            )
        ),
        tuple(owners),
        grouping.raw_terminals,
        tuple((name, members) for name, members in grouping.cards if name not in split),
    )


def _unverified(ports: Sequence[PortInput], probe: ResistanceGraph) -> PortGrouping:
    """The raw ports, kept because the connectivity check ``probe`` was
    refused: by the named caps, or by geometry with no exact decomposition."""
    refusal = probe.diagnostics[0]
    reason = refusal.code
    limits: tuple[str, ...] = ()
    if reason == "graph_too_large":
        reason = "build_limit"
        # The cell cap's detail names the polygon, not the cap.
        limits = tuple(sorted(exceeded_caps(refusal.detail))) or ("max_cells",)
    return PortGrouping(tuple(ports), None, len(ports), (), reason, limits)


def build_connectivity_graph(
    roles: Sequence[RoleInput],
    ports: Sequence[PortInput],
    landings: Sequence[LandingInput],
    dbu: float,
    caps: ResistanceGraphCaps | None = None,
) -> ResistanceGraph:
    """Which conductor each port and landing of one net reaches, on the
    coarsest mesh that says so (issue #11991). **Never solve it**: its
    resistances mean nothing.

    Each polygon is cut on its own vertex grid only, without the port, landing
    and grading lines of ``build_resistance_graph``. A patch that overlaps or
    abuts a piece of either mesh reaches the same conductor, so the components
    are the same with far fewer pieces. Coefficients are not needed. The
    terminal cap of ``caps`` does not apply, since nothing here is sized by
    the terminal count; the cell, node and edge caps do."""
    from .extract_resistance_graph import (
        DEFAULT_MAX_DECOMPOSITION_CELLS,
        MAX_GRAPH_EDGES,
        MAX_GRAPH_NODES,
        _build,
        _GraphBuilder,
    )

    given = size_caps(caps)
    builder = _GraphBuilder(
        list(roles),
        list(ports),
        list(landings),
        dbu,
        given.get("max_cells", DEFAULT_MAX_DECOMPOSITION_CELLS),
    )
    builder.merge_polygons()
    meshes = [MeshLines([], []) for role in roles for _ in builder.polygons[role.name]]
    return _build(
        builder,
        meshes,
        given.get("max_nodes", MAX_GRAPH_NODES),
        given.get("max_edges", MAX_GRAPH_EDGES),
    )


def _with_counts(
    diagnostic: GraphDiagnostic, grouping: PortGrouping
) -> GraphDiagnostic:
    """The terminal-cap diagnostic with the raw and the ownership-adjusted
    port count beside the count the cap compared, and why when the adjusted
    count is unknown."""
    if diagnostic.code != "graph_too_large" or "max_terminals" not in diagnostic.detail:
        return diagnostic
    detail = {
        **diagnostic.detail,
        "raw_terminals": grouping.raw_terminals,
        "adjusted_terminals": grouping.adjusted_terminals,
    }
    if grouping.unverified_reason is not None:
        detail["adjusted_terminals_reason"] = grouping.unverified_reason
    if grouping.unverified_limits:
        detail["adjusted_terminals_limits"] = list(grouping.unverified_limits)
    return replace(diagnostic, detail=detail)


def build_admitted_graph(
    roles: Sequence[RoleInput],
    ports: Sequence[PortInput],
    landings: Sequence[LandingInput],
    dbu: float,
    owners: Sequence[PortOwner],
    caps: ResistanceGraphCaps | None,
) -> tuple[ResistanceGraph, PortGrouping | None]:
    """One net's graph, built from the ownership-grouped ports when the raw
    port count is over the terminal cap and a card owns a contact or face.

    Returns the graph and the grouping it was built from, or ``None`` for
    the grouping when the raw ports were admitted unexamined."""
    from .extract_resistance_graph import MAX_GRAPH_TERMINALS, build_resistance_graph

    def build(candidates: Sequence[PortInput]) -> ResistanceGraph:
        note_graph_size(sum(port.terminal for port in candidates))
        graph = build_resistance_graph(
            list(roles), list(candidates), list(landings), dbu, **size_caps(caps)
        )
        note_graph_size(len(graph.terminals), len(graph.nodes))
        return graph

    max_terminals = (caps or {}).get("max_terminals", MAX_GRAPH_TERMINALS)
    if not owners or len(ports) <= max_terminals:
        return build(ports), None
    grouping = group_owned_ports(ports, owners)
    if grouping.cards and len(grouping.ports) > max_terminals:
        # The net is refused below whatever this finds: the check settles the
        # count the refusal names, so the terminal cap does not apply to it
        # (issue #11991). Only the proposed ties need named terminals. Keep
        # every other port as an internal node, with its patches intact.
        tied = {name for name, _ in grouping.cards}
        named = [replace(p, terminal=p.name in tied) for p in grouping.ports]
        probe = build_connectivity_graph(roles, named, landings, dbu, caps)
        if probe.status == "ok":
            grouping = split_card_ports(probe, grouping)
        else:
            grouping = _unverified(ports, probe)
        graph = build(grouping.ports)
    else:
        graph = build(grouping.ports)
        if graph.status == "ok":
            verified = split_card_ports(graph, grouping)
            if verified is not grouping:
                grouping = verified
                graph = build(grouping.ports)
    if graph.status != "ok":
        graph = replace(
            graph,
            diagnostics=tuple(_with_counts(d, grouping) for d in graph.diagnostics),
        )
    return graph, grouping
