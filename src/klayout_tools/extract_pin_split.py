"""One ``.SUBCKT`` pin per labelled position on a routed net (issue #10720).

KLayout promotes labels on the same conductor to one pin such as ``AIN|PAD``.
With ``--resistance-network``, :meth:`PinLabelScope.attach` solves a graph
with ports for the admitted labels. A point attachment is checked against
a finer mesh with finite probes (issue #10739). :func:`split_pin_plan` maps
and reduces the verified graph, and :func:`retie_split_pins` drops the ties
that the emitted route replaces. Refusals retain the ordinary network and
:meth:`SplitPins.report` records the reason.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import combinations
from typing import TYPE_CHECKING, Any

from .extract_base import SPICE_HIERARCHY_SEPARATOR, spice_safe_net_name
from .extract_graph_mesh import reference_mesh_cuts
from .extract_graph_ports import PinSite, add_promoted_pin_port, pin_label_sites
from .extract_network_mapping import (
    PortOwner,
    TerminalMapping,
    _map_extracted_terminals,
    distinct_ports,
)

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .extract_resistance_graph import PortInput, RoleInput
    from .extract_resistance_network import ReducedNetwork

#: The owner recorded for the names no pin may take: SPICE ground and the
#: deck's substrate net. ``Net.cluster_id`` of an extracted net is never 0.
_RESERVED = 0

#: The side in um of the finite reference electrode that replaces each
#: 2 x 2 dbu point. The reference resolves spreading both at the probe and
#: where a narrow wire opens into the pad.
POINT_PROBE_UM = 0.5
POINT_TOLERANCE = 0.3


@dataclass(frozen=True)
class PinLabelScope:
    """Which drawn labels may name a pin, and who already carries each name.

    ``declared`` is the ``--pins``/``--def-pins`` union, ``selected`` the
    labels ``--pin-source-cells`` reached per net, and ``top_texts`` the
    ``(text, x, y)`` drawn in the top cell itself under ``--top-cell-pins``.
    Each is ``None`` without its flag. ``tied`` holds the canonical pin of
    every ``--tie-declared-pins`` net."""

    owners: Mapping[str, Collection[int]]
    tied: Collection[str] = frozenset()
    declared: Collection[str] | None = None
    selected: Mapping[int, Collection[str]] | None = None
    top_texts: Collection[tuple[str, int, int]] | None = None

    def admits(self, net_id: int, site: PinSite) -> bool:
        """Whether the promotion flags let this drawn label name a pin."""
        selected = (self.selected or {}).get(net_id)
        return (
            (self.declared is None or site.name in self.declared)
            and (selected is None or site.name in selected)
            and (
                self.top_texts is None or (site.name, site.x, site.y) in self.top_texts
            )
        )

    def available(self, net_id: int, name: str) -> bool:
        """Whether ``name`` can be a node of its own: no other net carries it
        in any letter case, and it is not a hierarchical path."""
        return SPICE_HIERARCHY_SEPARATOR not in name and not (
            set(self.owners.get(name.casefold(), ())) - {net_id}
        )

    def attach(
        self,
        entry: dict[str, Any],
        l2n: kdb.LayoutToNetlist,
        net: kdb.Net,
        label_layers: Mapping[int, str],
        dbu: float,
        build: Callable[..., tuple[dict[str, Any], list[PortOwner]]],
    ) -> None:
        """Record a :class:`SplitPins` on ``entry`` for a pin net with two or
        more admitted labels. ``build`` is the net's own graph builder; its
        ``add_pins`` hook gets the port and role lists before the graph is
        built, so a refused placement costs no solve. A label placed at a
        point costs a second solve, which cross-checks the first."""
        if not net.cluster_id or net.pin_count() != 1:
            return
        sites = pin_label_sites(l2n, net, label_layers, None)
        labels = {site.name for site in sites if self.admits(net.cluster_id, site)}
        if len(labels) < 2:
            return
        split = SplitPins(tuple(sorted(labels)))
        tied = net.expanded_name() in self.tied

        def add_pins(ports: list[PortInput], roles: list[RoleInput]) -> None:
            split.pins, split.pointed = _place_pins(ports, roles, usable, dbu, tied)

        try:
            usable = _usable_sites(net, sites, self, tied)
            candidate = build(add_pins=add_pins)
            split.graph, split.owners = candidate
            if split.pointed and (
                reason := _point_reason(build, candidate, usable, dbu, tied)
            ):
                raise _StaysJoined(reason)
        except _StaysJoined as refusal:
            split.reason = refusal.args[0]
            split.graph, split.pins = None, ()
        entry["_split_pins"] = split


def _name_owners(
    circuit: kdb.Circuit, substrate_net: str, ties: Sequence[Mapping[str, Any]]
) -> dict[str, set[int]]:
    """``{case-folded name: the nets that carry it}``: each net's own name,
    and every label joined into a pin's name or tied to it."""
    owners = {"0": {_RESERVED}, substrate_net.casefold(): {_RESERVED}}
    tied_pins = {tie["pin"]: tie["tied_pins"] for tie in ties}
    for index, net in enumerate(circuit.each_net()):
        name = net.expanded_name()
        names = {name}
        if net.pin_count():
            names.update(name.split(","), tied_pins.get(name, ()))
        for carried in names:
            owners.setdefault(carried.casefold(), set()).add(
                net.cluster_id or -1 - index
            )
    return owners


def _top_cell_texts(
    top_cell: kdb.Cell, deck: ExtractionDeck
) -> frozenset[tuple[str, int, int]]:
    """Every ``(text, x, y)`` drawn directly in ``top_cell`` on a label layer."""
    layout = top_cell.layout()
    indexes = {
        layout.find_layer(*pair)
        for pair in (deck.well_label, deck.poly_label, *deck.metal_labels)
        if pair is not None
    }
    return frozenset(
        (shape.text.string, shape.text.x, shape.text.y)
        for index in indexes
        if index is not None
        for shape in top_cell.shapes(index).each()
        if shape.is_text()
    )


def pin_label_scope(
    enabled: bool,
    circuit: kdb.Circuit | None,
    deck: ExtractionDeck,
    top_cell: kdb.Cell,
    *,
    top_cell_pins_only: bool = False,
    declared_pins: Collection[str] | None = None,
    def_pins: Collection[str] | None = None,
    selected_by_cluster: Mapping[int, Collection[str]] | None = None,
    pin_renames: Mapping[str, Any] | None = None,
) -> PinLabelScope | None:
    """The run's :class:`PinLabelScope`, or ``None`` outside
    ``--resistance-network`` (``enabled``). Call it after the last pass that
    renames a net or changes which nets are pins."""
    if not enabled or circuit is None:
        return None
    ties = (pin_renames or {}).get("ties") or ()
    declared = None
    if declared_pins is not None or def_pins is not None:
        declared = frozenset(declared_pins or ()) | frozenset(def_pins or ())
    return PinLabelScope(
        _name_owners(circuit, deck.substrate_net, ties),
        frozenset(tie["pin"] for tie in ties),
        declared,
        selected_by_cluster,
        _top_cell_texts(top_cell, deck) if top_cell_pins_only else None,
    )


@dataclass(frozen=True)
class SplitPin:
    """One pin: its net name, the labels at its position (sorted) and the
    graph terminal it is attached at."""

    name: str
    labels: tuple[str, ...]
    terminal: str


@dataclass
class SplitPins:
    """A net with two or more labels that may name a pin.

    ``pins`` starts with the pin that keeps the net object. ``reason`` is why
    the labels stay on one pin, and ``written`` whether they did not."""

    labels: tuple[str, ...]
    reason: str | None = None
    pins: tuple[SplitPin, ...] = ()
    graph: dict[str, Any] | None = None
    owners: Sequence[PortOwner] = field(default_factory=tuple)
    pointed: bool = False
    written: bool = False

    def report(self, override: str | None) -> dict[str, Any]:
        """The additive ``resistance_graph.network.pin_labels`` block.
        ``override`` is the fallback that kept the net off this path."""
        pins = self.pins if self.written else ()
        return {
            "labels": [spice_safe_net_name(label) for label in self.labels],
            "separate_pins": self.written,
            "reason": None if self.written else self.reason or override,
            "pins": [
                {
                    "pin": spice_safe_net_name(pin.name),
                    "labels": [spice_safe_net_name(label) for label in pin.labels],
                    "graph_terminal": pin.terminal,
                }
                for pin in pins
            ],
        }


class _StaysJoined(Exception):
    """The labels cannot be separate pins; ``args[0]`` is the reason."""


def _usable_sites(
    net: kdb.Net, sites: Collection[PinSite], scope: PinLabelScope, tied: bool
) -> list[PinSite]:
    """The admitted labels drawn at one position only, sorted by name.

    A ``tied`` net can leave a label out, because its tie still writes it.
    Any other net is split completely or not at all."""
    if net.subcircuit_pin_count():
        raise _StaysJoined("subcircuit_pins")
    if set(net.expanded_name().split(",")) - {site.name for site in sites}:
        # A name from elsewhere (a DEF or LVS name, the substrate) has no
        # position, so it cannot be assigned to one of the pins.
        raise _StaysJoined("unplaced_label")
    by_name: dict[str, list[PinSite]] = {}
    for site in sites:
        if scope.admits(net.cluster_id, site):
            by_name.setdefault(site.name.casefold(), []).append(site)
    once = sorted(group[0] for group in by_name.values() if len(group) == 1)
    if len(once) < 2 or (len(once) < len(by_name) and not tied):
        raise _StaysJoined("repeated_label")
    if not all(scope.available(net.cluster_id, site.name) for site in once):
        raise _StaysJoined("name_unavailable")
    return once


def _is_point(port: PortInput) -> bool:
    """Whether the label got a 2 x 2 dbu point instead of a cross section,
    because its metal is exactly as wide as it is tall there (a square pad)."""
    return all(max(box.width(), box.height()) <= 2 for _role, box in port.patches)


def _probe_box(site: PinSite, side: int, role: RoleInput) -> kdb.Box:
    """Place the full ``side``-DBU square on metal, centring to half a DBU."""
    import klayout.db as kdb

    x, y = site.x - side // 2, site.y - side // 2
    box = kdb.Box(x, y, x + side, y + side)
    if not (kdb.Region(box) - kdb.Region(list(role.polygons))).is_empty():
        raise _StaysJoined("point_probe_unavailable")
    return box


def _place_pins(
    ports: list[PortInput],
    roles: list[RoleInput],
    sites: Iterable[PinSite],
    dbu: float,
    tied: bool,
    probe_side: int | None = None,
) -> tuple[tuple[SplitPin, ...], bool]:
    """Place label ports, merging shared cross sections and flagging points."""
    labels_at: dict[str, list[str]] = {}
    port_at: dict[Any, str] = {}
    pointed = False
    for site in sites:
        count = len(ports)
        add_promoted_pin_port(ports, roles, site, dbu)
        if len(ports) == count:
            if tied:
                continue
            raise _StaysJoined("unplaced_label")
        port = ports[-1]
        if _is_point(port):
            pointed = True
            if probe_side is not None:
                role = next(role for role in roles if role.name == site.role)
                box = _probe_box(site, probe_side, role)
                port = replace(port, patches=((role.name, box),))
                ports[-1] = port
        holder = port_at.setdefault(port.patches, port.name)
        if holder != port.name:
            ports.pop()
        labels_at.setdefault(holder, []).append(site.name)
    if len(labels_at) < 2:
        raise _StaysJoined("coincident_labels" if labels_at else "unplaced_label")
    pins = tuple(
        SplitPin(labels[0] if tied else ",".join(labels), tuple(labels), terminal)
        for terminal, labels in labels_at.items()
    )
    return pins, pointed


def _point_graph_refusal(graph: Mapping[str, Any]) -> str | None:
    from .extract_resistance_network import _legacy_fallback_reason

    if (
        graph["status"] != "ok"
        or graph.get("resistance_source_reason") == "terminal_mismatch"
    ):
        return _legacy_fallback_reason(graph) or "pair_resistance_unavailable"
    if any(d["code"] == "spreading_mesh_reduced" for d in graph["diagnostics"]):
        return "spreading_mesh_reduced"
    return None


def _point_pair_reason(
    graph: Mapping[str, Any], probe: Mapping[str, Any]
) -> str | None:
    from .extract_resistance_network import _pair_matrix_unavailable

    terminals = graph["terminals"]
    if terminals != probe["terminals"]:
        return "terminal_mismatch"
    point_pairs = graph["pair_resistance_ohm"]
    probe_pairs = probe["pair_resistance_ohm"]
    if _pair_matrix_unavailable(point_pairs) or _pair_matrix_unavailable(probe_pairs):
        return "pair_resistance_unavailable"
    for i, j in combinations(range(len(terminals)), 2):
        point, reference = point_pairs[i][j], probe_pairs[i][j]
        if abs(point - reference) > POINT_TOLERANCE * reference:
            return "point_label_spreading"
    return None


def _point_reason(
    build: Callable[..., tuple[dict[str, Any], list[PortOwner]]],
    candidate: tuple[dict[str, Any], list[PortOwner]],
    sites: Iterable[PinSite],
    dbu: float,
    tied: bool,
) -> str | None:
    """Check all terminal paths against a finite probe on a finer mesh."""
    graph, owners = candidate
    if reason := _point_graph_refusal(graph):
        return reason
    side = round(POINT_PROBE_UM / dbu)
    if side <= 2:
        return "point_probe_unavailable"
    pitch = max(1, side // 4)

    def widen(ports: list[PortInput], roles: list[RoleInput]) -> None:
        _place_pins(ports, roles, sites, dbu, tied, side)
        for index, role in enumerate(roles):
            patches = (
                box for port in ports for name, box in port.patches if name == role.name
            )
            x, y = reference_mesh_cuts(
                role.polygons, patches, (role.extra_cut_x, role.extra_cut_y), pitch
            )
            roles[index] = replace(role, extra_cut_x=x, extra_cut_y=y)

    probe, probe_owners = build(add_pins=widen)
    if reason := _point_graph_refusal(probe):
        return reason
    if set(owners) != set(probe_owners):
        return "terminal_mismatch"
    return _point_pair_reason(graph, probe)


def split_pin_names(entries: Iterable[Mapping[str, Any]]) -> set[str]:
    """Every pin name a split may write, so no internal node is minted under
    one of them first."""
    return {
        pin.name
        for entry in entries
        if "_split_pins" in entry
        for pin in entry["_split_pins"].pins
    }


def split_pin_plan(
    entry: dict[str, Any], terminal_refs: list[Any]
) -> tuple[ReducedNetwork | None, TerminalMapping | None]:
    """The reduced network with one node per pin, or ``(None, None)`` for a
    net without one. On success the solved graph with the pin ports becomes
    the net's ``resistance_graph``; a refusal leaves ``entry`` as it was."""
    from .extract_resistance_network import (
        _legacy_fallback_reason,
        _reduce_mapped_network,
    )

    split: SplitPins | None = entry.get("_split_pins")
    if split is None or split.graph is None:
        return None, None
    graph = split.graph
    # A solved graph can still disown a card terminal (a MiM plate that did not
    # attach, #10577). The mapping below would place it by distance.
    reason = graph.get("resistance_source_reason")
    if graph["status"] != "ok" or reason == "terminal_mismatch":
        split.reason = _legacy_fallback_reason(graph)
        return None, None
    network = None
    mapping, split.reason = _map_extracted_terminals(
        graph["terminals"],
        terminal_refs,
        split.owners,
        len(split.pins),
        max_pins=len(split.pins),
    )
    if mapping is not None:
        pairs = graph["pair_resistance_ohm"]
        if split.pointed and any(
            len(distinct_ports(pairs, (group,))) > 1
            for group in mapping.connected_groups
        ):
            # Reduction shorts each card's ports together. The verified pair
            # resistances only apply if it adds no new conducting paths.
            split.reason = "point_probe_unavailable"
            return None, None
        hub, *others = (graph["terminals"].index(pin.terminal) for pin in split.pins)
        mapping = replace(
            mapping,
            pin_index=hub,
            other_pins=tuple(others),
            pin_names=tuple(pin.name for pin in split.pins),
        )
        network, split.reason = _reduce_mapped_network(pairs, mapping)
    if network is None:
        return None, None
    entry["resistance_graph"] = graph
    split.written = True
    return network, mapping


def _split_tie(tie: Mapping[str, Any], split: SplitPins) -> list[dict[str, Any]]:
    """What is left of ``tie``: labels at one position stay tied to that pin,
    and names without a position stay tied to the first pin."""
    placed = {label for pin in split.pins for label in pin.labels}
    unplaced = [n for n in (tie["pin"], *tie["tied_pins"]) if n not in placed]
    left = []
    for pin in split.pins:
        names = [*pin.labels[1:], *(unplaced if pin is split.pins[0] else ())]
        if names:
            left.append({"net": tie["net"], "pin": pin.name, "tied_pins": names})
    return left


def retie_split_pins(
    parasitic_nets: tuple[list[dict[str, Any]], Any, Any] | None,
    pin_renames: Mapping[str, Any] | None,
    warnings: list[str],
) -> None:
    """Replace the ties of every net written with separate pins, in place, and
    correct the finding that announced them. A no-op for every other run."""
    ties = (pin_renames or {}).get("ties")
    if not ties or parasitic_nets is None or pin_renames is None:
        return
    split_at = {
        label: entry["_split_pins"]
        for entry in parasitic_nets[0]
        if "_split_pins" in entry and entry["_split_pins"].written
        for label in entry["_split_pins"].labels
    }
    kept: list[dict[str, Any]] = []
    for tie in ties:
        split = split_at.get(tie["pin"])
        if split is None:
            kept.append(tie)
            continue
        kept.extend(_split_tie(tie, split))
        message = (
            f"promoted pin net '{tie['net']}' carries 2+ declared pin names "
            f"({', '.join(split.labels)}) -- written as separate `.SUBCKT` ports "
            f"({', '.join(pin.name for pin in split.pins)}) with the extracted "
            "route resistance between them instead of a zero-ohm tie -- issue "
            "#10720"
        )
        for finding in pin_renames["findings"]:
            if finding["net"] == tie["net"] and finding["message"] in warnings:
                warnings[warnings.index(finding["message"])] = message
                finding["message"] = message
    ties[:] = kept
