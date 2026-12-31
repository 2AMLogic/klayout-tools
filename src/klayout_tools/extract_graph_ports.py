"""Per-net adapter for the opt-in ``--resistance-graph`` report (issue #2982).

The graph attaches at contacts, vias, device-body cut edges and promoted pins.
The lumped star also uses the pin-label lookup to trace poly routes.
:class:`ResistanceGraphCollector` gathers per-net geometry for the graph,
which reports its terminal-pair matrix and scalar-selection provenance.
Over the terminal cap, a card terminal's one-sided contacts are counted --
and built -- once (``extract_graph_admission``, issue #10135). Each report
names where every terminal sits (``terminal_details``, the drawn-resistor
body-edge / contacted-end convention of ``extract_graph_terminals``) and
splits every pair value into sheet and per-cut parts (issue #11573).
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from . import extract_graph_budget as budget
from ._time_budget import checked
from .extract_cut_resistance import CutResistanceResolver, cut_resistance_resolver
from .extract_graph_admission import build_admitted_graph
from .extract_graph_mesh import boundary_lookup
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
from .extract_graph_pin_sites import (  # noqa: F401  (moved here, #11573)
    PinSite,
    add_promoted_pin_port,
    pin_label_layers,
    pin_label_sites,
    promoted_pin_site,
)
from .extract_graph_terminals import (
    GraphCut,
    ResistorEnds,
    ResistorHead,
    end_term_resistor_classes,
    index_resistor_bodies,
    resistor_ends,
    resistor_heads,
    terminal_details,
)
from .extract_network_mapping import (
    _grouped_terminal_mismatch,
    _pair_ownership_mismatch,
)
from .extract_network_mapping import (
    _with_selected_resistance as _with_selected_resistance,
)
from .extract_resistance_split import split_report

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .extract_graph_mos import DevicePort, GraphRole
    from .extract_network_mapping import PortOwner
    from .extract_pin_split import PinLabelScope
    from .extract_resistance_graph import LandingInput, PortInput, RoleInput
    from .extract_resistance_graph_caps import ResistanceGraphCaps
    from .extract_sub_metals import SubMetalLanding


class _NetLandings(NamedTuple):
    landings: list[LandingInput]
    one_sided_ports: dict[str, PortInput]
    metal_only_contacts: kdb.Region
    cuts: list[GraphCut]


def _graph_landings_and_ports(
    roles: list[GraphRole],
    contacts: kdb.Region | None,
    vias: list[kdb.Region],
    dbu: float,
    r_cut_for: CutResistanceResolver,
    sub_metals: Sequence[SubMetalLanding] = (),
) -> _NetLandings:
    """The ``LandingInput`` / terminal ``PortInput`` lists for one net.

    A contact/via polygon whose two sides are both modelled roles becomes a
    landing; one with a single modelled side is where current leaves the modelled
    conductor (into a device diffusion, or a level past the deck's coefficient
    table), so it becomes a terminal on that side. Device-body cut edges
    (drawn-layer interfaces) are terminals too. Every ordering is by integer
    geometry, so repeated equivalent requests are byte-identical.
    ``r_cut_for`` resolves each landing's per-cut resistance from the deck
    (or a uniform override) by its ``(lower_role, upper_role)``; a cut with
    no side on the conductor outline (a landing in the interior of a strap)
    is attached by its whole bounding box. A declared sub-metal cut is an
    internal join and supplies a landing only where both graph roles meet."""
    import klayout.db as kdb

    from .extract_resistance_graph import LandingInput, PortInput

    region_of = {name: region for name, _rs, region, _drawn in roles}
    sides_of = boundary_lookup(region_of)  # one outline index per role
    joins: list[tuple[kdb.Region, Sequence[str], str, bool]] = []
    if contacts is not None:
        joins.append((contacts, [*MOS_SD_ROLES, "diffusion", "poly"], "metal0", False))
    joins.extend(
        (via, [f"metal{i}"], f"metal{i + 1}", False) for i, via in enumerate(vias)
    )
    joins.extend((cut.region, *cut.role_pair(), True) for cut in sub_metals)

    landings: list[LandingInput] = []
    cuts: list[GraphCut] = []
    terminals: dict[str, PortInput] = {}
    metal_only_contacts = kdb.Region()
    for cut_region, lower_names, upper_name, internal in joins:
        for polygon in checked(cut_region.merged().each()):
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
            if len(attached) < (2 if internal else 1):
                continue
            sides = [sides_of(box, r) for r in attached]
            shared = [side for side in sides[0] if all(side in s for s in sides)]
            patch = shared[0] if shared else box
            cuts.append(GraphCut(polygon, lower, upper, patch))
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
                if cut_region is contacts and upper == "metal0" and lower is None:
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
    return _NetLandings(landings, terminals, metal_only_contacts, cuts)


class ResistanceGraphCollector:
    """Per-net geometry for ``--resistance-graph`` (#2982). Every method is a no-op
    unless ``enabled``, so the default path does no graph work and adds no key."""

    def __init__(
        self,
        l2n: kdb.LayoutToNetlist,
        enabled: bool,
        r_cut_ohm: float | None = None,
        deck: ParasiticsDeck | None = None,
        *,
        extraction_deck: ExtractionDeck,
        resistor_bodies: Mapping[str, kdb.Region] | None = None,
        caps: ResistanceGraphCaps | None = None,
        pin_labels: PinLabelScope | None = None,
    ) -> None:
        self._l2n = l2n
        self._pin_labels = pin_labels
        self._label_layers = pin_label_layers(l2n) if enabled else {}
        self._enabled = enabled
        self._r_cut_ohm = r_cut_ohm
        self._deck = deck
        self._end_classes = (
            end_term_resistor_classes(extraction_deck) if enabled else frozenset()
        )
        self._resistor_bodies = (
            index_resistor_bodies(resistor_bodies or {}) if enabled else {}
        )
        # Index the source/drain layers once for all terminal footprint queries.
        self._sd_layers = (
            mos_sd_layers(l2n, extraction_deck.mos_flavours)
            if enabled
            and deck
            and (
                deck.diffusion_contacts
                or any(
                    cut.joins == "diffusion"
                    for level in extraction_deck.sub_metals
                    for cut in level.cuts
                )
            )
            else None
        )
        self._plates = (
            plate_attachments(l2n, extraction_deck, deck) if deck and enabled else ()
        )
        self._caps = caps
        self._roles: dict[Any, list[GraphRole]] = {}
        self._landings: dict[
            Any, tuple[kdb.Region | None, list[kdb.Region], Sequence[SubMetalLanding]]
        ] = {}

    def begin_net(
        self,
        net: Any,
        contacts: kdb.Region | None,
        vias: list[kdb.Region],
        sub_metals: Sequence[SubMetalLanding] = (),
    ) -> None:
        if self._enabled:
            self._roles[net] = []
            self._landings[net] = (contacts, vias, sub_metals)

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

    def _diffusion_contacts(
        self,
        net: kdb.Net,
        contacts: kdb.Region | None,
        sub_metals: Sequence[SubMetalLanding],
    ) -> kdb.Region | None:
        """Candidate cuts meeting this net's routing conductor.

        The MOS port builder checks the other side against each terminal's
        extracted source or drain. Here a sub-metal cut has to land on its
        declared level as well, even when diffusion already owns the cut.
        """
        region = contacts if self._deck and self._deck.diffusion_contacts else None
        conductors = {name: shape for name, _, shape, _ in self._roles[net]}
        for cut in sub_metals:
            conductor = conductors.get(cut.level)
            if cut.joins == "diffusion" and conductor is not None:
                landed = cut.region.merged().overlapping(conductor)
                region = landed if region is None else region + landed
        return region

    @budget.bounded_net_graph
    def attach(self, entry: dict[str, Any], net: Any, dbu: float) -> None:
        """Add the additive ``resistance_graph`` key to a finished ground entry."""
        if self._enabled:
            # Even preparing device ports can exhaust the budget. Capture the
            # admitted labels first so a legacy fallback can explain the join.
            labels = (self._l2n, net, self._label_layers)
            scope = self._pin_labels
            plan = scope.record_labels(entry, *labels) if scope is not None else None
            contacts, vias, sub_metals = self._landings[net]
            mos_roles, mos_ports = mos_graph_inputs(
                self._l2n,
                net,
                self._sd_layers,
                self._diffusion_contacts(net, contacts, sub_metals),
                dbu,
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
                sub_metals=sub_metals,
                gates=shared_net_gates(self._l2n, net),
                mos_ports=[*mos_ports, *plate_ports],
                device_count=net.terminal_count(),
                external_pins=external_pins,
                contact_owners=partial(mos_contact_owners, self._l2n, net, dbu=dbu),
                caps=self._caps,
                unattached_plates=unattached,
                heads=resistor_heads(
                    self._l2n, net, dbu, self._resistor_bodies, self._end_classes
                ),
            )
            graph, port_owners = build(pin_site=promoted_pin_site(*labels))
            entry["resistance_graph"] = graph
            entry["_network_external_pins"] = external_pins
            if port_owners:
                entry["_device_port_owners"] = port_owners
            if scope is not None and plan is not None:
                scope.solve(*plan, net, dbu, build)


def copy_resistance_graph(entry: dict[str, Any], report_net: dict[str, Any]) -> None:
    """Carry the opt-in ``resistance_graph`` key onto a report net, if present."""
    if "resistance_graph" in entry:
        report_net["resistance_graph"] = entry["resistance_graph"]


@budget.bounded_graph_report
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
    caps: ResistanceGraphCaps | None = None,
) -> dict[str, Any]:
    """Build a per-net resistance graph and render its terminal-pair matrix.

    The legacy scalar stays for comparison and fallback. An explicit per-cut
    resistance overrides the deck's nominal value; a landing with neither is
    unsupported. Explicit caps override the builder defaults (issue #6964)."""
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


def _collect_ports(
    roles: Sequence[GraphRole],
    gates: Sequence[tuple[kdb.NetTerminalRef | None, kdb.Region]],
    dbu: float,
    mos_ports: Sequence[DevicePort],
    via_ports: Mapping[str, PortInput],
    ends: ResistorEnds,
) -> tuple[list[PortInput], list[PortOwner]]:
    """Resolve owned contacts and body faces before coalescing named terminals."""
    candidates = [*mos_ports, *ends.ports]
    for role, _, region, drawn in roles:
        candidates.extend(device_ports_for_role(role, region, drawn, gates, dbu))
    candidates.extend((port, None) for port in via_ports.values())
    terminals: dict[str, PortInput] = {}
    owners = []
    for port, ref in candidates:
        if (
            ref is None
            and port.patches
            and (port.name, port.patches[0][0]) in ends.replaced
        ):
            continue
        terminals.setdefault(port.name, port)
        if ref is not None:
            owners.append((ref.device().id(), ref.terminal_id(), port.name))
    return [terminals[name] for name in sorted(terminals)], owners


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
    caps: ResistanceGraphCaps | None = None,
    add_pins: Callable[[list[PortInput], list[RoleInput]], None] | None = None,
    unattached_plates: int = 0,
    probe_bound: Literal["upper", "lower"] | None = None,
    heads: Sequence[ResistorHead] = (),
    sub_metals: Sequence[SubMetalLanding] = (),
) -> tuple[dict[str, Any], list[PortOwner]]:
    """Build the graph at physical terminals and keep their card ownership."""
    from .extract_resistance_graph import RoleInput, terminal_resistance_matrix

    resolver = cut_resistance_resolver(r_cut_ohm, deck)
    joins = _graph_landings_and_ports(roles, contacts, vias, dbu, resolver, sub_metals)
    ends = resistor_ends(
        heads, joins.cuts, {name: region for name, _, region, _ in roles}, dbu
    )
    ports, port_owners = _collect_ports(
        roles, gates, dbu, mos_ports, joins.one_sided_ports, ends
    )
    if contact_owners is not None and not joins.metal_only_contacts.is_empty():
        port_owners.extend(contact_owners(joins.metal_only_contacts))
    # Resolve contact claims before deciding whether the pair needs a pin.
    ambiguous_pair = len(ports) == 2 and _pair_ownership_mismatch(port_owners)
    role_inputs = [
        RoleInput(name, sheet_res, tuple(region.merged().each()))
        for name, sheet_res, region, _drawn in roles
    ]
    lone_face = device_count == len(ports) == 1 and ports[0].name.startswith("device@")
    device_to_pin = (
        bool(sub_metals and mos_ports) and device_count == external_pins == 1
    )
    # A grouped reduction must keep the external pin independent of every card.
    if add_pins is not None:
        add_pins(ports, role_inputs)
        external_pins = sum(port.name.startswith("pin:") for port in ports)
    elif (
        device_to_pin
        or lone_face
        or ambiguous_pair
        or len(ports) > max(2, device_count)
    ):
        add_promoted_pin_port(ports, role_inputs, pin_site, dbu)
    graph, grouping = build_admitted_graph(
        role_inputs, ports, joins.landings, dbu, port_owners, caps
    )
    if probe_bound is not None:
        from .extract_probe_bounds import probe_mesh
        from .extract_resistance_graph_caps import size_caps

        graph = probe_mesh(graph, role_inputs, size_caps(caps), probe_bound)
        budget.note_graph_size(len(graph.terminals), len(graph.nodes))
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
        or (
            device_to_pin
            and len(matrix.terminals) == 2
            and _grouped_terminal_mismatch(
                matrix.terminals, port_owners, device_count, external_pins
            )
        )
    )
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
        **split_report(matrix),
        "terminal_details": terminal_details(
            matrix.terminals, ports if grouping is None else grouping.ports, ends
        ),
        "legacy_resistance_ohm": legacy_resistance_ohm,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "diagnostics": diagnostics,
    }
    return _with_selected_resistance(
        report, terminal_mismatch=terminal_mismatch
    ), port_owners
