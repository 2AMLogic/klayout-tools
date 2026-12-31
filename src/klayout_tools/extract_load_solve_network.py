"""Layout geometry to the resistor graph of one ``--load-solve`` net (issue
#12099).

The conductors, contacts, vias and port placement are those of
``--resistance-graph`` with declared ports
(:mod:`klayout_tools.extract_declared_ports`), so a load solve and a
``--resistance-port`` measurement read the same network. Two things differ,
both because one solve's cost does not grow with the number of terminals: no
terminal cap applies, and the mesh around contacts keeps the grading budget of
a two-terminal net.

Every island of the named net goes into one graph. A load on an island no
reference port reaches is reported by the solve, not dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._time_budget import checked
from .decks.finfet import FinFETExtractionDeck
from .extract_base import ExtractError
from .extract_cut_resistance import cut_resistance_resolver
from .extract_declared_port_geometry import declared_electrodes
from .extract_declared_port_terminals import (
    _report_net_name,
    declared_ties,
    device_terminal_owners,
    tied_device_ports,
)
from .extract_graph_mos import mos_sd_layers
from .extract_graph_ports import _graph_landings_and_ports
from .extract_parasitics_roles import _build_non_metal_roles
from .extract_resistance_graph import (
    PortInput,
    ResistanceGraph,
    RoleInput,
    build_resistance_graph,
)
from .extract_sub_metals import SubMetalLanding, sub_metal_landings

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .extract_declared_ports import ResistancePort
    from .extract_graph_mos import GraphRole
    from .extract_load_solve import LoadCase


@dataclass
class LoadNetwork:
    """The solvable graph. ``node_of`` maps each placed port and load name to
    its graph node; ``unattached`` names those that reach no conductor."""

    graph: ResistanceGraph
    node_of: dict[str, str]
    unattached: dict[str, str]
    diagnostics: list[dict[str, Any]]


@dataclass
class _NetGeometry:
    """The named net's conductors and cuts, merged over its islands."""

    roles: list[GraphRole]
    contacts: kdb.Region | None
    vias: list[kdb.Region]
    sub_metals: list[SubMetalLanding]


def _named_nets(circuit: kdb.Circuit, name: str) -> list[kdb.Net]:
    """The nets ``parasitics.nets[].net`` spells ``name``."""
    nets = [net for net in circuit.each_net() if net.cluster_id != 0]
    found = [net for net in nets if _report_net_name(net) == name]
    if not found:
        offered = sorted({_report_net_name(net) for net in nets})
        more = f", +{len(offered) - 10} more" if len(offered) > 10 else ""
        raise ExtractError(
            f"--load-solve: the netlist has no net {name!r} (spell it as "
            f"parasitics.nets[].net does; nets: {', '.join(offered[:10])}{more})"
        )
    return found


def _union(regions: Sequence[kdb.Region]) -> kdb.Region:
    import klayout.db as kdb

    total = kdb.Region()
    for region in regions:
        total += region
    return total.merged()


def _polygons(
    l2n: kdb.LayoutToNetlist, nets: Sequence[kdb.Net], indices: Sequence[int]
) -> kdb.Region:
    return _union(
        [l2n.polygons_of_net(net, index) for net in checked(nets) for index in indices]
    )


def _registered_layers(
    l2n: kdb.LayoutToNetlist, deck: ExtractionDeck
) -> dict[str, int]:
    """The registered layers under the names a planar deck gives them. A FinFET
    deck numbers its metals and vias from 1 and registers a resistor-bearing
    metal as ``..._terminals`` (:mod:`klayout_tools.extract_finfet`)."""
    layers = {name: l2n.layer_index(name) for name in l2n.layer_names()}
    if not isinstance(deck, FinFETExtractionDeck):
        return layers
    stack = [name for name in layers if name.startswith(("metal", "via"))]
    registered = {name: layers.pop(name) for name in stack}
    for level in range(len(deck.metals)):
        plain = f"metal{level + 1}"
        index = registered.get(f"{plain}_terminals", registered.get(plain))
        if index is not None:
            layers[f"metal{level}"] = index
    for level in range(len(deck.vias)):
        if f"via{level + 1}" in registered:
            layers[f"via{level}"] = registered[f"via{level + 1}"]
    return layers


def _net_geometry(
    l2n: kdb.LayoutToNetlist,
    nets: Sequence[kdb.Net],
    layers: dict[str, int],
    deck: ExtractionDeck,
    pdeck: ParasiticsDeck,
) -> _NetGeometry:
    """The roles, contacts, vias and sub-metal cuts of ``nets``."""
    roles: list[GraphRole] = []
    for name, rc, include, subtract in _build_non_metal_roles(
        deck, layers, pdeck, resistance_graph=True
    ):
        if rc is not None and rc.sheet_res_ohm_sq is None:
            continue  # capacitance-only poly (#12312): no resistive conductor
        region = _polygons(l2n, nets, include) - _polygons(l2n, nets, subtract)
        if not region.is_empty():
            sheet = rc.sheet_res_ohm_sq if rc else None
            roles.append((name, sheet, region, None))
    for level, rc in enumerate(pdeck.metals):
        name = f"metal{level}"
        if name not in layers:
            continue
        region = _polygons(l2n, nets, [layers[name]])
        if not region.is_empty():
            roles.append((name, rc.sheet_res_ohm_sq if rc else None, region, None))

    def cuts(name: str) -> kdb.Region | None:
        return _polygons(l2n, nets, [layers[name]]) if name in layers else None

    by_level: dict[tuple[str, Any], list[kdb.Region]] = {}
    for net in checked(nets):
        for cut in sub_metal_landings(l2n, net, deck, layers):
            by_level.setdefault((cut.level, cut.joins), []).append(cut.region)
    return _NetGeometry(
        roles,
        cuts("contact"),
        [cuts(f"via{i}") or _union([]) for i in range(len(deck.vias))],
        [
            SubMetalLanding(level, joins, _union(regions))
            for (level, joins), regions in by_level.items()
        ],
    )


def _diffusion_contacts(
    geometry: _NetGeometry, pdeck: ParasiticsDeck
) -> kdb.Region | None:
    """The cuts a source or drain can be reached through."""
    region = geometry.contacts if pdeck.diffusion_contacts else None
    conductors = {name: shape for name, _, shape, _ in geometry.roles}
    for cut in geometry.sub_metals:
        conductor = conductors.get(cut.level)
        if cut.joins == "diffusion" and conductor is not None:
            landed = cut.region.merged().overlapping(conductor)
            region = landed if region is None else region + landed
    return region


def _device_ports(
    case: LoadCase,
    l2n: kdb.LayoutToNetlist,
    nets: Sequence[kdb.Net],
    layers: dict[str, int],
    deck: ExtractionDeck,
    places: Sequence[ResistancePort],
    dbu: float,
) -> tuple[list[GraphRole], dict[str, tuple[PortInput, tuple[Any, ...]]]]:
    """The zero-sheet diffusion and graph ports of the device-terminal
    entries, over every island of the net."""
    import klayout.db as kdb

    sd_layers = (
        mos_sd_layers(l2n, deck.mos_flavours)
        if case.deck.diffusion_contacts or any(level.cuts for level in deck.sub_metals)
        else None
    )
    try:
        owners = device_terminal_owners(
            places, nets, has_diffusion_contacts=sd_layers is not None
        )
        diffusion: dict[str, kdb.Region] = {}
        tied: dict[str, tuple[PortInput, tuple[Any, ...]]] = {}
        for net in checked(nets) if owners else ():
            geometry = _net_geometry(l2n, [net], layers, deck, case.deck)
            roles, ports = tied_device_ports(
                l2n,
                net,
                sd_layers,
                _diffusion_contacts(geometry, case.deck),
                dbu,
                places,
                owners,
            )
            for name, _sheet, region, _drawn in roles:
                diffusion[name] = diffusion.get(name, kdb.Region()) + region
            for name, (port, members) in ports.items():
                earlier, had = tied.get(name, (PortInput(name, ()), ()))
                tied[name] = (
                    PortInput(name, earlier.patches + port.patches),
                    had + members,
                )
    except ExtractError as exc:
        message = str(exc).replace("--resistance-port", "--load-solve")
        raise ExtractError(message) from exc
    zero_sheet: list[GraphRole] = [
        (name, 0.0, region.merged(), None) for name, region in diffusion.items()
    ]
    return zero_sheet, tied


def build_load_network(
    case: LoadCase,
    circuit: kdb.Circuit,
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    dbu: float,
) -> LoadNetwork:
    """The graph of the case's net with its ports and loads as terminals."""
    import klayout.db as kdb

    layers = _registered_layers(l2n, deck)
    nets = _named_nets(circuit, case.net)
    geometry = _net_geometry(l2n, nets, layers, deck, case.deck)
    places = [*case.ports, *case.loads]

    cell_box = kdb.Box()
    for level, rc in enumerate(case.deck.metals):
        if rc is not None and f"metal{level}" in layers:
            cell_box += l2n.layer_by_index(layers[f"metal{level}"]).bbox()
    regions = {name: region for name, _rs, region, _drawn in geometry.roles}
    attached, electrode_of, _declared, missed = declared_electrodes(
        regions, [p for p in places if p.terminals is None], cell_box, dbu
    )
    diffusion, device_ports = _device_ports(case, l2n, nets, layers, deck, places, dbu)
    ties = declared_ties(places, device_ports)
    attached += ties[0]
    electrode_of.update(ties[1])
    missed += ties[3]

    roles = diffusion + geometry.roles
    joins = _graph_landings_and_ports(
        roles,
        geometry.contacts,
        geometry.vias,
        dbu,
        cut_resistance_resolver(None, case.deck),
        geometry.sub_metals,
    )
    graph = build_resistance_graph(
        [
            RoleInput(name, sheet_res, tuple(region.merged().each()))
            for name, sheet_res, region, _drawn in roles
        ],
        attached,
        joins.landings,
        dbu,
        max_cells=case.limits.max_mesh_cells,
        max_nodes=case.limits.max_nodes,
        max_edges=4 * case.limits.max_nodes,
        max_terminals=len(attached),
        mesh_terminals=2,
    )
    terminals = dict(graph.terminals)
    return LoadNetwork(
        graph,
        {
            name: terminals[electrode]
            for name, electrode in electrode_of.items()
            if electrode in terminals
        },
        {d.detail["port"]: d.message for d in missed},
        [
            {"code": d.code, "message": d.message, "detail": d.detail}
            for d in (*missed, *graph.diagnostics)
        ],
    )
