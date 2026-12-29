"""Route the nets of one completed complementary CMOS row on its M1/M2 grid.

:func:`route_row` takes the completed ``klt.cmos_row.geometry/1`` document
and returns ``klt.cmos_row.routing/1``: the wires and vias that join every
net's terminals inside the cell, on sky130 or gf180mcu.
:func:`routing_shapes` gives the routed rectangles as geometry shapes and
:func:`routed_layout` writes the completed row with its routing as a
``klayout.db`` layout for DRC and extraction. It is a library call: no CLI
verb and no DRC run. The handoffs are specified in
docs/design/cmos-row-contract.md; the grid and the rules are
:mod:`klayout_tools.cmos_row_grid` and :mod:`klayout_tools.cmos_row_rules`.

Model
-----
* **Grid.** Nets route one at a time, each on the grid its own handoff
  gives: the legal M1/M2 nodes, wire edges and via edges for that net, with
  every wire, pad and cut already drawn for another net fed back as an
  obstacle. The first order is lexical; a net that order cannot route goes
  to the front and the row routes again, until an order routes every net or
  the orders repeat.
* **Terminals.** A net's terminals are its distinct access boxes. One that
  no track node lies in is reached by a **stub**: one or two wires on the
  pad's own layer from a track node beside the pad to the pad's centre,
  bending where the track meets the pad's centre line. A bend costs an
  extra pitch, so the search takes a straight stub over a bent one and a
  grid wire over either. A stub is drawn as ordinary wires.
* **Own metal.** A shape of a net must either join the net's own metal on
  that layer or keep the spacing rule from it: DRC does not know nets, so
  two shapes of one net closer than the rule without touching are a notch
  or an isolation violation. The same test applies to the net's terminals
  and to the shapes the router itself draws.
* **Search.** The terminals of a net are joined by a tree over the grid:
  from the first terminal, repeated shortest paths reach the nearest
  terminal not yet joined. A wire costs its length and a via one pitch, so
  a detour shorter than a pitch is preferred to a via. Ties break by node
  index, so identical input gives the identical route.
* **Failure.** A net is ``unroutable`` when a terminal has no node and no
  legal stub, when the search over the whole grid joins no path to a
  terminal, or when a shape it drew breaks the spacing or minimum-area
  rule against its own net. The message names the net and the terminal.
  ``max_nodes`` bounds the node expansions of the whole route; a search
  that runs past it is ``search_limit``. No partial route is returned.
* **Checked.** Every merged same-net shape on each metal, routed metal
  together with the metal the geometry drew for that net, meets the rule's
  minimum area. Spacing to other nets and via legality hold by
  construction: each wire and via was checked against the union of the
  other nets' metal, and adjacent tracks clear each other by the pitch.
* **Not done here.** Boundary ports and off-grid port jogs (#11301), via
  arrays, and any routing outside the cell box.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypedDict

from .cmos_row import RowError
from .cmos_row_clearance import Box as _Box
from .cmos_row_clearance import facing_gaps, union_area
from .cmos_row_frame import Shape
from .cmos_row_geometry import GEOMETRY, row_layout
from .cmos_row_grid import (
    RowGridModel,
    _Access,
    _inside,
    _square,
    _strip,
    build_row_grid,
    row_grid_model,
)
from .cmos_row_rules import ROW_RULE_FAMILIES
from .decks import get_layer_names

if TYPE_CHECKING:
    import klayout.db as kdb

SCHEMA_VERSION = "klt.cmos_row.routing/1"
DEFAULT_MAX_NODES = 100_000
_METALS = ("m1", "m2")
_Point = tuple[str, int, int]


class Wire(TypedDict):
    """A straight wire between two points on one metal, ``width_dbu`` wide."""

    net: str
    layer: str
    start_dbu: list[int]
    end_dbu: list[int]
    width_dbu: int


class Via(TypedDict):
    """One cut and the landing pads the two metals give it."""

    net: str
    lower_layer: str
    cut_layer: str
    upper_layer: str
    cut_box_dbu: list[int]
    lower_box_dbu: list[int]
    upper_box_dbu: list[int]


class Port(TypedDict):
    """An achieved boundary port; this stage places none."""

    name: str
    layer: str
    edge: str
    x_dbu: int
    y_dbu: int


class RowRouting(TypedDict):
    """The ``klt.cmos_row.routing/1`` document."""

    schema_version: Literal["klt.cmos_row.routing/1"]
    wires: list[Wire]
    vias: list[Via]
    ports: list[Port]


@dataclass(frozen=True)
class _Terminal:
    """One distinct access box of the net being routed."""

    label: str
    role: str
    nodes: frozenset[int]


@dataclass(frozen=True)
class _Stub:
    """A wire path from a track node to a pad's centre, through a bend or not."""

    node: int
    bend: _Point | None
    cost: int


@dataclass
class _Graph:
    """The net's grid, a vertex per pad and bend, and every edge. ``stubs``
    names the edges that reach a pad."""

    points: dict[int, _Point]
    edges: dict[int, list[tuple[int, int]]]
    stubs: set[tuple[int, int]]


class _Failure(Exception):
    """A net the current net order could not route, with the evidence and
    the edges the nets before it drew."""

    def __init__(self, net: str, message: str, used: Mapping[str, list] = {}):
        super().__init__(message)
        self.net = net
        self.message = message
        self.used = used


_EdgeKey = tuple[_Point, _Point]
_History = dict[tuple[str, _EdgeKey], int]


def _key(points: Mapping[int, _Point], a: int, b: int) -> _EdgeKey:
    first, second = points[a], points[b]
    return (first, second) if first <= second else (second, first)


class _Budget:
    """Counts node expansions against ``max_nodes``."""

    def __init__(self, max_nodes: int):
        self.max_nodes = max_nodes
        self.left = max_nodes

    def consume(self, net: str) -> None:
        if not self.left:
            raise RowError(
                "search_limit",
                f"Search limit {self.max_nodes} reached while routing net "
                f"{net!r}; raise max_nodes",
            )
        self.left -= 1


def _handoff(geometry: object) -> tuple[str, float, list[int], list, list]:
    """The geometry document's routing inputs, or ``invalid_geometry``."""
    access = obstacles = None
    if isinstance(geometry, Mapping):
        access, obstacles = geometry.get("access"), geometry.get("obstacles")
    if (
        not isinstance(geometry, Mapping)
        or geometry.get("schema_version") != GEOMETRY
        or not isinstance(geometry.get("pdk"), str)
        or "dbu_um" not in geometry
        or "bounds_dbu" not in geometry
        or not isinstance(access, Sequence)
        or isinstance(access, (str, bytes))
        or not isinstance(obstacles, Sequence)
        or isinstance(obstacles, (str, bytes))
    ):
        raise RowError("invalid_geometry", f"Expected a {GEOMETRY} document")
    return (
        geometry["pdk"],
        geometry["dbu_um"],
        geometry["bounds_dbu"],
        list(access),
        list(obstacles),
    )


def _label(entry: Mapping) -> str:
    """The terminal an access entry names."""
    where = (
        f"the {entry['role']} terminal"
        if "role" in entry
        else (
            f"the {entry['device_id']}.{entry.get('terminal')} terminal"
            if "device_id" in entry
            else "the terminal"
        )
    )
    return f"{where} at {list(entry['box_dbu'])}"


def _touching(a: _Box, b: _Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _apart(a: _Box, b: _Box, gap: int) -> bool:
    """Required edge-to-edge clearance on at least one axis."""
    return (
        a[2] + gap <= b[0]
        or b[2] + gap <= a[0]
        or a[3] + gap <= b[1]
        or b[3] + gap <= a[1]
    )


def _components(boxes: Iterable[_Box]) -> list[list[_Box]]:
    """Groups of boxes that overlap or touch, in order of their first box."""
    parts: list[list[_Box]] = []
    for box in boxes:
        hits = [
            i for i, part in enumerate(parts) if any(_touching(box, b) for b in part)
        ]
        if hits:
            merged = parts[hits[0]] + [box]
            for i in reversed(hits[1:]):
                merged += parts.pop(i)
            parts[hits[0]] = merged
        else:
            parts.append([box])
    return parts


def _length(a: _Point, b: _Point) -> int:
    return abs(a[1] - b[1]) + abs(a[2] - b[2])


def _wire_rect(a: _Point, b: _Point, width: int) -> _Box:
    """The rectangle of the straight wire between two points on one axis."""
    if a[2] == b[2]:
        return _strip(*sorted((a[1], b[1])), a[2], width, True)
    return _strip(*sorted((a[2], b[2])), a[1], width, False)


def _centre(entry: _Access) -> _Point:
    """The pad's centre on its layer."""
    return (
        entry.role,
        (entry.box[0] + entry.box[2]) // 2,
        (entry.box[1] + entry.box[3]) // 2,
    )


def _own_metal(
    model: RowGridModel,
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    net: str,
) -> dict[str, list[_Box]]:
    """The net's metal from the geometry on each routing layer, merged."""
    return {
        role: _components(
            tuple(entry["box_dbu"])
            for entry in (*access, *obstacles)
            if entry.get("layer") == model.names[role] and entry.get("net") == net
        )
        for role in _METALS
    }


def _stubs(
    model: RowGridModel, node_of: Mapping[_Point, int], entry: _Access
) -> list[_Stub]:
    """The legal wire paths from a track node beside ``entry``'s pad to the
    pad's centre.

    A path is one wire along a track through the pad's centre line, or two:
    along the pad's centre line itself to a track, then along that track
    to the node for at most one pitch. The pad's centre must be on the
    manufacturing grid. A node already inside the pad needs no stub.
    """
    role, cx, cy = _centre(entry)
    centre = (role, cx, cy)
    pitch, width = model.rules.pitch, model.rules.layers[role].width
    x0, y0, x1, y1 = entry.box
    metal = model.blocking.metals[role]

    def legal(a: _Point, b: _Point) -> bool:
        rect = _wire_rect(a, b, width)
        return _inside(rect, model.bounds) and metal.clears(rect, width)

    def protrudes(a: _Point, b: _Point) -> bool:
        """Whether the wire runs beside the pad rather than inside it."""
        rect = _wire_rect(a, b, width)
        inside = (
            (y0 <= rect[1] and rect[3] <= y1)
            if a[1] == b[1]
            else (x0 <= rect[0] and rect[2] <= x1)
        )
        return (
            not inside
            and _touching(rect, entry.box)
            and (
                rect[3] > y0 and rect[1] < y1
                if a[1] == b[1]
                else rect[2] > x0 and rect[0] < x1
            )
        )

    out: list[_Stub] = []
    for x in model.xs:
        for y in model.ys:
            if (x, y) == (cx, cy) or (x0 < x < x1 and y0 < y < y1):
                continue
            node = node_of.get((role, x, y))
            if node is None:
                continue
            point = (role, x, y)
            for bend in ((role, x, cy), (role, cx, y)):
                legs = [
                    leg for leg in ((centre, bend), (bend, point)) if leg[0] != leg[1]
                ]
                if not legs or not all(legal(*leg) for leg in legs):
                    continue
                straight = len(legs) == 1
                if not straight and _length(bend, point) > pitch:
                    continue
                cost = _length(centre, point) + (0 if straight else pitch)
                if any(protrudes(*leg) for leg in legs):
                    cost += pitch
                out.append(_Stub(node, None if straight else bend, cost))
                if straight:
                    break
    return out


def _landing(model: RowGridModel, entry: _Access) -> _Box | None:
    """The M2 landing pad of a via under ``entry``'s M1 pad centre, where
    the cut and both pads are legal and inside the cell; else None."""
    role, cx, cy = _centre(entry)
    if role != "m1":
        return None
    layers = model.rules.layers
    pads = {r: _square(cx, cy, layers[r].pad) for r in _METALS}
    if not all(_inside(pad, model.bounds) for pad in pads.values()):
        return None
    if not model.blocking.cut_clear(_square(cx, cy, model.rules.via)):
        return None
    if not all(
        model.blocking.metals[r].clears(pads[r], layers[r].pad) for r in _METALS
    ):
        return None
    return pads["m2"]


def _sites(model: RowGridModel) -> dict[str, list[_Box]]:
    """The M2 landing pads of every terminal of the row but the net being
    routed: the via sites those terminals will want under themselves."""
    sites: dict[str, list[_Box]] = {role: [] for role in _METALS}
    step = model.rules.grid_step
    for entry in model.entries:
        if entry.net == model.net or entry.role != "m1":
            continue
        centre = _centre(entry)
        if centre[1] % step or centre[2] % step:
            continue
        for role in _METALS:
            pad = _square(centre[1], centre[2], model.rules.layers[role].pad)
            if _inside(pad, model.bounds):
                sites[role].append(pad)
    return sites


def _graph(
    model: RowGridModel,
    grid: Mapping,
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    history: Mapping[tuple[str, _EdgeKey], int],
) -> tuple[_Graph, list[_Terminal]]:
    """The net's grid with, per terminal, a pad vertex reached by stubs on
    its own layer and by a via under the pad's centre with M2 stubs, and
    the terminals."""
    roles = {name: role for role, name in model.names.items()}
    points: dict[int, _Point] = {
        node["id"]: (roles[node["layer"]], node["x_dbu"], node["y_dbu"])
        for node in grid["nodes"]
    }
    edges: dict[int, list[tuple[int, int]]] = {index: [] for index in points}
    reaches: set[tuple[int, int]] = set()
    sites = _sites(model)

    def link(a: int, b: int, cost: int, reach: bool = False) -> None:
        """Join two vertices; a shape within the spacing rule of another
        net's via site costs a pitch more, so the search keeps off them."""
        for role, box in _edge_boxes(model, points, a, b):
            if role in sites and any(
                not _apart(box, site, model.rules.layers[role].space)
                for site in sites[role]
            ):
                cost += grid["pitch_dbu"]
                break
        cost += grid["pitch_dbu"] * history.get((model.net, _key(points, a, b)), 0)
        edges[a].append((b, cost))
        edges[b].append((a, cost))
        if reach:
            reaches.add((min(a, b), max(a, b)))

    def attach(vertex: int, role: str, box: _Box) -> bool:
        """Stub edges from ``vertex``, a pad centre on ``role`` covering
        ``box``, to the track nodes beside it; whether any exists."""
        stubs = _stubs(model, node_of, _Access(model.net or "", role, box))
        for stub in stubs:
            if stub.bend is None:
                link(vertex, stub.node, stub.cost, True)
                continue
            bend = len(points)
            points[bend] = stub.bend
            edges[bend] = []
            to_bend = _length(points[stub.node], stub.bend)
            link(stub.node, bend, to_bend, True)
            link(bend, vertex, stub.cost - to_bend, True)
        return bool(stubs)

    for edge in grid["wire_edges"]:
        link(edge["a"], edge["b"], _length(points[edge["a"]], points[edge["b"]]))
    for edge in grid["via_edges"]:
        link(edge["lower"], edge["upper"], grid["pitch_dbu"])
    node_of = {point: index for index, point in points.items()}

    terminals: dict[tuple[str, _Box], _Terminal] = {}
    pads: dict[tuple[str, _Box], int] = {}
    for entry, reached, raw in zip(model.entries, grid["access"], access, strict=True):
        if entry.net != model.net:
            continue
        key = (entry.role, entry.box)
        nodes = set(reached["nodes"])
        if key not in pads:
            centre = _centre(entry)
            pads[key] = pad = len(points)
            points[pad] = centre
            edges[pad] = []
            linked = attach(pad, entry.role, entry.box)
            landing = _landing(model, entry)
            if landing is not None:
                up = len(points)
                points[up] = ("m2", centre[1], centre[2])
                edges[up] = []
                link(pad, up, grid["pitch_dbu"], True)
                linked = attach(up, "m2", landing) or linked
            if linked:
                nodes.add(pad)
        else:
            nodes.add(pads[key])
        label = _label(raw)
        if key in terminals:
            terminals[key] = _Terminal(label, entry.role, terminals[key].nodes | nodes)
        else:
            terminals[key] = _Terminal(label, entry.role, frozenset(nodes))
    return _Graph(points, edges, reaches), list(terminals.values())


def _search(
    graph: _Graph,
    sources: Iterable[int],
    targets: frozenset[int],
    budget: _Budget,
    net: str,
) -> tuple[int | None, dict[int, int], int]:
    """The nearest target from the sources: its index, predecessors and the
    nodes expanded. Deterministic: equal costs expand the lower index first."""
    dist: dict[int, int] = dict.fromkeys(sources, 0)
    previous: dict[int, int] = {}
    queue = [(0, source) for source in dist]
    heapq.heapify(queue)
    done: set[int] = set()
    while queue:
        cost, node = heapq.heappop(queue)
        if node in done:
            continue
        done.add(node)
        budget.consume(net)
        if node in targets:
            return node, previous, len(done)
        for other, weight in graph.edges[node]:
            reach = cost + weight
            if other not in done and reach < dist.get(other, float("inf")):
                dist[other] = reach
                previous[other] = node
                heapq.heappush(queue, (reach, other))
    return None, previous, len(done)


def _edge_boxes(
    model: RowGridModel, points: Mapping[int, _Point], a: int, b: int
) -> list[tuple[str, _Box]]:
    """The rectangles one used edge draws, by routing layer role."""
    first, second = points[a], points[b]
    if first[0] == second[0]:
        return [
            (first[0], _wire_rect(first, second, model.rules.layers[first[0]].width))
        ]
    layers = model.rules.layers
    x, y = first[1:]
    return [
        ("m1", _square(x, y, layers["m1"].pad)),
        ("m2", _square(x, y, layers["m2"].pad)),
        ("via", _square(x, y, model.rules.via)),
    ]


def _path(previous: Mapping[int, int], hit: int, tree: set[int]) -> list[int]:
    """The nodes of a found path from ``hit`` back to the tree."""
    nodes = [hit]
    while nodes[-1] not in tree:
        nodes.append(previous[nodes[-1]])
    return nodes


def _culprits(
    model: RowGridModel,
    graph: _Graph,
    path: Mapping[tuple[int, int], list[tuple[str, _Box]]],
    metal: Mapping[str, list[_Box]],
) -> list[tuple[int, int]]:
    """The path's edges behind a spacing gap in ``metal``: a landing pad or
    a wire running along the side of the net's metal, which no joining wire
    can repair. A grid edge or via goes before a stub, since a stub is a
    terminal's own reach; a thin wire in the gap goes last."""
    found: list[tuple[int, int]] = []
    for role in _METALS:
        width = model.rules.layers[role].width
        for first, second in facing_gaps(metal[role], model.rules.layers[role].space):
            along = 1 if first[2] <= second[0] or second[2] <= first[0] else 0
            touching = set()
            thick = set()
            for edge, boxes in path.items():
                for layer, box in boxes:
                    if layer != role or not any(
                        box[0] < s[2]
                        and s[0] < box[2]
                        and box[1] < s[3]
                        and s[1] < box[3]
                        for s in (first, second)
                    ):
                        continue
                    touching.add(edge)
                    if (box[3] - box[1] if along else box[2] - box[0]) > width:
                        thick.add(edge)
            free = {e for e in thick if e not in graph.stubs} or thick
            found += free or {e for e in touching if e not in graph.stubs} or touching
    return sorted(set(found))


def _drop(graph: _Graph, a: int, b: int) -> None:
    graph.edges[a] = [e for e in graph.edges[a] if e[0] != b]
    graph.edges[b] = [e for e in graph.edges[b] if e[0] != a]


def _join(
    graph: _Graph,
    terminals: Sequence[_Terminal],
    budget: _Budget,
    net: str,
    model: RowGridModel,
    own: Mapping[str, list[list[_Box]]],
) -> dict[tuple[int, int], list[tuple[str, _Box]]]:
    """The edges of a tree over the graph that joins every terminal, with
    the rectangles each draws.

    One access point of the first terminal seeds the tree. A terminal's
    nodes are alternatives, not a connected set: each is reached through a
    drawn path or not at all. A path that leaves a spacing gap in the net's
    metal loses the edges behind it and is searched again, so the tree
    never holds two shapes of the net closer than the rule without
    joining.
    """
    for terminal in terminals:
        if not terminal.nodes:
            raise _Failure(
                net,
                f"no legal track node or stub reaches {terminal.label} on "
                f"{model.names[terminal.role]}",
            )
    tree = {min(terminals[0].nodes)}
    reached = {0}
    used: dict[tuple[int, int], list[tuple[str, _Box]]] = {}
    while len(reached) < len(terminals):
        targets = frozenset().union(
            *(t.nodes for i, t in enumerate(terminals) if i not in reached)
        )
        while True:
            hit, previous, searched = _search(graph, tree, targets, budget, net)
            if hit is None:
                missing = next(t for i, t in enumerate(terminals) if i not in reached)
                raise _Failure(
                    net,
                    f"no legal path on the grid joins {missing.label} to the rest of "
                    f"the net; the search expanded {searched} nodes",
                )
            nodes = _path(previous, hit, tree)
            path = {
                edge: _edge_boxes(model, graph.points, *edge)
                for edge in zip(nodes, nodes[1:], strict=False)
            }
            drawn = [b for boxes in used.values() for b in boxes]
            drawn += [b for boxes in path.values() for b in boxes]
            metal = {
                role: [b for part in own[role] for b in part]
                + [b for r, b in drawn if r == role]
                for role in _METALS
            }
            culprits = _culprits(model, graph, path, metal)
            if not culprits:
                break
            for a, b in culprits:
                _drop(graph, a, b)
        tree.update(nodes)
        used.update(path)
        reached |= {i for i, t in enumerate(terminals) if t.nodes & tree}
    return used


def _merge(intervals: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Intervals joined where they overlap or touch."""
    out: list[tuple[int, int]] = []
    for lo, hi in sorted(intervals):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(hi, out[-1][1]))
        else:
            out.append((lo, hi))
    return out


def _draw(
    model: RowGridModel,
    graph: _Graph,
    used: Mapping[tuple[int, int], list[tuple[str, _Box]]],
    net: str,
) -> tuple[list[Wire], list[Via], list[tuple[str, _Box]]]:
    """The used edges as merged wires and vias, and every rectangle drawn."""
    runs: dict[tuple[str, bool, int], list[tuple[int, int]]] = {}
    vias: list[Via] = []
    boxes: list[tuple[str, _Box]] = []
    for (a, b), drawn in sorted(used.items()):
        (role_a, xa, ya), (role_b, xb, yb) = graph.points[a], graph.points[b]
        boxes += drawn
        if role_a == role_b:
            horizontal = ya == yb
            fixed = ya if horizontal else xa
            lo, hi = sorted((xa, xb) if horizontal else (ya, yb))
            runs.setdefault((role_a, horizontal, fixed), []).append((lo, hi))
            continue
        lower, upper, cut = drawn
        vias.append(
            Via(
                net=net,
                lower_layer=model.names["m1"],
                cut_layer=model.names["via"],
                upper_layer=model.names["m2"],
                cut_box_dbu=list(cut[1]),
                lower_box_dbu=list(lower[1]),
                upper_box_dbu=list(upper[1]),
            )
        )
    wires: list[Wire] = []
    for role, horizontal, fixed in sorted(runs):
        width = model.rules.layers[role].width
        for lo, hi in _merge(runs[(role, horizontal, fixed)]):
            start, end = (
                ([lo, fixed], [hi, fixed]) if horizontal else ([fixed, lo], [fixed, hi])
            )
            wires.append(
                Wire(
                    net=net,
                    layer=model.names[role],
                    start_dbu=start,
                    end_dbu=end,
                    width_dbu=width,
                )
            )
    return wires, vias, boxes


def _check(
    model: RowGridModel,
    net: str,
    drawn: Sequence[tuple[str, _Box]],
    own: Mapping[str, list[_Box]],
) -> None:
    """The net's metal on each layer, drawn and from the geometry, keeps the
    spacing rule wherever it does not merge, and every merged shape meets
    the minimum area."""
    for role in _METALS:
        layer = model.rules.layers[role]
        name = model.names[role]
        metal = [b for part in own[role] for b in part] + [
            b for r, b in drawn if r == role
        ]
        for a, b in facing_gaps(metal, layer.space):
            raise _Failure(
                net,
                f"two routed {name} shapes at {list(a)} and {list(b)} are "
                f"closer than the {layer.space} DBU spacing without joining",
            )
        for part in _components(metal):
            area = union_area(part)
            if area < layer.area:
                raise _Failure(
                    net,
                    f"a routed {name} shape of {area} square DBU at "
                    f"{list(part[0])} is under the {layer.area} minimum area",
                )


def _route(
    base: Mapping,
    obstacles: Sequence[Mapping],
    access: Sequence[Mapping],
    order: Sequence[str],
    budget: _Budget,
    history: _History,
) -> tuple[list[Wire], list[Via]]:
    """Route every net in ``order``, each on a grid that blocks the metal the
    nets before it drew and prices its own edges by ``history``."""
    wires: list[Wire] = []
    vias: list[Via] = []
    drawn: list[dict] = []
    used: dict[str, list[_EdgeKey]] = {}
    for net in order:
        claimed = [*obstacles, *drawn]
        model = row_grid_model(**base, obstacles=claimed, net=net)
        grid = build_row_grid(**base, obstacles=claimed, net=net)
        graph, terminals = _graph(model, grid, access, obstacles, history)
        if len(terminals) < 2:
            continue
        own = _own_metal(model, access, obstacles, net)
        try:
            edges = _join(graph, terminals, budget, net, model, own)
        except _Failure as failure:
            failure.used = used
            raise
        used[net] = sorted(_key(graph.points, a, b) for a, b in edges)
        net_wires, net_vias, boxes = _draw(model, graph, edges, net)
        _check(model, net, boxes, own)
        wires += net_wires
        vias += net_vias
        drawn += [
            {"layer": model.names[role], "box_dbu": list(box), "net": net}
            for role, box in boxes
        ]
    wires.sort(key=lambda w: (w["net"], w["layer"], w["start_dbu"], w["end_dbu"]))
    vias.sort(key=lambda v: (v["net"], v["cut_box_dbu"]))
    return wires, vias


def route_row(
    geometry: Mapping,
    *,
    variant: str | None = None,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> RowRouting:
    """Route every net of the completed row ``geometry`` inside its cell box.

    Nets route in lexical order. A net that order cannot route goes to the
    front and the row routes again, until an order routes every net or the
    orders repeat; the last failure is the error. ``variant`` is the PDK
    variant the rule citations name; it defaults to the family's first
    (``sky130A``; ``gf180mcuA``). ``max_nodes`` bounds the node expansions
    of the whole route. Raise :class:`RowError` with ``invalid_geometry``,
    ``unsupported_pdk``, ``unsupported_variant``, ``invalid_limit``,
    ``unroutable``, ``search_limit`` or a grid code; no partial route is
    returned.
    """
    pdk, dbu_um, bounds, access, obstacles = _handoff(geometry)
    family = ROW_RULE_FAMILIES.get(pdk)
    if family is None:
        raise RowError("unsupported_pdk", f"No row routing rules for {pdk!r}")
    if type(max_nodes) is not int or max_nodes < 0:
        raise RowError("invalid_limit", "max_nodes must be a non-negative int")
    base = dict(
        pdk=pdk,
        variant=family.variants[0] if variant is None else variant,
        dbu_um=dbu_um,
        bounds_dbu=bounds,
        access=access,
    )
    nets = sorted(
        {
            entry.net
            for entry in row_grid_model(**base, obstacles=obstacles, net=None).entries
        }
    )
    budget = _Budget(max_nodes)
    history: _History = {}
    order = nets
    attempts = 0
    for _ in range(3 * len(nets) + 1):
        attempts += 1
        try:
            wires, vias = _route(base, obstacles, access, order, budget, history)
        except _Failure as failure:
            last = f"net {failure.net!r}: {failure.message}"
            if failure.net == order[0]:
                raise RowError(
                    "unroutable", f"Net {failure.net!r}: {failure.message}"
                ) from None
            for net, keys in failure.used.items():
                for key in keys:
                    history[(net, key)] = history.get((net, key), 0) + 1
            order = [failure.net, *(n for n in order if n != failure.net)]
            continue
        return RowRouting(
            schema_version=SCHEMA_VERSION, wires=wires, vias=vias, ports=[]
        )
    raise RowError(
        "unroutable",
        f"No net order routed every net within {attempts} attempts; the last "
        f"failure was {last}",
    )


def _pairs(pdk: str) -> dict[str, list[int]]:
    """Layer name to ``[layer, datatype]`` for the two routing metals and cut."""
    family = ROW_RULE_FAMILIES[pdk]
    names = get_layer_names(pdk)
    return {
        names[pair]: list(pair)
        for pair in (family.metals[0].layer, family.metals[1].layer, family.via_layer)
    }


def wire_box(wire: Mapping) -> list[int]:
    """The rectangle a ``wires`` entry draws."""
    (x0, y0), (x1, y1), width = wire["start_dbu"], wire["end_dbu"], wire["width_dbu"]
    if y0 == y1:
        return list(_strip(min(x0, x1), max(x0, x1), y0, width, True))
    return list(_strip(min(y0, y1), max(y0, y1), x0, width, False))


def routing_shapes(routing: Mapping, pdk: str) -> list[Shape]:
    """Every routed rectangle as a ``klt.cmos_row.geometry/1`` shape: the
    wires (``route``), each via's cut (``via``) and its landing pads."""
    shapes = [
        Shape(
            layer=wire["layer"], box_dbu=wire_box(wire), net=wire["net"], role="route"
        )
        for wire in routing["wires"]
    ]
    for via in routing["vias"]:
        shapes.append(
            Shape(
                layer=via["cut_layer"],
                box_dbu=list(via["cut_box_dbu"]),
                net=via["net"],
                role="via",
            )
        )
        for layer, key in (
            ("lower_layer", "lower_box_dbu"),
            ("upper_layer", "upper_box_dbu"),
        ):
            shapes.append(
                Shape(
                    layer=via[layer], box_dbu=list(via[key]), net=via["net"], role="pad"
                )
            )
    return shapes


def routed_layout(geometry: Mapping, routing: Mapping) -> kdb.Layout:
    """The completed document with ``routing`` as a ``klayout.db`` layout."""
    import klayout.db as kdb

    layout = row_layout(geometry)
    top = layout.top_cell()
    pairs = _pairs(geometry["pdk"])
    for shape in routing_shapes(routing, geometry["pdk"]):
        top.shapes(layout.layer(*pairs[shape["layer"]])).insert(
            kdb.Box(*shape["box_dbu"])
        )
    return layout


def write_row_routing(geometry: Mapping, routing: Mapping, path) -> str:
    """Write :func:`routed_layout` of the two documents to ``path``; return it."""
    routed_layout(geometry, routing).write(str(path))
    return str(path)
