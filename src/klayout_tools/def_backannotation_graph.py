"""Physical metal and cut adjacency for assigning DEF routing to source cells."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

import klayout.db as kdb

Layer = tuple[int, int]
InstancePath = tuple[str | int, ...]


@dataclass
class Piece:
    layer: Layer
    polygon: kdb.Polygon
    # None denotes imported routing. Source pieces may only conduct inside
    # an owner which actually contains their occurrence.
    owner: InstancePath | None = None
    net: str | None = None
    via: int | None = None


class Geometry:
    """Polygon storage with one KLayout bounding-box index per physical layer."""

    def __init__(self) -> None:
        self.pieces: list[Piece] = []
        self.layers: dict[Layer, kdb.Shapes] = defaultdict(kdb.Shapes)

    def add(self, piece: Piece) -> None:
        shape = self.layers[piece.layer].insert(piece.polygon)
        shape.set_property(1, len(self.pieces))
        self.pieces.append(piece)

    def touching(self, layer: Layer, box: kdb.Box) -> Iterator[int]:
        for shape in self.layers[layer].each_touching(box):
            yield shape.property(1)

    def at(self, layer: Layer, point: kdb.Point) -> Iterator[int]:
        for i in self.touching(layer, kdb.Box(point, point)):
            if self.pieces[i].polygon.inside(point):
                yield i


def _wire_tiles(
    raw: Geometry, piece: Piece, ports: Sequence[kdb.Point]
) -> Iterator[kdb.Polygon]:
    """Break a wire at bends, taps and port coordinates. Keep its exact union."""
    # Intersections of diagonal edges with a slicing line may be off-grid.
    # Keep such a DEF primitive intact to preserve the exact GDS polygon.
    if not piece.polygon.is_rectilinear():
        yield piece.polygon
        return
    for tile in piece.polygon.decompose_trapezoids():
        if not tile.is_box():
            yield kdb.Polygon(tile)
            continue
        box = tile.bbox()
        horizontal = box.width() >= box.height()
        lo, hi = (box.left, box.right) if horizontal else (box.bottom, box.top)
        cuts = {lo, hi}
        for i in raw.touching(piece.layer, box):
            overlap = box & raw.pieces[i].polygon.bbox()
            cuts.add(overlap.center().x if horizontal else overlap.center().y)
        for point in ports:
            if box.contains(point):
                coord = point.x if horizontal else point.y
                # Keep the port inside a conductor even when a parent-only
                # continuation starts on the far side of this point.
                cuts.update((max(lo, coord - 1), min(hi, coord + 1)))
        ends = sorted(cuts)
        for a, b in pairwise(ends):
            part = (
                kdb.Box(a, box.bottom, b, box.top)
                if horizontal
                else kdb.Box(box.left, a, box.right, b)
            )
            yield kdb.Polygon(part)


class RouteGraph(Geometry):
    def __init__(
        self,
        raw: Geometry,
        ports: dict[Layer, list[kdb.Point]],
        metals: Sequence[Layer],
        vias: Sequence[Layer],
    ):
        super().__init__()
        self.edges: list[list[int]] = []
        self.vias: dict[int, set[int]] = defaultdict(set)
        adjacent: dict[Layer, list[Layer]] = defaultdict(list)
        for via, lower, upper in zip(vias, metals[:-1], metals[1:], strict=True):
            adjacent[via].extend((lower, upper))
            adjacent[lower].append(via)
            adjacent[upper].append(via)
        for piece in raw.pieces:
            if piece.net is None or piece.via is not None or piece.layer not in metals:
                self.add(piece)
            else:
                for tile in _wire_tiles(raw, piece, ports.get(piece.layer, [])):
                    self.add(Piece(piece.layer, tile, net=piece.net))
        for i, piece in enumerate(self.pieces):
            if piece.via is not None:
                self.vias[piece.via].add(i)
            self.edges.append([])
            self._connect(i, piece, [piece.layer, *adjacent[piece.layer]])

    def _connect(self, i: int, p: Piece, layers: list[Layer]) -> None:
        for layer in layers:
            for j in self.touching(layer, p.polygon.bbox()):
                if j >= i:
                    continue
                other = self.pieces[j].polygon
                if layer == p.layer:
                    connected = p.polygon.touches(other)
                else:
                    connected = not (
                        kdb.Region(p.polygon) & kdb.Region(other)
                    ).is_empty()
                if connected:
                    self.edges[i].append(j)
                    self.edges[j].append(i)

    def trace(self, owner: InstancePath, net: str, groups: list[list[int]]) -> set[int]:
        """Trace terminals to a common root using only native metal in scope."""
        start = groups[0][0]
        parents = {start: start}
        distance = {start: 0}
        queue = deque([start])
        while queue:
            i = queue.popleft()
            for j in self.edges[i]:
                scope = self.pieces[j].owner
                if j in parents or (scope is not None and scope[: len(owner)] != owner):
                    continue
                parents[j] = i
                distance[j] = distance[i] + 1
                queue.append(j)
        selected = {start}
        for group in groups:
            hits = [i for i in group if i in parents]
            if not hits:
                raise ValueError(f"net {net!r} is physically open in {owner or 'top'}")
            i = min(hits, key=distance.__getitem__)
            while i not in selected:
                selected.add(i)
                i = parents[i]
        # Keep the entire via array and both enclosures when a physical path
        # uses it. Group only after tracing, so a missing cut cannot conduct.
        vias = {via for i in selected if (via := self.pieces[i].via) is not None}
        for via in vias:
            selected.update(self.vias[via])
        return {i for i in selected if self.pieces[i].owner is None}
