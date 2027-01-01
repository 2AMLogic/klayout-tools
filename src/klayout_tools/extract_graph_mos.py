"""Extracted MOS geometry for device contacts in the resistance graph, and
the ports at which a MiM capacitor plate meets a modelled conductor."""

from __future__ import annotations

from collections import defaultdict
from functools import cache
from typing import TYPE_CHECKING, NamedTuple

from ._time_budget import checked
from .pdk_models import MOS_FLAVOUR_PROPERTY

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck, MOSFlavour, ParasiticsDeck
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
    for terminal, gate in checked(gates):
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
    for terminal in checked(net.each_terminal()):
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


def contacted_mos_diffusion(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers,
    cuts: kdb.Region,
) -> dict[str, kdb.Region]:
    """The asymmetric devices' diffusion ``cuts`` land on, by role, resolved as
    the graph does it (an LDMOS drain's stripes; others are terminal shapes)."""
    import klayout.db as kdb

    regions: dict[str, kdb.Region] = defaultdict(kdb.Region)
    for group in _mos_contacts(l2n, net, layers._replace(direct={}), cuts.merged()):
        regions[group.role].insert(group.diffusion)
    return dict(regions)


def mos_graph_inputs(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    layers: MosLayers | None,
    contacts: kdb.Region | None,
    dbu: float,
    *,
    select: Callable[[kdb.NetTerminalRef], bool] | None = None,
) -> tuple[list[GraphRole], list[DevicePort]]:
    """Build zero-sheet diffusion roles and ports at their extracted device faces.

    ``select`` keeps only the terminals it accepts: a declared port tying
    a few of the net's device terminals gets their diffusion, and no other
    terminal's (issue #10676)."""
    import klayout.db as kdb

    if layers is None or contacts is None or contacts.is_empty():
        return [], []
    diffusion = {role: kdb.Region() for role in MOS_SD_ROLES}
    ports: list[DevicePort] = []
    for group in _mos_contacts(l2n, net, layers, contacts.merged()):
        if select is not None and not select(group.terminal):
            continue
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


def _diffusion_role(layer: str, flavour: str | None) -> str:
    """Fold only this device's flavour suffix into the physical S/D role (#5311).
    Keep other polarities and auxiliary layers such as recognition SD apart."""
    role = layer.removesuffix(f"_{flavour}") if flavour else layer
    return role if role in MOS_SD_ROLES else layer


def _same_diffusion(
    a: Sequence[tuple[str, kdb.Region]], b: Sequence[tuple[str, kdb.Region]]
) -> bool:
    """Whether two terminals were extracted with the same diffusion polygons."""
    return len(a) == len(b) and all(
        layer == other_layer and (region ^ other).is_empty()
        for (layer, region), (other_layer, other) in zip(a, b, strict=True)
    )


def mos_contact_owners(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, cuts: kdb.Region, dbu: float
) -> list[tuple[int, int, str]]:
    """Owners of one-sided metal0 contacts over physical MOS diffusion.

    The diffusion between two abutting fingers is a terminal of both cards,
    and the extractor gives both the same polygon. A contact whose claimants
    all have the same diffusion is theirs together, a
    :class:`~klayout_tools.extract_network_mapping.SharedPortOwner` claim
    each (issue #12535). A contact claimed through different polygons, such
    as one bridging two active islands, keeps plain claims and stays
    contested."""
    import klayout.db as kdb

    from .extract_network_mapping import SharedPortOwner

    claims: list[tuple[tuple[int, int], str]] = []
    diffusion: dict[tuple[int, int], list[tuple[str, kdb.Region]]] = defaultdict(list)
    claimants: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for ref in checked(net.each_terminal()):
        if ref.terminal_def().name not in ("S", "D") or not isinstance(
            ref.device().device_class(), kdb.DeviceClassMOS3Transistor
        ):
            continue
        card = (ref.device().id(), ref.terminal_id())
        flavour = ref.device().property(MOS_FLAVOUR_PROPERTY)
        for index, shape in sorted(l2n.shapes_of_terminal(ref).items()):
            role = _diffusion_role(l2n.layer_name(index), flavour)
            if role.startswith(MOS_SD_ROLES):
                diffusion[card].append((role, shape.merged()))
                for cut in cuts.overlapping(shape).each():
                    name = graph_port_name("via", cut.bbox(), dbu)
                    claims.append((card, name))
                    claimants[name].append(card)

    @cache
    def same_region(a: tuple[int, int], b: tuple[int, int]) -> bool:
        # All contacts on this net can reuse the same polygon comparison.
        return _same_diffusion(diffusion[a], diffusion[b])

    shared = {
        name
        for name, (first, *others) in checked(claimants.items())
        if any(card != first for card in others)
        and all(same_region(first, card) for card in others)
    }
    return [
        SharedPortOwner(*card, name) if name in shared else (*card, name)
        for card, name in claims
    ]


class PlateConductor(NamedTuple):
    """A deck metal a capacitor plate can attach to: its graph role and the
    layer ``extract.py`` registered for it."""

    role: str
    layer: int


class Plate(NamedTuple):
    """A deck's MiM capacitor and the modelled conductors its bottom plate
    and its top-plate via can meet. ``None`` leaves that plate unattached."""

    name: str
    bottom: PlateConductor | None
    top_via: PlateConductor | None


def plate_attachments(
    l2n: kdb.LayoutToNetlist,
    extraction_deck: ExtractionDeck,
    deck: ParasiticsDeck,
) -> tuple[Plate, ...]:
    """Each deck capacitor's :class:`Plate` (issue #10577). A metal the
    parasitics deck has no sheet resistance for leaves its plate unattached."""
    deck_metals = extraction_deck.metals
    registered = l2n.layer_names()
    conductors = {
        level: PlateConductor(f"metal{level}", registered.index(f"metal{level}"))
        for level in range(min(len(deck_metals), len(deck.metals)))
        if deck.metals[level] is not None and f"metal{level}" in registered
    }

    def conductor(layer: tuple[int, int] | None) -> PlateConductor | None:
        return (
            conductors.get(deck_metals.index(layer)) if layer in deck_metals else None
        )

    return tuple(
        Plate(
            capacitor.name,
            conductor(capacitor.bottom_plate),
            conductor(capacitor.top_plate_via_metal),
        )
        for capacitor in extraction_deck.capacitors
    )


def _plate_patches(region: kdb.Region, metal: kdb.Region) -> tuple[kdb.Box, ...]:
    """``region``'s rectangles on the one connected piece of the net's
    ``metal`` it meets; none when it meets no piece or several."""
    from .extract_resistance_graph import DEFAULT_MAX_DECOMPOSITION_CELLS
    from .resistor_mesh import decompose_manhattan_polygon

    on_metal = (region & metal).merged()
    if on_metal.is_empty() or metal.merged().interacting(on_metal).count() != 1:
        return ()
    boxes: list[kdb.Box] = []
    for polygon in on_metal.each():
        cells, _reason = decompose_manhattan_polygon(
            polygon, DEFAULT_MAX_DECOMPOSITION_CELLS
        )
        if cells is None:
            return ()
        boxes.extend(box for _column, _row, box in cells)
    return tuple(
        sorted(boxes, key=lambda box: (box.bottom, box.left, box.top, box.right))
    )


def _plate_attachment(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    plate: Plate,
    index: int,
    shapes: kdb.Region,
) -> tuple[PlateConductor, kdb.Region] | None:
    """The modelled conductor one plate terminal's extracted ``shapes``
    meet, and the geometry that meets it."""
    layer = l2n.layer_name(index)
    if layer == f"{plate.name}_bottom":
        return None if plate.bottom is None else (plate.bottom, shapes)
    if layer != f"{plate.name}_top" or plate.top_via is None:
        return None
    # The top plate is no graph conductor: the vias on its own plate land
    # on the declared metal.
    island = l2n.polygons_of_net(net, index).merged().interacting(shapes)
    registered = l2n.layer_names()
    if f"{plate.name}_top_via" not in registered:
        return None
    vias = l2n.polygons_of_net(net, registered.index(f"{plate.name}_top_via"))
    return plate.top_via, vias.merged().interacting(island)


def capacitor_plate_ports(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, plates: Sequence[Plate], dbu: float
) -> tuple[list[DevicePort], int]:
    """Ports where a deck's MiM capacitor plates meet a modelled conductor,
    and how many plate terminals none of them identifies (issue #10577).

    A terminal's extracted shapes are its device's plate overlap. The bottom
    plate is the conductor itself, so it attaches over that overlap. An
    attachment that meets no single conductor piece, or that has no
    rectangle decomposition, gives the plate no port: emission then keeps
    the legacy star rather than match the terminal to a landing by distance.
    """
    import klayout.db as kdb

    from .extract_resistance_graph import PortInput

    declared = {plate.name: plate for plate in plates}
    ports: list[DevicePort] = []
    unattached = 0
    for ref in checked(net.each_terminal()):
        device_class = ref.device().device_class()
        plate = declared.get(device_class.name)
        if plate is None or not isinstance(device_class, kdb.DeviceClassCapacitor):
            continue
        patches: tuple[tuple[str, kdb.Box], ...] = ()
        for index, shapes in l2n.shapes_of_terminal(ref).items():
            attachment = _plate_attachment(l2n, net, plate, index, shapes)
            if attachment is not None:
                conductor, region = attachment
                patches = tuple(
                    (conductor.role, box)
                    for box in _plate_patches(
                        region, l2n.polygons_of_net(net, conductor.layer)
                    )
                )
        if patches:
            ports.append(
                (PortInput(graph_port_name("plate", patches[0][1], dbu), patches), ref)
            )
        else:
            unattached += 1
    return ports, unattached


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
        (ref, sum(l2n.shapes_of_terminal(ref).values(), kdb.Region()))
        for ref in checked(gates)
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
    for ref, gate in checked(gates):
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
