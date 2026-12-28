"""Caller-declared measurement ports for ``--resistance-graph`` (issue #10675).

``klt extract --resistance-port`` names a port on one net by conductor layer
and box, or by cell edge. On a net with declared ports those ports are the
graph's only terminals: the contacts, device faces and promoted pins the graph
otherwise finds by itself carry no current in a port-to-port measurement, so
they are left out, and so is the idealized diffusion under a MOS source or
drain contact. Every other net keeps its geometry-derived terminals.

A box port holds all of the net's metal on its layer inside the box at one
potential. An edge port attaches along the metal that ends on the cell edge.
Both read the selected net's own polygons, so another net bordering or
overlapping a box is never part of the port. Declarations that reach exactly
the same metal are one electrode, modelled once, with 0 ohm between their names.

A terminal port (``terminals=``, issue #10676) names device terminals instead
of a place: every selected terminal of the net is tied to one equipotential,
the way the graph treats one card terminal's contacts. Each terminal keeps its
own way in -- its contacted diffusion and its contact cut -- so a row of
fingers reads the parallel combination of their contacts. Diffusion under the
terminals nobody selected is left out, as before.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number
from .extract_base import ExtractError, spice_safe_net_name
from .extract_cut_resistance import cut_resistance_resolver
from .extract_declared_port_geometry import FLAG, declared_electrodes
from .extract_declared_port_terminals import (
    DeviceTerminal,
    device_terminal_owners,
    parse_terminals,
    tied_device_ports,
)
from .extract_graph_ports import ResistanceGraphCollector, _graph_landings_and_ports
from .extract_resistance_graph import (
    MAX_GRAPH_TERMINALS,
    GraphDiagnostic,
    LandingInput,
    PortInput,
    ResistanceGraph,
    RoleInput,
    build_resistance_graph,
    terminal_resistance_matrix,
)
from .extract_resistance_split import split_report

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .extract_graph_mos import GraphRole
    from .extract_pin_split import PinLabelScope

EDGES = ("left", "right", "bottom", "top")
_KEYS = ("name", "net", "layer", "box", "edge", "terminals")
_PLACEMENT = ("layer", "box", "edge")
_SPEC_FORM = (
    "name=<id>,net=<net>,layer=<role>,box=<x0>:<y0>:<x1>:<y1> (micrometres), "
    f"edge=<{'|'.join(EDGES)}> in place of box, or "
    "terminals=<device>.<terminal>[+...] in place of layer, box and edge"
)


@dataclass(frozen=True)
class ResistancePort:
    """One declared port. Exactly one of ``box_um``, ``edge`` and ``terminals``
    is set; ``layer`` belongs to the first two alone."""

    name: str
    net: str
    layer: str | None = None
    box_um: tuple[float, float, float, float] | None = None
    edge: str | None = None
    terminals: tuple[DeviceTerminal, ...] | None = None


# -- Request parsing -----------------------------------------------------------


def _entry_fields(entry: Any) -> dict[str, Any]:
    """The raw fields of one spec string or request-document object."""
    if isinstance(entry, Mapping):
        unknown = sorted(str(key) for key in entry if key not in _KEYS)
        if unknown:
            raise ExtractError(
                f"{FLAG} entry has unknown key(s) {', '.join(unknown)} "
                f"(expected {', '.join(_KEYS)})"
            )
        return {key: value for key, value in entry.items() if value is not None}
    if not isinstance(entry, str):
        raise ExtractError(f"{FLAG} entry must be a string or object, got {entry!r}")
    fields: dict[str, Any] = {}
    for part in entry.split(","):
        key, sep, value = part.partition("=")
        key = key.strip()
        if not sep or key not in _KEYS:
            raise ExtractError(
                f"{FLAG} entry {entry!r} is not {_SPEC_FORM} -- bad segment {part!r}"
            )
        if key in fields:
            raise ExtractError(f"{FLAG} entry {entry!r} repeats key {key!r}")
        fields[key] = value.strip()
    if "box" in fields:
        fields["box"] = [_number(text) for text in fields["box"].split(":")]
    return fields


def _number(text: str) -> float | str:
    try:
        return float(text)
    except ValueError:
        return text  # refused by _parse_box, which quotes the whole box


def _parse_box(value: Any, name: str) -> tuple[float, float, float, float]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or not all(is_finite_number(v) for v in value)
    ):
        raise ExtractError(
            f"{FLAG} {name!r}: box must be four finite numbers x0, y0, x1, y1 "
            f"in micrometres (got {value!r})"
        )
    x0, y0, x1, y1 = (float(v) for v in value)
    if x1 <= x0 or y1 <= y0:
        raise ExtractError(
            f"{FLAG} {name!r}: box must have x1 > x0 and y1 > y0 (got {value!r})"
        )
    return x0, y0, x1, y1


def _parse_entry(entry: Any) -> ResistancePort:
    fields = _entry_fields(entry)
    for key in ("name", "net"):
        value = fields.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ExtractError(
                f"{FLAG} entry {entry!r} needs a non-empty {key!r} ({_SPEC_FORM})"
            )
    name, net = fields["name"].strip(), fields["net"].strip()
    if "terminals" in fields:
        if any(key in fields for key in _PLACEMENT):
            raise ExtractError(
                f"{FLAG} {name!r}: terminals reaches the net through the devices' "
                f"own contacts; give none of {', '.join(_PLACEMENT)}"
            )
        return ResistancePort(
            name, net, terminals=parse_terminals(fields["terminals"], name)
        )
    layer = fields.get("layer")
    if not isinstance(layer, str) or not layer.strip():
        raise ExtractError(
            f"{FLAG} entry {entry!r} needs a non-empty 'layer' ({_SPEC_FORM})"
        )
    if ("box" in fields) == ("edge" in fields):
        raise ExtractError(f"{FLAG} {name!r} needs exactly one of box and edge")
    port = ResistancePort(name, net, layer.strip())
    if "box" in fields:
        box_um = _parse_box(fields["box"], name)
        return ResistancePort(port.name, port.net, port.layer, box_um=box_um)
    if fields["edge"] not in EDGES:
        raise ExtractError(
            f"{FLAG} {name!r}: edge must be one of {', '.join(EDGES)} "
            f"(got {fields['edge']!r})"
        )
    return ResistancePort(port.name, port.net, port.layer, edge=fields["edge"])


def _modelled_roles(deck: ParasiticsDeck) -> list[str]:
    """The conductor roles ``deck`` has a sheet resistance for, named as in
    ``parasitics.nets[].by_layer[].layer``."""
    roles = [role for role in ("diffusion", "poly") if getattr(deck, role) is not None]
    return roles + [f"metal{i}" for i, rc in enumerate(deck.metals) if rc is not None]


def resolve_resistance_ports(
    raw: Any,
    deck: ParasiticsDeck | None,
    *,
    resistance_graph: bool,
    emits_graph: bool = False,
) -> tuple[ResistancePort, ...]:
    """The declared ports of one request, in the order given.

    ``raw`` holds flag spec strings and/or request-document objects. Every
    request error is raised here, before any geometry is read. ``emits_graph``
    marks a run that writes graph results onto device cards (``klt pex``);
    declared ports are not device terminals, so the two are exclusive."""
    if raw is None:
        return ()
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise ExtractError(
            f"{FLAG} entries must be given as an array of port objects or spec "
            f"strings (got {type(raw).__name__})"
        )
    if not raw:
        return ()
    if not resistance_graph:
        raise ExtractError(f"{FLAG} requires --resistance-graph")
    if emits_graph:
        raise ExtractError(
            f"{FLAG} cannot be combined with emit_selected_resistance or "
            "emit_resistance_network: a declared port is not a device terminal"
        )
    ports = tuple(_parse_entry(entry) for entry in raw)
    _check_names(ports)
    roles = _modelled_roles(deck) if deck is not None else []
    for port in ports:
        if port.layer is not None and port.layer not in roles:
            raise ExtractError(
                f"{FLAG} {port.name!r}: this deck has no sheet resistance for "
                f"layer {port.layer!r} (available: {', '.join(roles)})"
            )
    return ports


def _check_names(ports: Sequence[ResistancePort]) -> None:
    seen: set[str] = set()
    per_net: dict[str, list[str]] = {}
    for port in ports:
        if port.name in seen:
            raise ExtractError(f"{FLAG} name {port.name!r} is given more than once")
        seen.add(port.name)
        per_net.setdefault(port.net, []).append(port.name)
    for net, names in per_net.items():
        if len(names) < 2:
            raise ExtractError(
                f"{FLAG} {names[0]!r} is the only port on net {net!r}; a "
                "resistance needs at least two ports on the same net"
            )


def require_measured_nets(
    ports: Sequence[ResistancePort],
    parasitic_nets: tuple[list[dict[str, Any]], Any, Any] | None,
) -> None:
    """Refuse a port on a net the parasitics pass did not report: there is no
    ``parasitics.nets[]`` entry that could carry the port's diagnostic."""
    ground = parasitic_nets[0] if parasitic_nets is not None else []
    measured = {spice_safe_net_name(entry["net"]) for entry in ground}
    for port in ports:
        if port.net not in measured:
            offered = ", ".join(sorted(measured)[:10]) or "none"
            more = len(measured) - 10
            raise ExtractError(
                f"{FLAG} {port.name!r}: net {port.net!r} has no entry in "
                f"parasitics.nets[] (measured: {offered}"
                + (f", +{more} more" if more > 0 else "")
                + "). Spell the net as parasitics.nets[].net does; the deck's "
                "substrate net and nets left out by --parasitics-net are not "
                "measured"
            )


def _over_terminal_cap(
    declared: int, caps: Mapping[str, int] | None
) -> ResistanceGraph | None:
    """The refusal for a net with more declared ports than the terminal cap.
    Every declaration is a row of the report's matrix, so ports that miss or
    share an electrode count like any other."""
    limit = (caps or {}).get("max_terminals", MAX_GRAPH_TERMINALS)
    if declared <= limit:
        return None
    refusal = GraphDiagnostic(
        "graph_too_large",
        f"{declared} terminals exceed the {limit} cap",
        {"terminals": declared, "max_terminals": limit},
    )
    return ResistanceGraph("unsupported", (), (), (), (refusal,))


def _by_declared_name(
    diagnostic: GraphDiagnostic, electrode_of: Mapping[str, str]
) -> GraphDiagnostic:
    """``terminals_disconnected`` with every name on each electrode listed."""
    if diagnostic.code != "terminals_disconnected":
        return diagnostic
    groups = [
        sorted(name for name, electrode in electrode_of.items() if electrode in group)
        for group in diagnostic.detail["groups"]
    ]
    return GraphDiagnostic(diagnostic.code, diagnostic.message, {"groups": groups})


def declared_port_report(
    roles: Sequence[GraphRole],
    landings: Sequence[LandingInput],
    ports: Sequence[ResistancePort],
    cell_box: kdb.Box,
    dbu: float,
    legacy_resistance_ohm: float,
    caps: Mapping[str, int] | None = None,
    device_ports: Mapping[str, tuple[PortInput, Sequence[DeviceTerminal]]] = {},
) -> dict[str, Any]:
    """One net's ``resistance_graph`` report with ``ports`` as its terminals.

    ``terminals`` and the matrix follow the declaration order. A port that
    reaches no metal keeps its place with ``None`` pairs and is named by an
    ``unattached_port`` diagnostic. ``device_ports`` holds, per terminal
    port, its graph port and the members tied on this net."""
    regions = {name: region.merged() for name, _rs, region, _drawn in roles}
    attached, electrode_of, declared, missed = declared_electrodes(
        regions, [port for port in ports if port.terminals is None], cell_box, dbu
    )
    entries = {entry["name"]: entry for entry in declared}
    for port in ports:
        if port.terminals is None:
            continue
        tied = device_ports.get(port.name)
        entries[port.name] = {
            "name": port.name,
            "terminals": [
                {"device": member.device, "terminal": member.terminal}
                for member in (tied[1] if tied else ())
            ],
        }
        if tied is None:
            missed.append(
                GraphDiagnostic(
                    "unattached_port",
                    f"port {port.name!r}: none of its selected device terminals "
                    f"is on this copy of net {port.net!r}",
                    {
                        "port": port.name,
                        "net": port.net,
                        "terminals": [member.text for member in port.terminals or ()],
                    },
                )
            )
            continue
        attached.append(tied[0])
        electrode_of[port.name] = port.name
    declared = [entries[port.name] for port in ports]
    graph = _over_terminal_cap(len(ports), caps) or build_resistance_graph(
        [
            RoleInput(name, sheet_res, tuple(regions[name].each()))
            for name, sheet_res, _region, _drawn in roles
        ],
        attached,
        list(landings),
        dbu,
        **(caps or {}),
    )
    matrix = terminal_resistance_matrix(graph, dbu=dbu)
    status = matrix.status
    matrix_notes = [_by_declared_name(d, electrode_of) for d in matrix.diagnostics]
    # Names sharing an electrode are 0 ohm apart without a solve. When every
    # port that reaches metal shares one, there is nothing else to solve.
    if graph.status == "ok" and len(attached) == 1 and len(electrode_of) > 1:
        status, matrix_notes = "ok", []
    names = [port.name for port in ports] if graph.status == "ok" else []
    reported = [*missed, *graph.diagnostics]
    if graph.status == "ok":  # otherwise the matrix repeats the graph's own
        reported.extend(matrix_notes)
    # Expand every measurement by the same physical electrode identity. A
    # missed declaration has only its own zero diagonal; two attached names
    # sharing one electrode are also zero apart even without a matrix solve.
    positions = {name: i for i, name in enumerate(matrix.terminals)}
    electrodes = [electrode_of.get(name) for name in names]

    def expanded(rows: Sequence[Sequence[float | None]]) -> list[list[float | None]]:
        if status != "ok":
            return []
        return [
            [
                0.0
                if i == j or (a is not None and a == b)
                else rows[positions[a]][positions[b]]
                if a is not None and b is not None
                else None
                for j, b in enumerate(electrodes)
            ]
            for i, a in enumerate(electrodes)
        ]

    roles_of = {
        port.name: sorted({role for role, _box in port.patches}) for port in attached
    }

    return {
        "status": status,
        "terminals": names,
        "pair_resistance_ohm": expanded(matrix.pair_resistance_ohm),
        **{key: expanded(rows) for key, rows in split_report(matrix).items()},
        "terminal_details": [
            {
                "name": name,
                "site": "declared_port",
                "roles": roles_of.get(electrode_of.get(name, ""), []),
            }
            for name in names
        ],
        "legacy_resistance_ohm": legacy_resistance_ohm,
        "nodes": len(graph.nodes),
        "edges": len(graph.edges),
        "diagnostics": sorted(
            (
                {"code": d.code, "message": d.message, "detail": d.detail}
                for d in reported
            ),
            key=lambda d: (d["code"], d["message"]),
        ),
        # A port-to-port value is a measurement between two chosen places. It
        # is not the net's lumped resistance, so it is never selected as one.
        "selected_resistance_ohm": legacy_resistance_ohm,
        "selected_resistance_split_ohm": None,
        "resistance_source": "legacy",
        "resistance_source_reason": "declared_ports",
        "declared_ports": declared,
    }


class DeclaredPortCollector(ResistanceGraphCollector):
    """:class:`ResistanceGraphCollector` that measures between the declared
    ports on the nets that have them. ``drawn`` is the drawn geometry of each
    conductor role; the metal levels ``deck`` has a sheet resistance for span
    the cell the edge ports refer to."""

    def __init__(
        self,
        l2n: kdb.LayoutToNetlist,
        enabled: bool,
        r_cut_ohm: float | None,
        deck: ParasiticsDeck,
        *,
        extraction_deck: ExtractionDeck,
        caps: Mapping[str, int] | None = None,
        ports: Sequence[ResistancePort] = (),
        resistor_bodies: Mapping[str, kdb.Region] | None = None,
        drawn: Mapping[str, kdb.Region] | None = None,
        pin_labels: PinLabelScope | None = None,
    ) -> None:
        import klayout.db as kdb

        super().__init__(
            l2n,
            enabled,
            r_cut_ohm,
            deck,
            extraction_deck=extraction_deck,
            resistor_bodies=resistor_bodies,
            caps=caps,
            pin_labels=pin_labels,
        )
        self._ports: dict[str, list[ResistancePort]] = {}
        for port in ports:
            self._ports.setdefault(port.net, []).append(port)
        self._terminal_owners: dict[DeviceTerminal, int] | None = None
        self._cell_box = kdb.Box()
        priced = set(_modelled_roles(deck))
        for role, region in (drawn or {}).items():
            if role.startswith("metal") and role in priced:
                self._cell_box += region.bbox()

    def attach(self, entry: dict[str, Any], net: Any, dbu: float) -> None:
        ports = self._ports.get(spice_safe_net_name(entry["net"]))
        if ports is None:
            super().attach(entry, net, dbu)
            return
        contacts, vias = self._landings[net]
        if self._terminal_owners is None:
            # Every selection of the request is resolved against the circuit
            # once, before any net is tied: one nothing can attach is an
            # error, never a silent omission from a tie.
            self._terminal_owners = device_terminal_owners(
                [port for named in self._ports.values() for port in named],
                net.circuit(),
                self._deck,
            )
        # Only the selected terminals keep a source/drain role: its zero sheet
        # resistance stands for the way to a device face, and under any other
        # contact it would short the rail between its own diffusion contacts.
        diffusion, device_ports = tied_device_ports(
            self._l2n,
            net,
            self._sd_layers,
            contacts,
            dbu,
            ports,
            self._terminal_owners,
        )
        roles = diffusion + self._roles[net]
        resolver = cut_resistance_resolver(self._r_cut_ohm, self._deck)
        joins = _graph_landings_and_ports(roles, contacts, vias, dbu, resolver)
        entry["resistance_graph"] = declared_port_report(
            roles,
            joins.landings,
            ports,
            self._cell_box,
            dbu,
            entry["resistance_ohm"],
            self._caps,
            device_ports,
        )
