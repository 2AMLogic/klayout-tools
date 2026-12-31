"""The graph one net of a CMOS row routes over.

:func:`build_graph` takes the net's grid from
:mod:`klayout_tools.cmos_row_grid` and adds what the grid does not give: a
vertex per terminal pad, the stubs that reach it from the tracks beside it,
and the base price of each edge. :mod:`klayout_tools.cmos_row_router` searches
the result, :mod:`klayout_tools.cmos_row_negotiate` reprices it where nets
compete, and :func:`draw` turns the edges it used into wires and vias.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product

from .cmos_row_clearance import Box, inside_box, square_box, strip_box
from .cmos_row_grid import Access, RowGridModel, grid_centre
from .cmos_row_routing import Via, Wire

#: A vertex's place: its layer role, then X and Y.
Point = tuple[str, int, int]


@dataclass(frozen=True)
class Terminal:
    """One distinct access box of the net being routed."""

    label: str
    role: str
    nodes: frozenset[int]


@dataclass(frozen=True)
class _Stub:
    """A wire path from a track node to a pad's centre, through a bend or not."""

    node: int
    bend: Point | None
    cost: int


@dataclass
class Graph:
    """The net's grid, a vertex per pad and bend, and every edge. ``stubs``
    names the edges that reach a pad."""

    points: dict[int, Point]
    edges: dict[int, list[tuple[int, int]]]
    stubs: set[tuple[int, int]]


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


def _touching(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def apart(a: Box, b: Box, gap: int) -> bool:
    """Required edge-to-edge clearance on at least one axis."""
    return (
        a[2] + gap <= b[0]
        or b[2] + gap <= a[0]
        or a[3] + gap <= b[1]
        or b[3] + gap <= a[1]
    )


def components(boxes: Iterable[Box]) -> list[list[Box]]:
    """Groups of boxes that overlap or touch, in order of their first box."""
    parts: list[list[Box]] = []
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


def _length(a: Point, b: Point) -> int:
    return abs(a[1] - b[1]) + abs(a[2] - b[2])


def _wire_rect(a: Point, b: Point, width: int) -> Box:
    """The rectangle of the straight wire between two points on one axis."""
    (_, ax, ay), (_, bx, by) = a, b
    if ay == by:
        lo, hi = sorted((ax, bx))
        return strip_box(lo, hi, ay, width, True)
    lo, hi = sorted((ay, by))
    return strip_box(lo, hi, ax, width, False)


def edge_boxes(
    model: RowGridModel, points: Mapping[int, Point], a: int, b: int
) -> list[tuple[str, Box]]:
    """The rectangles one used edge draws, by routing layer role."""
    first, second = points[a], points[b]
    if first[0] == second[0]:
        return [
            (first[0], _wire_rect(first, second, model.rules.layers[first[0]].width))
        ]
    layers = model.rules.layers
    x, y = first[1:]
    return [
        ("m1", square_box(x, y, layers["m1"].pad)),
        ("m2", square_box(x, y, layers["m2"].pad)),
        ("via", square_box(x, y, model.rules.via)),
    ]


def _centre(model: RowGridModel, entry: Access) -> Point | None:
    """The nearest legal centre inside the pad, even for an odd-grid span."""
    x0, y0, x1, y1 = entry.box
    x = grid_centre(x0, x1, model.rules)
    y = grid_centre(y0, y1, model.rules)
    return (entry.role, x, y) if inside_box((x, y, x, y), entry.box) else None


def _legal(model: RowGridModel, a: Point, b: Point) -> bool:
    """Whether the wire between two points stays in the cell and clear."""
    width = model.rules.layers[a[0]].width
    rect = _wire_rect(a, b, width)
    return inside_box(rect, model.bounds) and model.blocking.metals[a[0]].clears(
        rect, width
    )


def _protrudes(model: RowGridModel, pad: Box, a: Point, b: Point) -> bool:
    """Whether the wire between two points runs beside ``pad`` rather than
    inside it."""
    rect = _wire_rect(a, b, model.rules.layers[a[0]].width)
    lo, hi = (1, 3) if a[1] == b[1] else (0, 2)
    inside = pad[lo] <= rect[lo] and rect[hi] <= pad[hi]
    return (
        not inside
        and _touching(rect, pad)
        and rect[hi] > pad[lo]
        and rect[lo] < pad[hi]
    )


def _stub(
    model: RowGridModel, pad: Box, centre: Point, node: int, point: Point, bend: Point
) -> _Stub | None:
    """The legal stub from a track node to the pad centre through ``bend``."""
    legs = [leg for leg in ((centre, bend), (bend, point)) if leg[0] != leg[1]]
    if not legs or not all(_legal(model, *leg) for leg in legs):
        return None
    pitch = model.rules.pitch
    straight = len(legs) == 1
    if not straight and _length(bend, point) > pitch:
        return None
    cost = _length(centre, point) + (0 if straight else pitch)
    if any(_protrudes(model, pad, *leg) for leg in legs):
        cost += pitch
    return _Stub(node, None if straight else bend, cost)


def _stubs(
    model: RowGridModel, node_of: Mapping[Point, int], box: Box, centre: Point
) -> list[_Stub]:
    """The legal wire paths from a track node beside the pad to its centre.

    A path is one wire along a track through the pad's centre line, or two:
    along the pad's centre line itself to a track, then along that track
    to the node for at most one pitch. A node inside the pad needs no stub.
    """
    role, cx, cy = centre
    x0, y0, x1, y1 = box
    out: list[_Stub] = []
    for x, y in product(model.xs, model.ys):
        if (x, y) == (cx, cy) or (x0 < x < x1 and y0 < y < y1):
            continue
        node = node_of.get((role, x, y))
        if node is None:
            continue
        for bend in ((role, x, cy), (role, cx, y)):
            stub = _stub(model, box, centre, node, (role, x, y), bend)
            if stub is None:
                continue
            out.append(stub)
            if stub.bend is None:
                break
    return out


def _landing(model: RowGridModel, centre: Point) -> Box | None:
    """The M2 landing pad of a via at the M1 pad centre, where
    the cut and both pads are legal and inside the cell; else None."""
    role, cx, cy = centre
    if role != "m1":
        return None
    layers = model.rules.layers
    pads = {r: square_box(cx, cy, layers[r].pad) for r in ("m1", "m2")}
    if not all(inside_box(pad, model.bounds) for pad in pads.values()):
        return None
    if not model.blocking.cut_clear(square_box(cx, cy, model.rules.via)):
        return None
    if not all(model.blocking.metals[r].clears(pads[r], layers[r].pad) for r in pads):
        return None
    return pads["m2"]


def _sites(model: RowGridModel) -> dict[str, list[Box]]:
    """The M2 landing pads of every terminal of the row but the net being
    routed: the via sites those terminals will want under themselves."""
    sites: dict[str, list[Box]] = {"m1": [], "m2": []}
    for entry in model.entries:
        if entry.net == model.net or entry.role != "m1":
            continue
        centre = _centre(model, entry)
        if centre is None:
            continue
        for role, found in sites.items():
            pad = square_box(centre[1], centre[2], model.rules.layers[role].pad)
            if inside_box(pad, model.bounds):
                found.append(pad)
    return sites


class _Builder:
    """The graph under construction: the grid's vertices, wire edges and via
    edges first, then a vertex per pad and bend."""

    def __init__(self, model: RowGridModel, grid: Mapping):
        self.model = model
        self.pitch = grid["pitch_dbu"]
        self.sites = _sites(model)
        roles = {name: role for role, name in model.names.items()}
        points: dict[int, Point] = {
            node["id"]: (roles[node["layer"]], node["x_dbu"], node["y_dbu"])
            for node in grid["nodes"]
        }
        self.graph = Graph(points, {index: [] for index in points}, set())
        self.node_of = {point: index for index, point in points.items()}
        for edge in grid["wire_edges"]:
            a, b = edge["a"], edge["b"]
            self.link(a, b, _length(points[a], points[b]))
        for edge in grid["via_edges"]:
            self.link(edge["lower"], edge["upper"], self.pitch)

    def vertex(self, point: Point) -> int:
        """A new vertex at ``point``."""
        index = len(self.graph.points)
        self.graph.points[index] = point
        self.graph.edges[index] = []
        return index

    def _near_site(self, a: int, b: int) -> bool:
        """Whether the edge draws within the spacing rule of a via site."""
        return any(
            not apart(box, site, self.model.rules.layers[role].space)
            for role, box in edge_boxes(self.model, self.graph.points, a, b)
            for site in self.sites.get(role, ())
        )

    def link(self, a: int, b: int, cost: int, reach: bool = False) -> None:
        """Join two vertices; a shape within the spacing rule of another
        net's via site costs a pitch more, so the search keeps off them.
        ``reach`` marks an edge that reaches a pad."""
        if self._near_site(a, b):
            cost += self.pitch
        self.graph.edges[a].append((b, cost))
        self.graph.edges[b].append((a, cost))
        if reach:
            self.graph.stubs.add((min(a, b), max(a, b)))

    def _attach(self, vertex: int, box: Box) -> bool:
        """Attach a pad centre to nearby tracks and report whether it reaches any."""
        stubs = _stubs(self.model, self.node_of, box, self.graph.points[vertex])
        for stub in stubs:
            if stub.bend is None:
                self.link(vertex, stub.node, stub.cost, True)
                continue
            bend = self.vertex(stub.bend)
            to_bend = _length(self.graph.points[stub.node], stub.bend)
            self.link(stub.node, bend, to_bend, True)
            self.link(bend, vertex, stub.cost - to_bend, True)
        return bool(stubs)

    def pad(self, entry: Access) -> int | None:
        """The pad vertex if a legal stub or via path connects it to the grid."""
        centre = _centre(self.model, entry)
        if centre is None:
            return None
        pad = self.vertex(centre)
        linked = self._attach(pad, entry.box)
        landing = _landing(self.model, centre)
        if landing is not None:
            up = self.vertex(("m2", centre[1], centre[2]))
            self.link(pad, up, self.pitch, True)
            linked = self._attach(up, landing) or linked
        return pad if linked else None


def build_graph(
    model: RowGridModel,
    grid: Mapping,
    access: Sequence[Mapping],
    boundary: Access | None = None,
) -> tuple[Graph, list[Terminal]]:
    """The net's grid with, per terminal, a pad vertex and the edges that
    reach it, and the terminals. ``access`` is the geometry's, in the order
    ``model`` and ``grid`` hold it."""
    builder = _Builder(model, grid)
    terminals: dict[tuple[str, Box], Terminal] = {}
    pads: dict[tuple[str, Box], int | None] = {}
    for entry, reached, raw in zip(model.entries, grid["access"], access, strict=True):
        if entry.net != model.net:
            continue
        key = (entry.role, entry.box)
        nodes = set(reached["nodes"])
        if key not in pads:
            pads[key] = builder.pad(entry)
        if (pad := pads[key]) is not None:
            nodes.add(pad)
        terminals[key] = Terminal(_label(raw), entry.role, frozenset(nodes))
    if boundary is not None:
        # The preplaced port is a real metal pad. Attach it to this grid
        # without moving any tracks to its (possibly off-track) centre.
        role, box = boundary.role, boundary.box
        nodes = {
            node
            for (layer, x, y), node in builder.node_of.items()
            if layer == role and box[0] < x < box[2] and box[1] < y < box[3]
        }
        if (pad := builder.pad(boundary)) is not None:
            nodes.add(pad)
        terminals[(role, box)] = Terminal(
            f"boundary port {boundary.net!r}", role, frozenset(nodes)
        )
    return builder.graph, list(terminals.values())


def _merge(intervals: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Intervals joined where they overlap or touch."""
    out: list[tuple[int, int]] = []
    for lo, hi in sorted(intervals):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(hi, out[-1][1]))
        else:
            out.append((lo, hi))
    return out


def draw(
    model: RowGridModel,
    graph: Graph,
    used: Mapping[tuple[int, int], list[tuple[str, Box]]],
    net: str,
    lead: Wire | None = None,
) -> tuple[list[Wire], list[Via], list[tuple[str, Box]]]:
    """The used edges as merged wires and vias, and every rectangle drawn."""
    runs: dict[tuple[str, bool, int], list[tuple[int, int]]] = {}

    def add_run(role: str, xa: int, ya: int, xb: int, yb: int) -> None:
        horizontal = ya == yb
        fixed = ya if horizontal else xa
        lo, hi = sorted((xa, xb) if horizontal else (ya, yb))
        runs.setdefault((role, horizontal, fixed), []).append((lo, hi))

    if lead is not None:
        role = "m1" if lead["layer"] == model.names["m1"] else "m2"
        xa, ya = lead["start_dbu"]
        xb, yb = lead["end_dbu"]
        add_run(role, xa, ya, xb, yb)
    vias: list[Via] = []
    boxes: list[tuple[str, Box]] = []
    for (a, b), drawn in sorted(used.items()):
        (role_a, xa, ya), (role_b, xb, yb) = graph.points[a], graph.points[b]
        boxes += drawn
        if role_a == role_b:
            add_run(role_a, xa, ya, xb, yb)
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
