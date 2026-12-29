"""Pin-only masters for hierarchical FinFET extraction.

Replace just the selected layout definitions with their port conductors before
device recognition. KLayout then traces the actual parent wires to each port in
the native hierarchy, including array elements and rotated placements.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import klayout.db as kdb

from .extract_abstract import (
    _bus_bit_alias_key,
    _lef_port_access_points,
    _polygon_interior_point,
    _resolve_abstract_cell_pins,
)
from .extract_abstract_pin_source import FileLabels
from .extract_spef import ExtractError

if TYPE_CHECKING:
    from .decks.finfet import FinFETExtractionDeck

LefMacros = dict[str, tuple[str, dict[str, list[dict[str, Any]]]]]
Layer = tuple[int, int]


@dataclass
class AbstractMaster:
    name: str
    pins: list[str]
    report: dict[str, Any]

    def complete_interface(self, netlist: kdb.Netlist) -> None:
        """Expose even a port to which no instance has any external wiring."""
        circuit = netlist.circuit_by_name(self.name)
        for name in self.pins:
            net = circuit.net_by_name(name)
            if net is None:
                # A short within the footprint, for example, gives the cluster
                # a joined name instead of two independent pin conductors.
                raise ExtractError(
                    f"--abstract-cells: '{self.name}' pin '{name}' does not "
                    "resolve to a distinct conductor in the macro"
                )
            if not net.pin_count():
                circuit.connect_pin(circuit.create_pin(name), net)
        circuit.dont_purge = True


def _drawn_conductors(
    cell: kdb.Cell, deck: FinFETExtractionDeck
) -> dict[Layer, kdb.Region]:
    """The macro's drawn conductors, cut the way the deck's connectivity cuts
    them: gate cuts split gate lines and resistor bodies split their metal."""

    def read(ld: Layer) -> kdb.Region:
        return kdb.Region(cell.begin_shapes_rec(cell.layout().layer(*ld)))

    layers = (deck.poly, deck.nwell, deck.lig, deck.lisd, deck.contact)
    drawn = {ld: read(ld) for ld in (*layers, *deck.metals, *deck.vias)}
    if deck.gate_cut is not None:
        drawn[deck.poly] -= read(deck.gate_cut)
    for resistor in deck.resistors:
        body = drawn[resistor.body] & read(resistor.marker)
        for ld in resistor.requires:
            body &= read(ld)
        for ld in resistor.excludes:
            body -= read(ld)
        drawn[resistor.body] -= body
    return {ld: region.merged() for ld, region in drawn.items()}


def _conductor_links(deck: FinFETExtractionDeck) -> dict[Layer, set[Layer]]:
    """Which drawn conductors a net continues between, within one layer or
    across two. Diffusion is not traced: a routed pin does not run through it."""
    pairs = [
        (deck.poly, deck.lig),
        (deck.lig, deck.contact),
        (deck.lisd, deck.contact),
        (deck.contact, deck.metals[0]),
    ]
    if deck.lig_lisd_connected:
        pairs.append((deck.lig, deck.lisd))
    for below, via, above in zip(deck.metals, deck.vias, deck.metals[1:], strict=False):
        pairs += [(below, via), (via, above)]
    links: dict[Layer, set[Layer]] = {}
    for a, b in pairs:
        links.setdefault(a, set()).add(b)
        links.setdefault(b, set()).add(a)
    return links


def _connected_conductors(
    drawn: Mapping[Layer, kdb.Region],
    links: Mapping[Layer, set[Layer]],
    seeds: Mapping[Layer, kdb.Region],
) -> dict[Layer, kdb.Region]:
    """Everything electrically joined to one pin's access shapes. A parent wire
    may land on any of it, so all of it belongs to the pin."""
    remaining = dict(drawn)
    frontier = []
    for layer, seed in seeds.items():
        frontier.append((layer, seed + remaining[layer].interacting(seed)))
        remaining[layer] = remaining[layer].not_interacting(seed)
    reached: dict[Layer, kdb.Region] = {}
    while frontier:
        layer, region = frontier.pop()
        reached.setdefault(layer, kdb.Region()).insert(region)
        for other in links.get(layer, ()):
            hits = remaining[other].interacting(region)
            if not hits.is_empty():
                remaining[other] = remaining[other].not_interacting(region)
                frontier.append((other, hits))
    return reached


def _lef_pad(box: dict[str, Any], dbu: float) -> kdb.Polygon:
    coords = box.get("polygon_um")
    if coords is None:
        return kdb.Polygon(kdb.DBox(*box["bbox_um"]).to_itype(dbu))
    return kdb.DPolygon(
        [kdb.DPoint(x, y) for x, y in zip(coords[::2], coords[1::2], strict=True)]
    ).to_itype(dbu)


def _replace_master(
    cell: kdb.Cell,
    deck: FinFETExtractionDeck,
    lef_macros: LefMacros,
    file_labels: FileLabels | None,
    count: int,
) -> AbstractMaster:
    layout = cell.layout()
    lef_roles = {f"m{i + 1}": f"metal{i}" for i in range(len(deck.metals))}
    pins, source, lef_path, warnings, merged = _resolve_abstract_cell_pins(
        layout,
        cell,
        deck,
        lef_macros,
        lef_layer_roles=lef_roles,
        from_file=(file_labels or {}).get(cell.cell_index()),
    )
    if not pins or warnings:
        raise ExtractError(
            f"--abstract-cells: pins could not be resolved for '{cell.name}'"
            + (
                f": {' '.join(warnings)}"
                if warnings
                else " from in-cell labels or --abstract-cell-lef"
            )
        )

    layers = {
        "poly": (deck.poly, deck.poly_label),
        "nwell": (deck.nwell, deck.well_label),
        **{
            f"metal{i}": pair
            for i, pair in enumerate(zip(deck.metals, deck.metal_labels, strict=False))
        },
    }
    drawn = _drawn_conductors(cell, deck)
    links = _conductor_links(deck)
    declared = {
        _bus_bit_alias_key(name): boxes
        for name, boxes in lef_macros.get(cell.name, ("", {}))[1].items()
    }
    geometry: dict[Layer, kdb.Region] = {}
    labels: list[tuple[int, kdb.Text]] = []
    for pin, points in pins:
        # A pin is every access either source names: its in-cell labels and
        # its LEF ports. LEF-resolved points are port centres, not labels.
        boxes = declared.get(_bus_bit_alias_key(pin), [])
        labelled = [] if source == "lef_abstract" or pin in merged else points
        ports = _lef_port_access_points(boxes, layout.dbu, lef_roles)
        accesses: list[tuple[kdb.Point, str | None, dict[str, Any] | None]] = [
            (point, role, None) for point, role in labelled
        ]
        accesses += [(at, on, box) for (at, on), box in zip(ports, boxes, strict=True)]
        seeds: dict[Layer, kdb.Region] = {}
        for point, role, box in accesses:
            conductor, label_layer = layers.get(role or "", (None, None))
            if conductor is None or label_layer is None:
                source_layer = box["layer"] if box else role
                raise ExtractError(
                    f"--abstract-cells: pin '{cell.name}.{pin}' uses unsupported "
                    f"port layer '{source_layer}' on the deck"
                )
            if box is None:
                text = kdb.Text("", kdb.Trans(point.x, point.y))
                pad = drawn[conductor].interacting(kdb.Texts(text))
            else:
                polygon = _lef_pad(box, layout.dbu)
                pad = kdb.Region(polygon)
                point = _polygon_interior_point(polygon)
            if pad.is_empty():
                raise ExtractError(
                    f"--abstract-cells: pin '{cell.name}.{pin}' has no "
                    f"conductor at {point} on {role}"
                )
            seeds.setdefault(conductor, kdb.Region()).insert(pad)
            labels.append(
                (layout.layer(*label_layer), kdb.Text(pin, kdb.Trans(point.x, point.y)))
            )
        for ld, region in _connected_conductors(drawn, links, seeds).items():
            geometry.setdefault(ld, kdb.Region()).insert(region)

    # Changing a referenced child definition would also erase its other
    # placements. Discard only this master's references to its children.
    cell.clear_insts()
    cell.clear_shapes()
    for ld, region in geometry.items():
        cell.shapes(layout.layer(*ld)).insert(region.merged())
    for layer, label in labels:
        cell.shapes(layer).insert(label)
    return AbstractMaster(
        cell.name,
        [name for name, _ in pins],
        {
            "cell": cell.name,
            "instance_count": count,
            "pin_count": len(pins),
            "resolution_source": source,
            "lef_path": lef_path,
        },
    )


def prepare_masters(
    layout: kdb.Layout,
    deck: FinFETExtractionDeck,
    options: Mapping[str, Any],
) -> list[AbstractMaster]:
    counts = Counter(index for index, _ in options.get("abstract_instances") or ())
    lef_macros = options.get("lef_macros") or {}
    file_labels = options.get("abstract_cell_file_labels")
    # An outer master may label geometry drawn by a child that is also a
    # selected master elsewhere. Read the parent before changing the child.
    parents_first = sorted(
        counts, key=lambda i: layout.cell(i).hierarchy_levels(), reverse=True
    )
    masters = [
        _replace_master(layout.cell(i), deck, lef_macros, file_labels, counts[i])
        for i in parents_first
    ]
    return sorted(masters, key=lambda master: master.name)


def connect_masters(
    l2n: kdb.LayoutToNetlist, masters: Sequence[AbstractMaster]
) -> None:
    """Join multiple access shapes of one logical port only inside its master."""
    if masters:
        l2n.include_floating_subcircuits = True
    for master in masters:
        literal_name = re.sub(r"([\\*?\[\]])", r"\\\1", master.name)
        l2n.join_net_names(literal_name, "*")
