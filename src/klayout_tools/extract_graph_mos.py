"""Extracted MOS geometry for device contacts in the resistance graph."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, NamedTuple

from .pdk_models import MOS_FLAVOUR_PROPERTY

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

    import klayout.db as kdb

    from .decks import MOSFlavour
    from .extract_resistance_graph import PortInput

    GraphRole = tuple[str, float | None, kdb.Region, kdb.Region | None]
    DevicePort = tuple[PortInput, kdb.NetTerminalRef | None]
    GateShape = tuple[kdb.NetTerminalRef, kdb.Region]

MOS_SD_ROLES = ("nfet_sd", "pfet_sd")


class AsymmetricLayers(NamedTuple):
    role: str
    diffusion: int
    bridge: int


class MosLayers(NamedTuple):
    direct: dict[int, str]
    asymmetric: dict[str, AsymmetricLayers]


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
        diffusion, bridge = f"{role}_{tag}", f"mos_drain_bridge_{tag}"
        if diffusion in names and bridge in names:
            asymmetric[tag] = AsymmetricLayers(
                role, l2n.layer_index(diffusion), l2n.layer_index(bridge)
            )
    return MosLayers(direct, asymmetric)


class MosContacts(NamedTuple):
    """Contacted diffusion, device-face edges and their graph patches."""

    terminal: kdb.NetTerminalRef
    role: str
    diffusion: kdb.Region
    faces: kdb.Edges
    cut_patches: tuple[tuple[str, kdb.Box], ...] = ()


def _asymmetric_contacts(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layer: AsymmetricLayers,
    gates: list[GateShape],
    contacts: kdb.Region,
) -> Iterator[MosContacts]:
    """Follow each drain marker from the gate-facing COMP to its contacted stripes."""
    # MOS4 can copy its closed junction-measurement polygon onto tS/tD.
    # Split the physical diffusion by the marker as the extractor does.
    active = l2n.polygons_of_net(net, layer.diffusion).merged()
    bridges = l2n.polygons_of_net(net, layer.bridge).merged()
    sources = (active - bridges).overlapping(contacts)
    drains = active & bridges
    contacted = drains.overlapping(contacts)
    contacted_bridges = bridges.overlapping(contacted)
    for terminal, gate in gates:
        if terminal.terminal_def().name == "S":
            direct = sources.interacting(gate)
            yield MosContacts(
                terminal, layer.role, direct, direct.edges() & gate.edges()
            )
            continue
        faces = drains.interacting(gate)
        markers = contacted_bridges.overlapping(faces)
        if not markers.is_empty():
            stripes = contacted.overlapping(markers)
            # Attach this drain to the lower ends of its physical cuts, including
            # a stripe shared with another finger. Each cut retains its resistor.
            patches = tuple(
                (layer.role, cut.bbox()) for cut in contacts.overlapping(stripes).each()
            )
            edges = faces.overlapping(markers).edges() & gate.edges()
            yield MosContacts(terminal, layer.role, stripes, edges, patches)


def _mos_contacts(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers,
    contacts: kdb.Region,
) -> Iterator[MosContacts]:
    import klayout.db as kdb

    gates: dict[AsymmetricLayers, list[GateShape]] = defaultdict(list)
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
        layer = layers.asymmetric.get(device.property(MOS_FLAVOUR_PROPERTY))
        if layer is not None:
            # orient_asymmetric_mos may swap S and D. Their original terminal
            # shapes can then be empty on the corrected net; G stays in place.
            gates[layer].append((terminal, gate))
        else:
            for index, region in l2n.shapes_of_terminal(terminal).items():
                if index in layers.direct:
                    contacted = region.merged().overlapping(contacts)
                    # A shared diffusion includes the neighbour's faces. Only
                    # the boundary along this device's gate belongs to its port.
                    edges = contacted.edges() & gate.edges()
                    yield MosContacts(terminal, layers.direct[index], contacted, edges)
    for layer, layer_gates in gates.items():
        yield from _asymmetric_contacts(l2n, net, layer, layer_gates, contacts)


def mos_graph_inputs(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers | None,
    contacts: kdb.Region | None,
    dbu: float,
) -> tuple[list[GraphRole], list[DevicePort]]:
    """Build zero-sheet diffusion roles and ports at their extracted device faces."""
    import klayout.db as kdb

    if layers is None or contacts is None or contacts.is_empty():
        return [], []
    diffusion = {role: kdb.Region() for role in MOS_SD_ROLES}
    ports: list[DevicePort] = []
    for group in _mos_contacts(l2n, net, layers, contacts.merged()):
        diffusion[group.role].insert(group.diffusion)
        port = device_face_port(group.role, group.faces, dbu, group.cut_patches)
        if port is not None:
            ports.append((port, group.terminal))
    roles: list[GraphRole] = [
        (role, 0.0, region.merged(), None)
        for role, region in diffusion.items()
        if not region.is_empty()
    ]
    return roles, ports


def mos_contact_owners(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, cuts: kdb.Region, dbu: float
) -> list[tuple[int, int, str]]:
    """Owners of one-sided metal0 contacts over physical MOS diffusion."""
    import klayout.db as kdb

    owners = []
    for ref in net.each_terminal():
        if ref.terminal_def().name not in ("S", "D") or not isinstance(
            ref.device().device_class(), kdb.DeviceClassMOS3Transistor
        ):
            continue
        for index, shape in l2n.shapes_of_terminal(ref).items():
            if l2n.layer_name(index).startswith(MOS_SD_ROLES):
                for cut in cuts.overlapping(shape).each():
                    name = graph_port_name("via", cut.bbox(), dbu)
                    owners.append((ref.device().id(), ref.terminal_id(), name))
    return owners


def shared_net_gates(l2n: kdb.LayoutToNetlist, net: kdb.Net) -> list[GateShape]:
    """Physical gate shapes and their extracted card terminals."""
    import klayout.db as kdb

    gates = [
        ref
        for ref in net.each_terminal()
        if ref.terminal_def().name == "G"
        and isinstance(ref.device().device_class(), kdb.DeviceClassMOS3Transistor)
    ]
    return [
        (ref, sum(l2n.shapes_of_terminal(ref).values(), kdb.Region())) for ref in gates
    ]


def gate_face_ports(
    cuts: kdb.Edges,
    gates: Iterable[tuple[kdb.NetTerminalRef | None, kdb.Region]],
    dbu: float,
) -> tuple[list[DevicePort], kdb.Edges]:
    """Group poly cuts by gate, retaining every owner of a shared face."""
    ports: list[DevicePort] = []
    remaining = cuts
    grouped: list[tuple[kdb.Edges, PortInput]] = []
    for ref, gate in gates:
        all_faces = cuts & gate.edges()
        faces = remaining & all_faces
        if faces.length() < all_faces.length():
            # A previously grouped face also belongs to this gate. Record
            # both owners on the same port so emission refuses the match.
            for previous, previous_port in grouped:
                if not (all_faces & previous).is_empty():
                    ports.append((previous_port, ref))
        port = device_face_port("poly", faces, dbu)
        if port is not None:
            ports.append((port, ref))
            grouped.append((faces, port))
            remaining = remaining - faces
    return ports, remaining


def device_ports_for_role(
    role: str,
    region: kdb.Region,
    drawn: kdb.Region | None,
    gates: Sequence[tuple[kdb.NetTerminalRef | None, kdb.Region]],
    dbu: float,
) -> Iterator[DevicePort]:
    """Attach the poly faces of each shared-net gate to its ideal terminal.

    Other device-body cuts retain one terminal per edge run. Only cuts
    strictly inside the drawn conductor can be a device interface.
    """
    from .extract_resistance_graph import PortInput

    if drawn is None or drawn.is_empty():
        return
    cuts = region.merged().edges().inside_part(drawn)
    if role == "poly" and len(gates) == 1:
        # Preserve the reported faces of a lone gate, including their owner.
        ref, gate = gates[0]
        faces = cuts & gate.edges()
        for box in edge_boxes(faces):
            yield PortInput(graph_port_name("device", box, dbu), ((role, box),)), ref
        cuts = cuts - faces
    elif role == "poly":
        gate_ports, cuts = gate_face_ports(cuts, gates, dbu)
        yield from gate_ports
    for box in edge_boxes(cuts):
        yield PortInput(graph_port_name("device", box, dbu), ((role, box),)), None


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
