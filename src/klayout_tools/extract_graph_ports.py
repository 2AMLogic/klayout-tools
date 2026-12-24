"""Per-net adapter for the opt-in ``--resistance-graph`` report (issue #2982).

The graph attaches at contacts, vias, device-body cut edges and promoted pins.
The lumped star also uses the pin-label lookup to trace poly routes.
:class:`ResistanceGraphCollector` gathers per-net geometry for the graph,
which reports its terminal-pair matrix and scalar-selection provenance.
Over the terminal cap, a card terminal's one-sided contacts are counted --
and built -- once (``extract_graph_admission``, issue #10135).
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from .extract_cut_resistance import CutResistanceResolver, cut_resistance_resolver
from .extract_graph_admission import build_admitted_graph
from .extract_graph_mos import (
    MOS_SD_ROLES,
    capacitor_plate_ports,
    device_ports_for_role,
    graph_port_name,
    mos_contact_owners,
    mos_graph_inputs,
    mos_sd_layers,
    plate_attachments,
    shared_net_gates,
)
from .extract_network_mapping import (
    _grouped_terminal_mismatch,
    _pair_ownership_mismatch,
)
from .extract_network_mapping import (
    _with_selected_resistance as _with_selected_resistance,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .extract_graph_mos import DevicePort, GraphRole
    from .extract_network_mapping import PortOwner
    from .extract_pin_split import PinLabelScope
    from .extract_resistance_graph import LandingInput, PortInput, RoleInput


def _boundary_sides(box: kdb.Box, region: kdb.Region) -> list[kdb.Box]:
    """The sides of ``box`` (as zero-width boxes, longest first, ties
    left/right/bottom/top) that lie entirely on ``region``'s outline.

    A contact/via with such a side shared by all its roles attaches along it
    (Stage 3.D4's end-edge ports, issue #2982); one with none is attached by
    its full bounding box instead (issue #4061)."""
    import klayout.db as kdb

    outline = region.merged().edges()
    sides = [
        kdb.Box(box.left, box.bottom, box.left, box.top),
        kdb.Box(box.right, box.bottom, box.right, box.top),
        kdb.Box(box.left, box.bottom, box.right, box.bottom),
        kdb.Box(box.left, box.top, box.right, box.top),
    ]
    on_outline = [
        side
        for side in sides
        if (side.width() or side.height())
        and (kdb.Edges(kdb.Edge(side.p1, side.p2)) & outline).length()
        == max(side.width(), side.height())
    ]
    return sorted(on_outline, key=lambda side: -max(side.width(), side.height()))


class PinSite(NamedTuple):
    name: str
    role: str
    x: int
    y: int


def pin_label_layers(l2n: kdb.LayoutToNetlist) -> dict[int, str]:
    """Map registered label layer indices to their conductor roles."""
    return {
        l2n.layer_index(name): name.removesuffix("_label")
        for name in l2n.layer_names()
        if name.endswith("_label")
    }


def pin_label_sites(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    label_layers: Mapping[int, str],
    pin_names: set[str] | None,
) -> set[PinSite]:
    """Matching (``None``: all) labels on this net's own geometry, in dbu."""
    return {
        PinSite(text.string, role, text.x, text.y)
        for index, role in label_layers.items()
        for text in l2n.texts_of_net(net, index, False).each()
        if pin_names is None or text.string in pin_names
    }


def promoted_pin_site(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, label_layers: dict[int, str]
) -> PinSite | None:
    """Locate a uniquely labeled external terminal in integer dbu."""
    if (
        not net.cluster_id
        or net.pin_count() != 1
        or not net.terminal_count()
        or net.subcircuit_pin_count()
    ):
        return None
    name = next(net.each_pin()).pin().name()
    sites = pin_label_sites(l2n, net, label_layers, {name})
    return sites.pop() if len(sites) == 1 else None


def _pin_spans(region: kdb.Region, site: PinSite) -> tuple[kdb.Box, kdb.Box] | None:
    """Return the transverse and longitudinal spans through the pin anchor."""
    import klayout.db as kdb

    box = region.bbox()
    point = kdb.Point(site.x, site.y)
    probes = (
        kdb.Edge(box.left, site.y, box.right, site.y),
        kdb.Edge(site.x, box.bottom, site.x, box.top),
    )
    spans = []
    for probe in probes:
        touching = [
            e for e in (kdb.Edges(probe) & region).merged().each() if e.contains(point)
        ]
        if len(touching) != 1:
            return None
        spans.append(touching[0])
    across, along = sorted(spans, key=lambda edge: edge.length())
    return across.bbox(), along.bbox()


def _pin_contact(
    role: RoleInput, site: PinSite, across: kdb.Box, along: kdb.Box
) -> tuple[kdb.Box, RoleInput]:
    """Return the pin footprint and the mesh refinement for its conductor."""
    import klayout.db as kdb

    width = max(across.width(), across.height())
    if width == max(along.width(), along.height()):
        # A pad with equal spans has no preferred transverse direction.
        return kdb.Box(site.x - 1, site.y - 1, site.x + 1, site.y + 1), role
    horizontal = along.height() == 0
    # An interior edge alone adds a parallel path across the existing mesh
    # edge. A thin area contracts the pieces on the pin cross section.
    sleeve = across.enlarged(1, 0) if horizontal else across.enlarged(0, 1)
    # Resolve current spreading near either end before modelling the long
    # uniform run, with at most four extra mesh lines regardless of length.
    lo, hi = (along.left, along.right) if horizontal else (along.bottom, along.top)
    cuts = tuple(c for d in (width, 2 * width) for c in (lo + d, hi - d) if lo < c < hi)
    if horizontal:
        return sleeve, replace(role, extra_cut_x=role.extra_cut_x + cuts)
    return sleeve, replace(role, extra_cut_y=role.extra_cut_y + cuts)


def add_promoted_pin_port(
    ports: list[PortInput],
    roles: list[RoleInput],
    site: PinSite | None,
    dbu: float,
) -> None:
    """Attach the pin at its own conductor cross section."""
    import klayout.db as kdb

    from .extract_resistance_graph import PortInput

    if site is None:
        return
    for i, role in enumerate(roles):
        if role.name != site.role:
            continue
        region = kdb.Region(list(role.polygons))
        spans = _pin_spans(region, site)
        if spans is None:
            return
        footprint, refined_role = _pin_contact(role, site, *spans)
        contact = region & kdb.Region(footprint)
        if not contact.is_box():
            return
        label = f"pin:{site.name}@{site.x * dbu:.4f},{site.y * dbu:.4f}"
        ports.append(PortInput(label, ((role.name, contact.bbox()),)))
        roles[i] = refined_role
        return


def _graph_landings_and_ports(
    roles: list[GraphRole],
    contacts: kdb.Region | None,
    vias: list[kdb.Region],
    dbu: float,
    r_cut_for: CutResistanceResolver,
    terminals: dict[str, PortInput],
) -> tuple[list[LandingInput], list[PortInput], kdb.Region]:
    """The ``LandingInput`` / terminal ``PortInput`` lists for one net.

    A contact/via polygon whose two sides are both modelled roles becomes a
    landing; one with a single modelled side is where current leaves the
    modelled conductor (into a device diffusion, or a level the deck has no
    coefficient for), so it becomes a terminal on that side. Device-body cut
    edges (drawn-layer interfaces) are terminals too. Every ordering is by
    integer geometry, so repeated equivalent requests are byte-identical.
    ``r_cut_for`` resolves each landing's per-cut resistance from the deck
    (or a uniform override) by its ``(lower_role, upper_role)``; a cut with
    no side on the conductor outline (a landing in the interior of a strap)
    is attached by its whole bounding box."""
    import klayout.db as kdb

    from .extract_resistance_graph import LandingInput, PortInput

    region_of = {name: region for name, _rs, region, _drawn in roles}
    joins: list[tuple[kdb.Region, list[str], str]] = []
    if contacts is not None:
        joins.append((contacts, [*MOS_SD_ROLES, "diffusion", "poly"], "metal0"))
    joins.extend((via, [f"metal{i}"], f"metal{i + 1}") for i, via in enumerate(vias))

    landings: list[LandingInput] = []
    metal_only_contacts = kdb.Region()
    for cut_region, lower_names, upper_name in joins:
        for polygon in cut_region.merged().each():
            probe = kdb.Region(polygon)
            lower = next(
                (
                    n
                    for n in lower_names
                    if n in region_of and not (probe & region_of[n]).is_empty()
                ),
                None,
            )
            upper = (
                upper_name
                if upper_name in region_of
                and not (probe & region_of[upper_name]).is_empty()
                else None
            )
            box = polygon.bbox()
            attached = [r for r in (lower, upper) if r is not None]
            if not attached:
                continue
            sides = [_boundary_sides(box, region_of[r]) for r in attached]
            shared = [side for side in sides[0] if all(side in s for s in sides)]
            patch = shared[0] if shared else box
            if lower is not None and upper is not None:
                landings.append(
                    LandingInput(
                        lower,
                        upper,
                        patch,
                        max(polygon.area() * dbu * dbu, 1e-12),
                        r_cut_for(lower, upper),
                    )
                )
            else:
                port = PortInput(
                    graph_port_name("via", box, dbu), ((attached[0], patch),)
                )
                terminals.setdefault(port.name, port)
                if upper == "metal0" and lower is None:
                    metal_only_contacts.insert(polygon)
    landings.sort(
        key=lambda lnd: (
            lnd.lower_role,
            lnd.upper_role,
            lnd.box.bottom,
            lnd.box.left,
            lnd.box.top,
            lnd.box.right,
        )
    )
    return (
        landings,
        [terminals[name] for name in sorted(terminals)],
        metal_only_contacts,
    )


class ResistanceGraphCollector:
    """Per-net geometry kept for ``--resistance-graph`` (issue #2982). Every
    method is a no-op when ``enabled`` is false, so the caller stays
    branch-free and the default path does no graph work and adds no key."""

    def __init__(
        self,
        l2n: kdb.LayoutToNetlist,
        enabled: bool,
        r_cut_ohm: float | None = None,
        deck: ParasiticsDeck | None = None,
        *,
        extraction_deck: ExtractionDeck,
        caps: Mapping[str, int] | None = None,
        pin_labels: PinLabelScope | None = None,
    ) -> None:
        self._l2n = l2n
        self._pin_labels = pin_labels
        self._label_layers = pin_label_layers(l2n) if enabled else {}
        self._enabled = enabled
        self._r_cut_ohm = r_cut_ohm
        self._deck = deck
        # Index the source/drain layers once for all terminal footprint queries.
        self._sd_layers = (
            mos_sd_layers(l2n, extraction_deck.mos_flavours)
            if enabled and deck and deck.diffusion_contacts
            else None
        )
        self._plates = (
            plate_attachments(l2n, extraction_deck, deck) if deck and enabled else ()
        )
        self._caps = caps
        self._roles: dict[Any, list[GraphRole]] = {}
        self._landings: dict[Any, tuple[kdb.Region | None, list[kdb.Region]]] = {}

    def begin_net(
        self, net: Any, contacts: kdb.Region | None, vias: list[kdb.Region]
    ) -> None:
        if self._enabled:
            self._roles[net] = []
            self._landings[net] = (contacts, vias)

    def add_role(
        self,
        net: Any,
        name: str,
        sheet_res: float | None,
        region: kdb.Region,
        drawn: kdb.Region | None,
    ) -> None:
        if self._enabled:
            self._roles[net].append((name, sheet_res, region, drawn))

    def attach(self, entry: dict[str, Any], net: Any, dbu: float) -> None:
        """Add the additive ``resistance_graph`` key to a finished ground entry."""
        if self._enabled:
            contacts, vias = self._landings[net]
            mos_roles, mos_ports = mos_graph_inputs(
                self._l2n, net, self._sd_layers, contacts, dbu
            )
            plate_ports, unattached = capacitor_plate_ports(
                self._l2n, net, self._plates, dbu
            )
            external_pins = net.pin_count() + net.subcircuit_pin_count()
            build = partial(
                _resistance_graph_and_owners,
                mos_roles + self._roles[net],
                contacts,
                vias,
                dbu,
                entry["resistance_ohm"],
                self._r_cut_ohm,
                deck=self._deck,
                gates=shared_net_gates(self._l2n, net),
                mos_ports=[*mos_ports, *plate_ports],
                device_count=net.terminal_count(),
                external_pins=external_pins,
                contact_owners=partial(mos_contact_owners, self._l2n, net, dbu=dbu),
                caps=self._caps,
                unattached_plates=unattached,
            )
            labels = (self._l2n, net, self._label_layers)
            graph, port_owners = build(pin_site=promoted_pin_site(*labels))
            entry["resistance_graph"] = graph
            entry["_network_external_pins"] = external_pins
            if port_owners:
                entry["_device_port_owners"] = port_owners
            if self._pin_labels is not None:
                self._pin_labels.attach(entry, *labels, dbu, build)


def copy_resistance_graph(entry: dict[str, Any], report_net: dict[str, Any]) -> None:
    """Carry the opt-in ``resistance_graph`` key onto a report net, if present."""
    if "resistance_graph" in entry:
        report_net["resistance_graph"] = entry["resistance_graph"]


def resistance_graph_report(
    roles: list[GraphRole],
    contacts: kdb.Region | None,
    vias: list[kdb.Region],
    dbu: float,
    legacy_resistance_ohm: float,
    r_cut_ohm: float | None = None,
    deck: ParasiticsDeck | None = None,
    pin_site: PinSite | None = None,
    *,
    gates: Sequence[kdb.Region] = (),
    mos_ports: Sequence[PortInput] = (),
    caps: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Build a per-net resistance graph and render its terminal-pair matrix.

    The legacy scalar stays in the report for comparison and fallback.
    An explicit per-cut resistance overrides the deck's nominal value for
    each landing. A landing without either value is unsupported. Explicit
    caps override the corresponding builder defaults (issue #6964)."""
    return _resistance_graph_and_owners(
        roles,
        contacts,
        vias,
        dbu,
        legacy_resistance_ohm,
        r_cut_ohm,
        deck,
        pin_site,
        gates=[(None, gate) for gate in gates],
        mos_ports=[(port, None) for port in mos_ports],
        caps=caps,
    )[0]


def _resistance_graph_and_owners(
    roles: list[GraphRole],
    contacts: kdb.Region | None,
    vias: list[kdb.Region],
    dbu: float,
    legacy_resistance_ohm: float,
    r_cut_ohm: float | None = None,
    deck: ParasiticsDeck | None = None,
    pin_site: PinSite | None = None,
    *,
    gates: Sequence[tuple[kdb.NetTerminalRef | None, kdb.Region]] = (),
    mos_ports: Sequence[DevicePort] = (),
    device_count: int = 1,
    external_pins: int = 0,
    contact_owners: Callable[[kdb.Region], list[PortOwner]] | None = None,
    caps: Mapping[str, int] | None = None,
    add_pins: Callable[[list[PortInput], list[RoleInput]], None] | None = None,
    unattached_plates: int = 0,
) -> tuple[dict[str, Any], list[PortOwner]]:
    from .extract_resistance_graph import RoleInput, terminal_resistance_matrix

    resolver = cut_resistance_resolver(r_cut_ohm, deck)
    terminals = {port.name: port for port, _ in mos_ports}
    device_ports = list(mos_ports)
    for name, _rs, region, drawn in roles:
        for port, ref in device_ports_for_role(name, region, drawn, gates, dbu):
            terminals.setdefault(port.name, port)
            device_ports.append((port, ref))
    landings, ports, metal_only_contacts = _graph_landings_and_ports(
        roles, contacts, vias, dbu, resolver, terminals
    )
    # Keep all claims before the graph coalesces ports with the same name.
    port_owners = [
        (ref.device().id(), ref.terminal_id(), port.name)
        for port, ref in device_ports
        if ref is not None
    ]
    if contact_owners is not None and not metal_only_contacts.is_empty():
        port_owners.extend(contact_owners(metal_only_contacts))
    # Two geometry ports can both be on the same card terminal. Resolve any
    # contact claims before deciding whether that pair needs a pin port.
    ambiguous_pair = len(ports) == 2 and _pair_ownership_mismatch(port_owners)
    role_inputs = [
        RoleInput(name, sheet_res, tuple(region.merged().each()))
        for name, sheet_res, region, _drawn in roles
    ]
    lone_face = device_count == len(ports) == 1 and ports[0].name.startswith("device@")
    # A grouped reduction must keep the external pin independent of every card.
    if add_pins is not None:
        add_pins(ports, role_inputs)
        external_pins = sum(port.name.startswith("pin:") for port in ports)
    elif lone_face or ambiguous_pair or len(ports) > max(2, device_count):
        add_promoted_pin_port(ports, role_inputs, pin_site, dbu)
    # Card ownership applies to both device faces and one-sided contacts.
    graph, grouping = build_admitted_graph(
        role_inputs, ports, landings, dbu, port_owners, caps
    )
    matrix = terminal_resistance_matrix(graph, dbu=dbu)
    grouped_mismatch = False
    if grouping is not None and grouping.owners is not None:
        port_owners = list(grouping.owners)
        if len(grouping.ports) < len(ports):
            grouped_mismatch = _grouped_terminal_mismatch(
                matrix.terminals, port_owners, device_count, external_pins
            )
    terminal_mismatch = (
        grouped_mismatch
        or (unattached_plates > 0 and matrix.status == "ok")
        or (len(matrix.terminals) == 2 and _pair_ownership_mismatch(port_owners))
    )
    # An unsupported graph's matrix just repeats the graph's diagnostics.
    reported = (
        graph.diagnostics
        if graph.status != "ok"
        else (*graph.diagnostics, *matrix.diagnostics)
    )
    diagnostics = [
        {"code": d.code, "message": d.message, "detail": d.detail} for d in reported
    ]
    diagnostics.sort(key=lambda d: (d["code"], d["message"]))
    report = {
        "status": matrix.status,
        "terminals": list(matrix.terminals),
        "pair_resistance_ohm": [list(row) for row in matrix.pair_resistance_ohm],
        "legacy_resistance_ohm": legacy_resistance_ohm,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "diagnostics": diagnostics,
    }
    return _with_selected_resistance(
        report, terminal_mismatch=terminal_mismatch
    ), port_owners
