"""Extracted MOS geometry for device contacts in the resistance graph."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, NamedTuple

from .pdk_models import MOS_FLAVOUR_PROPERTY

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    import klayout.db as kdb

    from .decks import MOSFlavour
    from .extract_resistance_graph import PortInput

    GraphRole = tuple[str, float | None, kdb.Region, kdb.Region | None]

MOS_SD_ROLES = ("nfet_sd", "pfet_sd")


class AsymmetricTerminal(NamedTuple):
    role: str
    diffusion: int
    bridge: int | None = None


class MosLayers(NamedTuple):
    direct: dict[int, str]
    asymmetric: dict[tuple[str, str], AsymmetricTerminal]


def mos_sd_layers(
    l2n: kdb.LayoutToNetlist, flavours: Iterable[MOSFlavour]
) -> MosLayers:
    """Index ordinary diffusion layers and each asymmetric flavour's oriented S/D."""
    names = set(l2n.layer_names())
    direct = {
        l2n.layer_index(name): role
        for name in names
        for role in MOS_SD_ROLES
        if name == role or name.startswith(role + "_")
    }
    asymmetric = {}
    for flavour in flavours:
        if flavour.drain_marker is None:
            continue
        tag = flavour.flavour
        role = "pfet_sd" if flavour.pfet_only else "nfet_sd"
        source, drain = f"mos_source_{tag}", f"mos_drain_{tag}"
        if source in names:
            asymmetric[tag, "S"] = AsymmetricTerminal(role, l2n.layer_index(source))
        if drain in names:
            bridge = f"mos_drain_bridge_{tag}"
            bridge_index = l2n.layer_index(bridge) if bridge in names else None
            asymmetric[tag, "D"] = AsymmetricTerminal(
                role, l2n.layer_index(drain), bridge_index
            )
    return MosLayers(direct, asymmetric)


class MosContacts(NamedTuple):
    """Contacted diffusion, device-face edges and their graph patches."""

    role: str
    diffusion: kdb.Region
    faces: kdb.Edges
    cut_patches: tuple[tuple[str, kdb.Box], ...] = ()


def _asymmetric_contacts(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layer: AsymmetricTerminal,
    gates: list[kdb.Region],
    contacts: kdb.Region,
) -> Iterator[MosContacts]:
    """Follow each drain marker from the gate-facing COMP to its contacted stripes."""
    active = l2n.polygons_of_net(net, layer.diffusion).merged()
    contacted = active.overlapping(contacts)
    if layer.bridge is None:
        for gate in gates:
            direct = contacted.interacting(gate)
            yield MosContacts(layer.role, direct, direct.edges() & gate.edges())
        return
    bridges = l2n.polygons_of_net(net, layer.bridge).merged()
    for gate in gates:
        faces = active.interacting(gate)
        markers = bridges.overlapping(faces)
        stripes = contacted.overlapping(markers)
        if not stripes.is_empty():
            # Attach this drain to the lower ends of its physical cuts, including
            # a stripe shared with another finger. Each cut retains its resistor.
            patches = tuple(
                (layer.role, cut.bbox()) for cut in contacts.overlapping(stripes).each()
            )
            contacted_faces = faces.overlapping(markers.overlapping(stripes))
            edges = contacted_faces.edges() & gate.edges()
            yield MosContacts(layer.role, stripes, edges, patches)


def _mos_contacts(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers,
    contacts: kdb.Region,
) -> Iterator[MosContacts]:
    import klayout.db as kdb

    gates: dict[AsymmetricTerminal, list[kdb.Region]] = defaultdict(list)
    for terminal in net.each_terminal():
        name = terminal.terminal_def().name
        device = terminal.device()
        if name not in ("S", "D") or not isinstance(
            device.device_class(), kdb.DeviceClassMOS3Transistor
        ):
            continue
        gate = sum(
            l2n.shapes_of_terminal(device.terminal_ref("G")).values(), kdb.Region()
        )
        layer = layers.asymmetric.get((device.property(MOS_FLAVOUR_PROPERTY), name))
        if layer is not None:
            # orient_asymmetric_mos may swap S and D. Their original terminal
            # shapes can then be empty on the corrected net; G stays in place.
            gates[layer].append(gate)
        else:
            for index, region in l2n.shapes_of_terminal(terminal).items():
                if index in layers.direct:
                    contacted = region.merged().overlapping(contacts)
                    # A shared diffusion includes the neighbour's faces. Only
                    # the boundary along this device's gate belongs to its port.
                    edges = contacted.edges() & gate.edges()
                    yield MosContacts(layers.direct[index], contacted, edges)
    for layer, layer_gates in gates.items():
        yield from _asymmetric_contacts(l2n, net, layer, layer_gates, contacts)


def mos_graph_inputs(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers | None,
    contacts: kdb.Region | None,
    dbu: float,
) -> tuple[list[GraphRole], list[PortInput]]:
    """Build zero-sheet diffusion roles and ports at their extracted device faces."""
    import klayout.db as kdb

    if layers is None or contacts is None or contacts.is_empty():
        return [], []
    diffusion = {role: kdb.Region() for role in MOS_SD_ROLES}
    ports = []
    for group in _mos_contacts(l2n, net, layers, contacts.merged()):
        diffusion[group.role].insert(group.diffusion)
        port = device_face_port(group.role, group.faces, dbu, group.cut_patches)
        if port is not None:
            ports.append(port)
    roles: list[GraphRole] = [
        (role, 0.0, region.merged(), None)
        for role, region in diffusion.items()
        if not region.is_empty()
    ]
    return roles, ports


def device_face_port(
    role: str,
    faces: kdb.Edges,
    dbu: float,
    cut_patches: tuple[tuple[str, kdb.Box], ...] = (),
) -> PortInput | None:
    """Attach every face of one terminal, using a stable face for its public name."""
    from .extract_resistance_graph import PortInput

    boxes = sorted(edge_boxes(faces), key=lambda b: (b.bottom, b.left, b.top, b.right))
    if not boxes:
        return None
    patches = cut_patches or tuple((role, box) for box in boxes)
    return PortInput(graph_port_name("device", boxes[0], dbu), patches)


def edge_boxes(edges: kdb.Edges) -> Iterator[kdb.Box]:
    """Graph patches for Manhattan edge runs."""
    for edge in edges.merged().each():
        if edge.p1.x == edge.p2.x or edge.p1.y == edge.p2.y:
            yield edge.bbox()


def graph_port_name(kind: str, box: kdb.Box, dbu: float) -> str:
    return f"{kind}@{box.center().x * dbu:.4f},{box.center().y * dbu:.4f}"
