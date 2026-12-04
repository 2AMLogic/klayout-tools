"""Back-annotate flat detailed routing into a placed analog GDS hierarchy."""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

import klayout.db as kdb

from ._layout import load_layout, resolve_top_cell
from .decks import ExtractionDeck, get_extraction_deck
from .def_backannotation_graph import Geometry, InstancePath, Layer, Piece, RouteGraph
from .def_backannotation_vias import declared_vias
from .extract_spef_def import DefNetConnections, def_net_instance_pins
from .lef_header import read_lef_header
from .place_and_route_gds_merge import read_routed_def

PointSpec = tuple[Layer, int, int]
Ports = Mapping[tuple[InstancePath, str], tuple[str, Layer, int, int]]


@dataclass
class Occurrence:
    cell: kdb.Cell
    transform: kdb.ICplxTrans
    geometry: dict[Layer, kdb.Region] = field(
        default_factory=lambda: defaultdict(kdb.Region)
    )
    labels: set[tuple[Layer, str, int, int]] = field(default_factory=set)


def _hierarchy(top: kdb.Cell) -> dict[InstancePath, Occurrence]:
    tree: dict[InstancePath, Occurrence] = {}

    def visit(path: InstancePath, cell: kdb.Cell, trans: kdb.ICplxTrans) -> None:
        tree[path] = Occurrence(cell, trans)
        children = [
            (ref.property(1) or ref.cell.name, ref.cell, placement)
            for ref in cell.each_inst()
            for placement in ref.cell_inst.each_cplx_trans()
        ]
        counts = Counter(name for name, _, _ in children)
        for index, (name, child, placement) in enumerate(children):
            key = str(name) if counts[name] == 1 else index
            visit((*path, key), child, trans * placement)

    visit((), top, kdb.ICplxTrans())
    return tree


def _polygons(
    layout: kdb.Layout, cell: kdb.Cell, layers: Sequence[Layer]
) -> Iterator[tuple[Layer, kdb.Shape]]:
    for layer in layers:
        index = layout.find_layer(*layer)
        if index is not None:
            for shape in cell.shapes(index).each():
                if (
                    shape.is_polygon()
                    or shape.is_box()
                    or shape.is_path()
                    or shape.is_simple_polygon()
                ):
                    yield layer, shape


def _rescale(poly: kdb.Polygon, scale: Fraction) -> kdb.Polygon:
    if scale == 1:
        return poly
    contours = [
        poly.each_point_hull(),
        *(poly.each_point_hole(h) for h in range(poly.holes())),
    ]
    if any(
        p.x % scale.denominator or p.y % scale.denominator
        for ring in contours
        for p in ring
    ):
        raise ValueError("DEF route is off the source GDS database grid")
    return poly.transformed(kdb.ICplxTrans(float(scale)))


def _add_routes(
    raw: Geometry,
    routed: kdb.Layout,
    top: kdb.Cell,
    dbu: float,
    layers: Sequence[Layer],
    vias: Iterable[tuple[str, kdb.ICplxTrans, str]],
) -> None:
    scale = Fraction(str(routed.dbu)) / Fraction(str(dbu))
    pairs = [(info.layer, info.datatype) for info in routed.layer_infos()]

    def add(
        cell: kdb.Cell, trans: kdb.ICplxTrans, via: int | None, via_net: str | None
    ) -> None:
        for layer, shape in _polygons(routed, cell, pairs):
            name = via_net if via is not None else shape.property(1)
            if name is None:
                continue  # e.g. the DIEAREA outline
            if layer not in layers:
                raise ValueError(
                    f"DEF route on {layer} in {cell.name} is outside the deck"
                )
            raw.add(
                Piece(
                    layer,
                    _rescale(shape.polygon.transformed(trans), scale),
                    net=name,
                    via=via,
                )
            )

    add(top, kdb.ICplxTrans(), None, None)
    for via, (master, trans, net) in enumerate(vias):
        add(routed.cell(master), trans, via, net)


def _source_pin(
    graph: RouteGraph,
    path: InstancePath,
    trans: kdb.ICplxTrans,
    spec: PointSpec,
    net: str,
) -> list[int]:
    layer, x, y = spec
    hits = [
        i
        for i in graph.at(layer, trans * kdb.Point(x, y))
        if (p := graph.pieces[i].owner) is not None and p[: len(path)] == path
    ]
    if not hits:
        raise ValueError(f"net {net!r}: no source pin conductor at {spec} in {path}")
    return hits


@dataclass
class Anchor:
    # Ancestors down to and including owner need this connection.
    owner: InstancePath
    hits: list[int]


def _label_point(occ: Occurrence, pin: str, deck: ExtractionDeck) -> PointSpec:
    points = set()
    for metal, label in zip(deck.metals, deck.metal_labels, strict=False):
        index = occ.cell.layout().find_layer(*label) if label else None
        if index is None:
            continue
        for text in kdb.Texts(occ.cell.shapes(index)).each():
            if text.string == pin:
                points.add((metal, text.x, text.y))
    if len(points) != 1:
        raise ValueError(f"bind pin {pin!r} on {occ.cell.name!r} with pin_points")
    return points.pop()


def _component_pins(top: kdb.Cell, lefs: Sequence[str | Path]) -> dict[str, list[str]]:
    """Expand DEF wildcard supply terminals from the placed components' LEFs."""
    macros = {
        m["name"]: m["pins"]
        for lef in lefs
        for m in read_lef_header(str(lef))["macros"]
    }
    names: dict[str, list[str]] = defaultdict(list)
    for ref in top.each_inst():
        name = ref.property(1)
        if name is not None:
            if ref.cell.name not in macros:
                raise ValueError(
                    f"missing LEF pin declarations for wildcard component {name!r}"
                )
            for pin in macros[ref.cell.name]:
                names[pin["name"]].append(name)
    return names


def _pin_anchors(
    graph: RouteGraph,
    refs: DefNetConnections,
    tree: dict[InstancePath, Occurrence],
    instances: Mapping[str, InstancePath],
    points: Mapping[tuple[str, str], PointSpec],
    deck: ExtractionDeck,
    wildcards: dict[str, list[str]],
) -> dict[str, list[Anchor]]:
    anchors: dict[str, list[Anchor]] = defaultdict(list)
    by_name: dict[str, list[InstancePath]] = defaultdict(list)
    for path in tree:
        if path:
            by_name[str(path[-1])].append(path)
    for net, pins in refs.items():
        for inst, pin in pins:
            names = wildcards.get(pin, []) if inst == "*" else [inst]
            if not names:
                raise ValueError(
                    f"net {net!r}: no LEF component has wildcard pin {pin!r}"
                )
            for name in names:
                paths = [instances[name]] if name in instances else by_name[name]
                if len(paths) != 1 or not paths[0] or paths[0] not in tree:
                    raise ValueError(
                        f"net {net!r}: bind DEF instance {name!r} to a source path"
                    )
                path = paths[0]
                occ = tree[path]
                point = points.get((name, pin)) or _label_point(occ, pin, deck)
                hits = _source_pin(graph, path, occ.transform, point, net)
                anchors[net].append(Anchor(path[:-1], hits))
    return anchors


def _port_anchors(
    graph: RouteGraph,
    ports: Ports,
    tree: dict[InstancePath, Occurrence],
    deck: ExtractionDeck,
    anchors: dict[str, list[Anchor]],
    refs: DefNetConnections,
) -> None:
    labels = dict(zip(deck.metals, deck.metal_labels, strict=False))
    for net, pins in refs.port_pins.items():
        for pin in pins:
            if ((), pin) not in ports or ports[(), pin][0] != net:
                raise ValueError(
                    f"net {net!r}: bind the DEF port {pin!r} in the source top"
                )
    for (path, name), (net, layer, x, y) in ports.items():
        occurrence = tree[path]
        hits = [
            i
            for i in graph.at(layer, occurrence.transform * kdb.Point(x, y))
            if (p := graph.pieces[i].owner) is None or p[: len(path)] == path
        ]
        label_layer = labels.get(layer)
        if not hits or label_layer is None:
            raise ValueError(
                f"net {net!r}: no port conductor or label layer for {name!r} in {path}"
            )
        anchors[net].append(Anchor(path, hits))
        occurrence.labels.add((label_layer, name, x, y))


def _check_nets(graph: RouteGraph, anchors: dict[str, list[Anchor]]) -> None:
    """A name must identify one physical island; an island may have one name."""
    required = {i: p.net for i, p in enumerate(graph.pieces) if p.net is not None}
    for net, terminals in anchors.items():
        for terminal in terminals:
            i = terminal.hits[0]
            if required.setdefault(i, net) != net:
                raise ValueError(f"net {net!r} is shorted to {required[i]!r}")
    _check_islands(graph, required)


def _check_islands(graph: RouteGraph, required: dict[int, str]) -> None:
    visited: dict[int, str] = {}
    nets = set()
    for start, net in required.items():
        if start in visited:
            if visited[start] != net:
                raise ValueError(f"net {net!r} is shorted to {visited[start]!r}")
            continue
        if net in nets:
            raise ValueError(f"net {net!r} is physically open")
        nets.add(net)
        queue = [start]
        visited[start] = net
        while queue:
            for j in graph.edges[queue.pop()]:
                if j not in visited:
                    visited[j] = net
                    queue.append(j)


def _own(occ: Occurrence, graph: RouteGraph, selected: set[int]) -> None:
    if selected and occ.transform.is_complex():
        raise ValueError(
            f"unsupported route transform for {occ.cell.name}: {occ.transform}"
        )
    inverse = occ.transform.inverted()
    for i in selected:
        piece = graph.pieces[i]
        occ.geometry[piece.layer].insert(piece.polygon.transformed(inverse))


def _assign(
    graph: RouteGraph,
    anchors: dict[str, list[Anchor]],
    tree: dict[InstancePath, Occurrence],
) -> None:
    owned: set[int] = set()
    for net, terminals in anchors.items():
        groups: dict[InstancePath, list[list[int]]] = defaultdict(list)
        for anchor in terminals:
            for depth in range(1, len(anchor.owner) + 1):
                groups[anchor.owner[:depth]].append(anchor.hits)
        inherited: dict[InstancePath, set[int]] = defaultdict(set)
        for path in sorted(groups, key=len, reverse=True):
            selected = graph.trace(path, net, groups[path])
            _own(tree[path], graph, selected - inherited[path])
            inherited[path[:-1]].update(inherited[path] | selected)
        owned.update(inherited[()])
    remaining = {i for i, p in enumerate(graph.pieces) if p.owner is None} - owned
    _own(tree[()], graph, remaining)


def _write_masters(tree: dict[InstancePath, Occurrence], layout: kdb.Layout) -> None:
    seen: dict[str, InstancePath] = {}
    for path, occ in tree.items():
        if occ.cell.is_proxy() and (occ.geometry or occ.labels):
            raise ValueError(
                f"cannot add routing or ports to PCell or library cell "
                f"{occ.cell.name!r} at {path}: KLayout regenerates its contents"
            )
        first = seen.setdefault(occ.cell.name, path)
        other = tree[first]
        if first != path and (
            occ.labels != other.labels
            or any(
                not (occ.geometry[layer] ^ other.geometry[layer]).is_empty()
                for layer in occ.geometry.keys() | other.geometry.keys()
            )
        ):
            raise ValueError(
                f"incompatible routing or ports for {occ.cell.name!r} "
                f"at {first} and {path}"
            )
    for path in seen.values():
        occ = tree[path]
        for layer, shapes in occ.geometry.items():
            occ.cell.shapes(layout.layer(*layer)).insert(shapes.merged())
        for layer, name, x, y in sorted(occ.labels):
            occ.cell.shapes(layout.layer(*layer)).insert(kdb.Text(name, x, y))


def _route_lefs(def_path: Path, lefs: Sequence[str | Path]) -> list[str]:
    lef_paths = [str(Path(p).resolve()) for p in lefs]
    # KLayout also loads LEFs beside the DEF. Isolated records live in a
    # temporary directory and must see the same technology.
    patterns = os.environ.get(
        "KLAYOUT_LEF_FORMAT", "*.lef *.LEF *.lef.gz *.LEF.gz"
    ).split()
    for p in sorted(def_path.parent.iterdir()):
        if (
            any(p.match(pattern) for pattern in patterns)
            and p.is_file()
            and str(p) not in lef_paths
        ):
            lef_paths.append(str(p))
    return lef_paths


def backannotate_def(
    *,
    source_gds: str | Path,
    routed_def: str | Path,
    lefs: Sequence[str | Path],
    layer_map: str | Path,
    output_gds: str | Path,
    deck: str,
    instances: Mapping[str, InstancePath] | None = None,
    pin_points: Mapping[tuple[str, str], PointSpec] | None = None,
    ports: Ports,
    def_top: str | None = None,
) -> None:
    """Write routed GDS using the placed source hierarchy and local pin/port DBUs.

    See docs/cli/place-and-route.md for the instance path and terminal binding
    conventions. The first LEF supplies the technology database unit.
    """
    source, output = Path(source_gds), Path(output_gds)
    if any(
        output.resolve() == Path(p).resolve()
        or (output.exists() and output.samefile(p))
        for p in (source, routed_def, layer_map, *lefs)
    ):
        raise ValueError("output_gds must be separate from all inputs")
    if not lefs or not Path(layer_map).is_file():
        raise ValueError("technology LEF and physical layer map are required")
    layout = load_layout(str(source), ValueError)
    top = resolve_top_cell(layout, None, ValueError)
    tree = _hierarchy(top)
    tech = read_lef_header(str(lefs[0]))
    def_path = Path(routed_def).resolve()
    lef_paths = _route_lefs(def_path, lefs)

    def read(path: Path) -> kdb.Layout:
        routed, _ = read_routed_def(
            str(path),
            lef_paths,
            str(Path(layer_map).resolve()),
            tech["database_microns"],
            routes_only=True,
        )
        return routed

    routed = read(def_path)
    refs = def_net_instance_pins(str(def_path), include_special=True)
    if not refs.complete:
        raise ValueError("incomplete or malformed DEF NETS/SPECIALNETS")
    rules = get_extraction_deck(deck)
    layers = (*rules.metals, *rules.vias)
    raw = Geometry()
    route_top = resolve_top_cell(routed, def_top or top.name, ValueError)
    _add_routes(
        raw,
        routed,
        route_top,
        layout.dbu,
        layers,
        declared_vias(def_path, route_top, read),
    )
    for path, occ in tree.items():
        for layer, shape in _polygons(layout, occ.cell, layers):
            raw.add(Piece(layer, shape.polygon.transformed(occ.transform), path))
    taps: dict[Layer, list[kdb.Point]] = defaultdict(list)
    for (path, name), (_, layer, x, y) in ports.items():
        if path not in tree:
            raise ValueError(f"unknown source path {path} for port {name!r}")
        taps[layer].append(tree[path].transform * kdb.Point(x, y))
    graph = RouteGraph(raw, taps, rules.metals, rules.vias)
    wildcard = any(inst == "*" for pins in refs.values() for inst, _ in pins)
    wildcards = _component_pins(route_top, lefs) if wildcard else {}
    anchors = _pin_anchors(
        graph, refs, tree, instances or {}, pin_points or {}, rules, wildcards
    )
    _port_anchors(graph, ports, tree, rules, anchors, refs)
    _check_nets(graph, anchors)
    _assign(graph, anchors, tree)
    _write_masters(tree, layout)
    # Retain native PCell context and publish only a complete stream.
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    with TemporaryDirectory(dir=output.parent) as scratch:
        pending = Path(scratch) / output.name
        layout.write(str(pending), options)
        pending.replace(output)
