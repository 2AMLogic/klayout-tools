"""Layout geometry to one resistor network for ``--on-resistance-port``
(issue #12011).

The two port nets' conductors are meshed together by
:func:`klayout_tools.extract_resistance_graph.build_resistance_graph`, one
namespace of conductor roles per net, with the two declared ports as the only
terminals. Each selected MOS device then adds one resistor,
``ohm_um / W_um``, between the source and drain diffusion it touches.
Diffusion is ideal (0 ohm/sq): one diffusion stripe is one node, so fingers
that share a stripe share that node. The port nets' diffusion is routing
whichever channels are selected; only a selected device's resistor joins the
two sides of a gate, so every other channel stays open.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from ._time_budget import checked
from .extract_cut_resistance import cut_resistance_resolver
from .extract_declared_port_geometry import _port_patches, declared_electrodes
from .extract_graph_mesh import PieceIndex
from .extract_graph_mos import MOS_SD_ROLES, mos_sd_layers
from .extract_graph_ports import _graph_landings_and_ports
from .extract_on_resistance_devices import (
    Channel,
    Refusal,
    StripeKey,
    conducting_channels,
    contact_overrides,
    port_net,
    select_channels,
)
from .extract_resistance_graph import (
    LandingInput,
    PortInput,
    ResistanceGraph,
    RoleInput,
    build_resistance_graph,
)
from .extract_sub_metals import conductor_key, sub_metal_landings

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, LayerRC, ParasiticsDeck
    from .extract_declared_ports import ResistancePort
    from .extract_graph_mos import GraphRole
    from .extract_on_resistance import OnResistanceRequest
    from .extract_sub_metals import SubMetalLanding


class CutType(NamedTuple):
    name: str
    ohm_per_cut: float
    source: str  # "deck" | "caller"


@dataclass
class OnResistanceNetwork:
    """The solvable network. Graph role names are ``p<side>/<role>``."""

    graph: ResistanceGraph
    channels: list[Channel]
    class_roles: dict[str, str]
    source: str
    sink: str
    cut_types: dict[tuple[str, str], CutType]
    sheet_ohm_sq: dict[str, float]
    ports: list[dict[str, Any]]
    open_channels: dict[str, int]
    diagnostics: list[dict[str, Any]]


def base_role(name: str) -> str:
    """The conductor role of a ``p<side>/<role>`` graph role name."""
    return name.partition("/")[2]


def _touches(polygon: kdb.Polygon, boxes: list[kdb.Box], index: PieceIndex) -> int:
    """How many of ``boxes`` (indexed by ``index``) overlap or touch ``polygon``.
    A box may have no area: a cut flush with an outline is a line on it."""
    near = set(index.touching(polygon.bbox()))
    return sum(polygon.touches(boxes[i]) for i in near)


def _net_diffusion(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: ExtractionDeck,
    parasitics_deck: ParasiticsDeck,
    cut_regions: Sequence[kdb.Region],
    selected: dict[str, kdb.Region],
    contact: dict[str, float],
) -> tuple[dict[str, kdb.Region], dict[str, int]]:
    """The net's source/drain diffusion by role: the ``selected`` stripes and
    every other region two or more contacts reach, which can carry current
    whatever its channels do. A region with one contact is a dead end. Also
    counts, by role, the regions left out for want of a contact resistance."""
    import klayout.db as kdb

    sd = mos_sd_layers(l2n, deck.mos_flavours)
    extended = {layer.diffusion: layer.bridge for layer in sd.asymmetric.values()}
    every: dict[str, kdb.Region] = {}
    for index, role in sd.direct.items():
        region = l2n.polygons_of_net(net, index)
        if index in extended:  # a drain extension is not ideal diffusion
            region -= l2n.polygons_of_net(net, extended[index])
        every[role] = every.get(role, kdb.Region()) + region
    cuts = [
        polygon.bbox()
        for region in cut_regions
        for polygon in checked(region.merged().each())
    ]
    reach = PieceIndex(cuts)
    resolve = cut_resistance_resolver(None, parasitics_deck)
    diffusion = {role: region.dup() for role, region in selected.items()}
    omitted: dict[str, int] = {}
    for role, region in sorted(every.items()):
        priced = role in contact or resolve(role, "metal0") is not None
        passive = region.merged().not_interacting(selected.get(role, kdb.Region()))
        for polygon in checked(passive.each()):
            if _touches(polygon, cuts, reach) < 2:
                continue
            if priced:
                diffusion.setdefault(role, kdb.Region()).insert(polygon)
            else:
                omitted[role] = omitted.get(role, 0) + 1
    return diffusion, omitted


def _omitted_diffusion(net: str, omitted: dict[str, int]) -> list[dict[str, Any]]:
    """A diagnostic per role of passive diffusion that had to be left out."""
    return [
        {
            "code": "passive_diffusion_omitted",
            "message": f"{count} {role} region(s) of net {net!r} join contacts "
            "that have no resistance (neither the deck nor a selected class of "
            "that polarity gives one); that path is left out, so the value may "
            "read high",
            "detail": {"net": net, "role": role, "count": count},
        }
        for role, count in omitted.items()
    ]


def routing_layers(
    deck: ExtractionDeck, rc: ParasiticsDeck
) -> list[tuple[str, str, LayerRC | None]]:
    """Public role, extracted layer key and sheet model for each routing layer."""
    conductors: list[tuple[str, str, LayerRC | None]] = [("poly", "poly", rc.poly)]
    sub_metals = iter(rc.sub_metals)
    conductors += [
        (level.name, conductor_key(level), next(sub_metals, None))
        for level in deck.sub_metals
    ]
    metals = iter(rc.metals)
    conductors += [
        (f"metal{i}", f"metal{i}", next(metals, None)) for i in range(len(deck.metals))
    ]
    return conductors


def _net_roles(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    conductors: Sequence[tuple[str, str, LayerRC | None]],
    layers: dict[str, int],
    diffusion: dict[str, kdb.Region],
) -> list[GraphRole]:
    """Ideal diffusion and routing, including continuous poly over gates."""
    roles: list[GraphRole] = [
        (role, 0.0, region.merged(), None) for role, region in diffusion.items()
    ]
    for role, layer, rc in conductors:
        if layer not in layers:
            continue
        region = l2n.polygons_of_net(net, layers[layer])
        if not region.is_empty():
            sheet = None if rc is None else rc.sheet_res_ohm_sq
            roles.append((role, sheet, region.merged(), None))
    return roles


def _cut_layers(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: ExtractionDeck,
    layers: dict[str, int],
) -> tuple[kdb.Region, list[kdb.Region], list[SubMetalLanding]]:
    """The physical cuts used to find passive diffusion and to stamp the mesh."""
    import klayout.db as kdb

    def shapes(name: str) -> kdb.Region:
        if name not in layers:
            return kdb.Region()
        return l2n.polygons_of_net(net, layers[name])

    return (
        shapes("contact"),
        [shapes(f"via{i}") for i in range(len(deck.vias))],
        sub_metal_landings(l2n, net, deck, layers),
    )


def _net_landings(
    roles: list[GraphRole],
    contacts: kdb.Region,
    vias: list[kdb.Region],
    sub_cuts: Sequence[SubMetalLanding],
    parasitics_deck: ParasiticsDeck,
    contact: dict[str, float],
    dbu: float,
) -> list[LandingInput]:
    """Every cut that joins two of the modelled roles, with its resistance."""
    base = cut_resistance_resolver(None, parasitics_deck)

    def resolve(lower: str, upper: str) -> float | None:
        if lower in MOS_SD_ROLES and lower in contact:
            return contact[lower]
        return base(lower, upper)

    joins = _graph_landings_and_ports(roles, contacts, vias, dbu, resolve, sub_cuts)
    for landing in joins.landings:
        if landing.r_cut_ohm is None and landing.lower_role in MOS_SD_ROLES:
            raise Refusal(
                "contact_resistance_unknown",
                f"the deck has no resistance for {landing.lower_role} contacts; "
                "give contact_ohm on --on-resistance-channel (0 declares them "
                "ideal)",
                {"role": landing.lower_role},
            )
    return joins.landings


def _port_input(
    roles: list[GraphRole], port: ResistancePort, cell_box: kdb.Box, dbu: float
) -> tuple[PortInput, dict[str, Any]]:
    """The declared port on its net's metal, refused unless it reaches exactly
    one conductor polygon: tying two would add a short the layout lacks."""
    import klayout.db as kdb

    assert port.layer is not None  # terminal selections are refused earlier
    regions = {role: region for role, _rs, region, _drawn in roles}
    attached, _electrodes, declared, missed = declared_electrodes(
        regions, [port], cell_box, dbu
    )
    detail = {"port": port.name, "net": port.net, "role": port.layer}
    if not attached:
        raise Refusal("unattached_port", missed[0].message, detail)
    reached = sum(
        bool(_port_patches(port, kdb.Region(polygon), cell_box, dbu)[0])
        for polygon in checked(regions[port.layer].each())
    )
    if reached != 1:
        raise Refusal(
            "ambiguous_port",
            f"port {port.name!r} reaches {reached} separate {port.layer!r} "
            "conductors; narrow it to one",
            {**detail, "conductors": reached},
        )
    return attached[0], declared[0]


def _cell_box(
    l2n: kdb.LayoutToNetlist,
    conductors: Sequence[tuple[str, str, LayerRC | None]],
    layers: dict,
) -> kdb.Box:
    """The bounding box of the priced drawn metal, which edge ports refer to."""
    import klayout.db as kdb

    box = kdb.Box()
    for role, layer, rc in conductors:
        if role != "poly" and rc is not None and layer in layers:
            box += l2n.layer_by_index(layers[layer]).bbox()
    return box


def _cut_types(
    parasitics_deck: ParasiticsDeck,
    landings: Sequence[LandingInput],
    contact: dict[str, float],
) -> dict[tuple[str, str], CutType]:
    names = {
        (f"metal{c.lower_metal_index}", f"metal{c.lower_metal_index + 1}"): c.name
        for c in parasitics_deck.cuts
    }
    if parasitics_deck.poly_contact is not None:
        names["poly", "metal0"] = parasitics_deck.poly_contact.name
    for role, cut in parasitics_deck.diffusion_contacts:
        names[role, "metal0"] = cut.name
    types = {}
    for landing in landings:
        lower, upper = base_role(landing.lower_role), base_role(landing.upper_role)
        if landing.r_cut_ohm is None:
            continue  # the graph reports via_resistance_unknown
        types[lower, upper] = CutType(
            names.get((lower, upper), f"{lower}-{upper}"),
            landing.r_cut_ohm,
            "caller" if lower in contact else "deck",
        )
    return types


def _graph_diagnostics(
    graph: ResistanceGraph, ports: Sequence[ResistancePort]
) -> list[dict[str, Any]]:
    """The graph's diagnostics with its per-net role names spelled plainly."""
    out = []
    for diagnostic in graph.diagnostics:
        detail = dict(diagnostic.detail)
        message = diagnostic.message
        for side, port in enumerate(ports):
            prefix = f"p{side}/"
            message = message.replace(f"'{prefix}", "'")
            for key, value in list(detail.items()):
                if isinstance(value, str) and value.startswith(prefix):
                    detail[key] = value[len(prefix) :]
                    detail["net"] = port.net
        out.append({"code": diagnostic.code, "message": message, "detail": detail})
    return out


def _channel_nodes(
    graph: ResistanceGraph,
    channels: Sequence[Channel],
    stripes: dict[StripeKey, kdb.Polygon],
) -> list[Channel]:
    """``channels`` with the graph node of each diffusion stripe they join.
    Every mesh piece of an ideal stripe is the same node, so any one serves."""
    import klayout.db as kdb

    pieces: dict[str, list[tuple[kdb.Box, str]]] = {}
    for node in graph.nodes:
        if node.role and node.bbox and base_role(node.role) in MOS_SD_ROLES:
            pieces.setdefault(node.role, []).append((kdb.Box(*node.bbox), node.id))
    index = {role: PieceIndex([box for box, _ in p]) for role, p in pieces.items()}
    node_of: dict[StripeKey, str] = {}
    for key, polygon in checked(stripes.items()):
        role = f"p{key[0]}/{key[1]}"
        stripe = kdb.Region(polygon)
        near = sorted(index[role].touching(polygon.bbox()))
        node_of[key] = next(
            pieces[role][i][1]
            for i in near
            if not (kdb.Region(pieces[role][i][0]) & stripe).is_empty()
        )
    return [
        channel._replace(nodes=(node_of[channel.ends[0]], node_of[channel.ends[1]]))
        for channel in channels
    ]


def _uncontacted(
    stripes: dict[StripeKey, kdb.Polygon], landings: Sequence[LandingInput]
) -> list[dict[str, Any]]:
    """A diagnostic for selected diffusion no contact reaches: those channel
    ends are open."""
    boxes: list[list[kdb.Box]] = [[], []]
    for landing in landings:
        if base_role(landing.lower_role) in MOS_SD_ROLES:
            boxes[int(landing.lower_role[1])].append(landing.box)
    indexes = [PieceIndex(side) for side in boxes]
    count = sum(
        not _touches(polygon, boxes[key[0]], indexes[key[0]])
        for key, polygon in checked(stripes.items())
    )
    if not count:
        return []
    message = (
        f"{count} source/drain diffusion region(s) have no contact to the "
        "routing; their channel ends are open"
    )
    return [
        {
            "code": "uncontacted_diffusion",
            "message": message,
            "detail": {"count": count},
        }
    ]


def build_network(
    request: OnResistanceRequest,
    circuit: kdb.Circuit,
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    conductors: Sequence[tuple[str, str, LayerRC | None]],
    dbu: float,
) -> OnResistanceNetwork:
    """The network of ``request``, or :class:`Refusal`."""
    parasitics_deck = request.deck
    layers = {name: l2n.layer_index(name) for name in l2n.layer_names()}
    nets = [port_net(circuit, port) for port in request.ports]
    models = {model.device_class: model for model in request.channels}
    selected, open_channels, class_roles = select_channels(
        l2n, deck, circuit, models, nets
    )
    contact = contact_overrides(models, class_roles)
    channels, stripes = conducting_channels(l2n, deck, selected)

    import klayout.db as kdb

    cell_box = _cell_box(l2n, conductors, layers)
    role_inputs: list[RoleInput] = []
    landings: list[LandingInput] = []
    port_inputs: list[PortInput] = []
    declared: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    for side, (net, port) in enumerate(zip(nets, request.ports, strict=True)):
        chosen: dict[str, kdb.Region] = {}
        for key, polygon in stripes.items():
            if key[0] == side:
                chosen.setdefault(key[1], kdb.Region()).insert(polygon)
        contacts, vias, sub_cuts = _cut_layers(l2n, net, deck, layers)
        sd_cuts = [contacts, *(c.region for c in sub_cuts if c.joins == "diffusion")]
        diffusion, unpriced = _net_diffusion(
            l2n, net, deck, parasitics_deck, sd_cuts, chosen, contact
        )
        omitted += _omitted_diffusion(port.net, unpriced)
        roles = _net_roles(l2n, net, conductors, layers, diffusion)
        side_landings = _net_landings(
            roles, contacts, vias, sub_cuts, parasitics_deck, contact, dbu
        )
        port_input, entry = _port_input(roles, port, cell_box, dbu)
        prefix = f"p{side}/"
        role_inputs += [
            RoleInput(prefix + name, sheet, tuple(region.each()))
            for name, sheet, region, _drawn in roles
        ]
        landings += [
            LandingInput(
                prefix + lnd.lower_role,
                prefix + lnd.upper_role,
                lnd.box,
                lnd.cut_area_um2,
                lnd.r_cut_ohm,
            )
            for lnd in side_landings
        ]
        patches = tuple((prefix + role, box) for role, box in port_input.patches)
        port_inputs.append(PortInput(port.name, patches, equipotential=True))
        declared.append({**entry, "net": port.net})

    graph = build_resistance_graph(
        role_inputs,
        port_inputs,
        landings,
        dbu,
        max_cells=request.max_nodes,
        max_nodes=request.max_nodes,
        max_edges=4 * request.max_nodes,
        max_terminals=2,
    )
    diagnostics = _graph_diagnostics(graph, request.ports) + omitted
    if graph.status != "ok":
        refusal = Refusal("unsupported_geometry", "the network cannot be built")
        refusal.diagnostics = diagnostics
        raise refusal
    edges = len(graph.edges) + len(channels)
    if edges > 4 * request.max_nodes:
        raise Refusal(
            "graph_too_large",
            f"{edges} edges exceed the {4 * request.max_nodes} cap",
            {"edges": edges, "max_edges": 4 * request.max_nodes},
        )
    terminals = dict(graph.terminals)
    sheet = {
        base_role(role.name): role.sheet_res_ohm
        for role in role_inputs
        if role.sheet_res_ohm is not None
    }
    return OnResistanceNetwork(
        graph,
        _channel_nodes(graph, channels, stripes),
        class_roles,
        terminals[request.ports[0].name],
        terminals[request.ports[1].name],
        _cut_types(parasitics_deck, landings, contact),
        sheet,
        declared,
        open_channels,
        diagnostics + _uncontacted(stripes, landings),
    )
