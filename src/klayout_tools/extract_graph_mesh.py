"""Mesh lines for one conductor polygon of the resistance graph (issues
#10682, #10694).

:func:`klayout_tools.extract_resistance_graph.build_resistance_graph` needs a
cut line at every port and landing edge. Those lines alone leave the metal
around a small contact in one or two large pieces, which overstates the
resistance where current spreads out of the contact into a wide shape.
:func:`port_mesh_lines` grades the mesh there: the first piece next to a
contact is as wide as the contact (half that for one attached along a single
side), and each further one is twice the last.
A contact therefore costs a number of lines that grows with the logarithm of
the shape's size.

The same happens where a narrow wire opens into a wide shape with no contact at
the junction: the mesh has lines only at the polygon's corners, so the wire
meets one large piece. :func:`port_mesh_lines` also grades the mesh there, from
the junctions :mod:`klayout_tools.extract_graph_junctions` finds: the first
piece next to each corner of the junction is as wide as the narrower part, and a
bend between parts of one width adds nothing.

:func:`net_meshes` picks one grading for all the polygons of a net, so the
result does not depend on the order they are visited in, and says when it is
coarser than the one wanted (``spreading_mesh_reduced``).

Current only spreads where the metal is wider than the contact, so a port that
crosses its whole conductor adds no line and a strip between full-width ports
keeps its mesh.

The builder's input check (:func:`validate_inputs`) and the resistances between
neighbouring pieces of the mesh (:func:`in_plane_resistances`) live here too.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._time_budget import checked
from .extract_graph_junctions import junction_sizes
from .resistor_mesh import decomposition_grid, polygon_cut_coordinates

if TYPE_CHECKING:
    import klayout.db as kdb

    from .extract_resistance_graph import LandingInput, PortInput, RoleInput

#: Grading may add this many mesh cells to a net, divided by its terminal
#: count. The division dates from one iterative solve per terminal (issue
#: #10682); it stays, so graphs do not change now that one factorisation
#: serves every terminal (issue #11174).
SPREAD_CELLS = 32768

#: The most cells grading may add however few terminals a net has.
MAX_SPREAD_CELLS = 4096

#: Piece sizes to try, as multiples of the graded size, until one fits. The
#: coarse ones cost few cells and still remove most of the excess.
SPREAD_SCALES = (1, 2, 4, 8, 16)


def spread_budget(terminals: int) -> int:
    """The mesh cells grading may add to a net with ``terminals`` terminals.
    Fewer than two have no pair to solve, so they get none."""
    if terminals < 2:
        return 0
    return min(MAX_SPREAD_CELLS, SPREAD_CELLS // terminals)


class _Axis:
    """One axis of a polygon's mesh: its required lines, the piece size
    wanted at each contact edge, and the spans (start to end) no added line
    may cut."""

    def __init__(self, lines: list[int]) -> None:
        self.lines = lines
        self.sizes: dict[int, int] = {}
        self.whole: dict[int, int] = {}

    def add_contact(self, lo: int, hi: int, size: int) -> None:
        for edge in (lo, hi):
            self.sizes[edge] = min(size, self.sizes.get(edge, size))

    def add_whole(self, lo: int, hi: int) -> None:
        self.whole[lo] = max(hi, self.whole.get(lo, hi))

    def graded(self, scale: int, reach: int) -> list[int]:
        """The required lines plus the graded ones. The wanted size grows by
        the distance from the contact; past ``reach`` nothing is added."""
        sizes = [self.sizes.get(line, reach + 1) for line in self.lines]
        gaps = [b - a for a, b in zip(self.lines, self.lines[1:], strict=False)]
        for i, gap in enumerate(gaps):
            sizes[i + 1] = min(sizes[i + 1], sizes[i] + gap)
        for i in range(len(gaps) - 1, -1, -1):
            sizes[i] = min(sizes[i], sizes[i + 1] + gaps[i])
        out = set(self.lines)
        whole_to = self.lines[0]
        for i in range(len(gaps)):
            lo, hi = self.lines[i], self.lines[i + 1]
            whole_to = max(whole_to, self.whole.get(lo, lo))
            if hi > whole_to:
                out.update(
                    _graded_gap((lo, hi), (sizes[i], sizes[i + 1]), scale, reach)
                )
        return sorted(out)


def _graded_gap(
    gap: tuple[int, int], sizes: tuple[int, int], scale: int, reach: int
) -> list[int]:
    """Lines between two required lines, working inwards from the end that
    wants the smaller piece (from both when they agree)."""
    (lo, hi), (size_lo, size_hi) = gap, sizes
    out: list[int] = []
    while min(size_lo, size_hi) <= reach:
        step = scale * min(size_lo, size_hi)
        if 2 * (hi - lo) <= 3 * step:
            break
        if hi - lo < 2 * step:
            out.append((lo + hi) // 2)
            break
        from_lo, from_hi = size_lo <= size_hi, size_hi <= size_lo
        if from_lo:
            lo, size_lo = lo + step, size_lo + step
            out.append(lo)
        if from_hi:
            hi, size_hi = hi - step, size_hi + step
            out.append(hi)
    return out


def reference_mesh_cuts(
    polygons: Sequence[kdb.Polygon],
    patches: Iterable[kdb.Box],
    extra: tuple[Iterable[int], Iterable[int]],
    pitch: int,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Grade the reference from conductor corners and electrode edges.

    Sampling both sides of these edges also subdivides the metal *inside*
    an equipotential electrode. The resistor to the adjoining metal then
    spans only half the boundary cell, rather than half the whole electrode.
    Return required cuts so the ordinary graph caps can refuse the reference
    if it cannot resolve this mesh.
    """
    xs, ys = set(extra[0]), set(extra[1])
    for polygon in checked(polygons):
        px, py = polygon_cut_coordinates(polygon)
        xs.update(px)
        ys.update(py)
    for patch in checked(patches):
        xs.update((patch.left, patch.right))
        ys.update((patch.bottom, patch.top))

    def grade(coordinates: set[int]) -> tuple[int, ...]:
        lines = sorted(coordinates)
        if len(lines) < 2:
            return tuple(lines)
        axis = _Axis(lines)
        for line in lines:
            axis.add_contact(line, line, pitch)
        return tuple(axis.graded(1, lines[-1] - lines[0]))

    return grade(xs), grade(ys)


def _add_port(x: _Axis, y: _Axis, box: kdb.Box, metal: kdb.Region) -> None:
    """Record how ``box`` meets ``metal``: as a contact current spreads from,
    or as one that crosses the whole conductor. One with area stays whole
    along every axis current can take, so its own resistance does not depend
    on the lines around it."""
    import klayout.db as kdb

    if box.width() and box.height():
        contact = (kdb.Region(box) & metal).bbox()
        size = min(contact.width(), contact.height())
    else:
        # All the current leaves through this one side, so start finer.
        contact = (kdb.Edges(kdb.Edge(box.p1, box.p2)) & metal).bbox()
        size = (max(contact.width(), contact.height()) + 1) // 2
    if contact.empty() or not size:
        return
    span_x, span_y = (contact.left, contact.right), (contact.bottom, contact.top)
    around = kdb.Region(contact.enlarged(1, 1)) & metal
    near = around.bbox()
    along_x = around.is_box() and (near.bottom, near.top) == span_y
    along_y = around.is_box() and (near.left, near.right) == span_x
    if not (along_x or along_y):
        x.add_contact(*span_x, size)
        y.add_contact(*span_y, size)
    if contact.width() and contact.height():
        if not along_y:
            x.add_whole(*span_x)
        if not along_x:
            y.add_whole(*span_y)


def contact_factor(piece: kdb.Box, patch: kdb.Box) -> float | None:
    """How ``patch`` reaches ``piece``: ``None`` for no contact, ``0.0`` for
    a positive-area overlap (the patch contracts the piece), else the
    half-piece factor ``d / (2 w)`` for a patch that only abuts a side (``d``
    the piece extent normal to that side, ``w`` the contact length)."""
    dx = min(piece.right, patch.right) - max(piece.left, patch.left)
    dy = min(piece.top, patch.top) - max(piece.bottom, patch.bottom)
    if dx < 0 or dy < 0:
        return None
    if dx > 0 and dy > 0:
        return 0.0
    if dx == 0 and dy > 0:
        return piece.width() / (2.0 * dy)
    if dy == 0 and dx > 0:
        return piece.height() / (2.0 * dx)
    return None


class PieceIndex:
    """One role's mesh pieces, looked up by the patch that reaches them.

    KLayout's box tree answers which piece boxes overlap or touch a box, so a
    port or landing costs the pieces around it rather than every piece of the
    conductor (issue #11174). Pieces of one role never overlap, so a piece's
    box identifies it."""

    def __init__(self, boxes: Sequence[kdb.Box]) -> None:
        import klayout.db as kdb

        self._layout = kdb.Layout()
        cell = self._layout.create_cell("PIECES")
        self._shapes = cell.shapes(self._layout.layer())
        for box in boxes:
            self._shapes.insert(box)
        self._position = {box: i for i, box in enumerate(boxes)}

    def touching(self, box: kdb.Box) -> list[int]:
        """The positions in ``boxes`` of those that overlap or touch ``box``
        (a side or a corner is enough), in no particular order."""
        import klayout.db as kdb

        found = self._shapes.each_touching(kdb.Shapes.SBoxes, box)
        return [self._position[shape.box] for shape in found]


def polygon_sort_key(polygon: kdb.Polygon) -> tuple[int, int, int, int, float]:
    """The order of a role's merged polygons."""
    box = polygon.bbox()
    return (box.bottom, box.left, box.top, box.right, polygon.area())


def _cells(xs: Sequence[int], ys: Sequence[int]) -> int:
    return (len(xs) - 1) * (len(ys) - 1)


@dataclass(frozen=True)
class MeshLines:
    """One polygon's mesh: its cut lines, the cells grading added to it, and
    the grading scale (``None`` when no graded line was added)."""

    x: list[int]
    y: list[int]
    added: int = 0
    scale: int | None = None


@dataclass(frozen=True)
class PolygonMeshes:
    """The meshes one polygon can take. ``wanted`` is the full grading, with
    no cap applied. ``levels`` has one entry per :data:`SPREAD_SCALES`, each
    the finest grading at that scale or coarser that fits the cell cap, and
    the ungraded mesh last."""

    wanted: MeshLines
    levels: tuple[MeshLines, ...]


def port_mesh_lines(
    polygon: kdb.Polygon,
    patches: Iterable[kdb.Box],
    extra: tuple[Iterable[int], Iterable[int]],
    max_cells: int,
) -> PolygonMeshes:
    """The meshes for one merged polygon: the caller's ``extra`` lines, every
    edge of the port and landing ``patches``, and the graded lines around each
    patch current spreads from and each junction of a narrow part into a wider
    one."""
    import klayout.db as kdb

    bbox = polygon.bbox()
    near = [box for box in patches if bbox.touches(box)]
    cut_x = sorted({*extra[0], *(x for b in near for x in (b.left, b.right))})
    cut_y = sorted({*extra[1], *(y for b in near for y in (b.bottom, b.top))})
    plain = MeshLines(cut_x, cut_y)
    same = PolygonMeshes(plain, (plain,) * (len(SPREAD_SCALES) + 1))
    xs, ys, _reason = decomposition_grid(polygon, max_cells, cut_x, cut_y)
    if xs is None or ys is None:
        return same
    x, y = _Axis(xs), _Axis(ys)
    metal = kdb.Region(polygon)
    for box in checked(near):
        _add_port(x, y, box, metal)
    for jx, jy, size in junction_sizes(polygon, x.lines, y.lines, metal):
        x.add_contact(jx, jx, size)
        y.add_contact(jy, jy, size)
    if not x.sizes:
        return same
    # Two widths into a long wire the current is uniform again.
    reach = 2 * min(bbox.width(), bbox.height())
    required = _cells(xs, ys)
    graded = []
    for scale in SPREAD_SCALES:
        fine = x.graded(scale, reach), y.graded(scale, reach)
        added = _cells(*fine) - required
        graded.append(MeshLines(*fine, added, scale) if added else plain)
    levels = [plain]
    for mesh in reversed(graded):
        fits = required + mesh.added <= max_cells
        levels.append(mesh if fits else levels[-1])
    return PolygonMeshes(graded[0], (*levels[:0:-1], plain))


def role_meshes(
    polygons: Sequence[kdb.Polygon],
    patches: Sequence[kdb.Box],
    extra: tuple[Iterable[int], Iterable[int]],
    max_cells: int,
) -> list[PolygonMeshes]:
    """:func:`port_mesh_lines` for each polygon of one role, given only the
    patches touching its box: many polygons and ports, not every pair (#12099)."""
    near = list(dict.fromkeys(patches))
    index = PieceIndex(near)
    hits = ((p, [near[i] for i in index.touching(p.bbox())]) for p in checked(polygons))
    return [port_mesh_lines(p, boxes, extra, max_cells) for p, boxes in hits]


@dataclass(frozen=True)
class NetMesh:
    """One mesh per polygon of a net. ``coarsened`` and ``ungraded`` count the
    polygons graded more coarsely than wanted and not at all; ``limits`` names
    the caps that caused it."""

    lines: list[MeshLines]
    coarsened: int = 0
    ungraded: int = 0
    limits: frozenset[str] = frozenset()
    budget: int = 0

    def notes(self, over: set[str]) -> list[tuple[str, str, dict[str, Any]]]:
        """The ``(code, message, detail)`` diagnostic of a reduced mesh, none
        at full grading. ``over`` adds the net caps finer meshes exceeded."""
        if not self.coarsened and not self.ungraded:
            return []
        detail = {
            "coarsened_polygons": self.coarsened,
            "ungraded_polygons": self.ungraded,
            "scale": max((m.scale for m in self.lines if m.scale), default=None),
            "limits": sorted(self.limits | over),
            "max_added_cells": self.budget,
        }
        message = (
            "the mesh around contacts narrower than their conductor, and where "
            "narrow wires open into wide metal, is coarser than wanted, so "
            "resistances may read high"
        )
        return [("spreading_mesh_reduced", message, detail)]


def exceeded_caps(detail: dict[str, Any]) -> set[str]:
    """The net caps a ``graph_too_large`` detail reports as exceeded."""
    return {
        f"max_{key}"
        for key in ("nodes", "edges")
        if f"max_{key}" in detail and detail[key] > detail[f"max_{key}"]
    }


def net_meshes(polygons: Sequence[PolygonMeshes], terminals: int) -> Iterator[NetMesh]:
    """The meshes to try for a net, finest first and ungraded last. Every
    polygon moves to the next scale together, and only those whose added cells
    fit :func:`spread_budget` are tried."""
    if terminals < 2:  # No pair to solve, so nothing to resolve or report.
        yield NetMesh([p.levels[-1] for p in polygons])
        return
    budget = spread_budget(terminals)
    limits: frozenset[str] = frozenset()
    if any(p.levels[0] != p.wanted for p in polygons):
        limits |= {"max_cells"}
    tried = None
    for level in range(len(SPREAD_SCALES) + 1):
        lines = [p.levels[level] for p in polygons]
        if lines == tried:
            continue
        if sum(mesh.added for mesh in lines) > budget:
            limits |= {"max_added_cells"}
            continue
        tried = lines
        less = [m for m, p in zip(lines, polygons, strict=True) if m != p.wanted]
        ungraded = sum(mesh.scale is None for mesh in less)
        yield NetMesh(lines, len(less) - ungraded, ungraded, limits, budget)


def validate_inputs(
    roles: list[RoleInput], ports: list[PortInput], landings: list[LandingInput]
) -> dict[str, int]:
    """Role-name -> deck order, raising :class:`ValueError` on caller errors."""
    role_order = {role.name: index for index, role in enumerate(roles)}
    if len(role_order) != len(roles):
        raise ValueError("role names must be unique")
    for port in ports:
        for role_name, _ in port.patches:
            if role_name not in role_order:
                raise ValueError(f"port {port.name!r}: unknown role {role_name!r}")
    for landing in landings:
        for role_name in (landing.lower_role, landing.upper_role):
            if role_name not in role_order:
                raise ValueError(f"landing: unknown role {role_name!r}")
        if landing.cut_area_um2 <= 0:
            raise ValueError("landing cut_area_um2 must be > 0")
    return role_order


def in_plane_resistances(
    grids: Mapping[tuple[str, int], Mapping[tuple[int, int], Any]],
    sheet: Mapping[str, float],
    tied: set[str],
) -> Iterator[tuple[str, str, float]]:
    """``(node, node, ohm)`` for each pair of neighbouring pieces in the grid of
    one ``(role, polygon)``: half a piece from each side. A ``tied`` piece sits
    at its port's potential, so its own half adds nothing."""

    def half(piece: Any, along: int, across: int) -> float:
        return 0.0 if piece.node_id in tied else along / (2.0 * across)

    for (role_name, _), grid in grids.items():
        rs = sheet[role_name]
        for (column, row), piece in checked(grid.items()):
            right = grid.get((column + 1, row))
            if right is not None:
                h = piece.box.height()
                squares = half(piece, piece.box.width(), h)
                squares += half(right, right.box.width(), h)
                yield piece.node_id, right.node_id, rs * squares
            above = grid.get((column, row + 1))
            if above is not None:
                w = piece.box.width()
                squares = half(piece, piece.box.height(), w)
                squares += half(above, above.box.height(), w)
                yield piece.node_id, above.node_id, rs * squares


def boundary_sides(box: kdb.Box, region: kdb.Region) -> list[kdb.Box]:
    """The sides of ``box`` (as zero-width boxes, longest first, ties
    left/right/bottom/top) that lie entirely on ``region``'s outline.

    A contact/via with such a side shared by all its roles attaches along it
    (Stage 3.D4's end-edge ports, issue #2982); one with none is attached by
    its full bounding box instead (issue #4061)."""
    return _sides_on(box, region.merged().edges())


def boundary_lookup(
    regions: Mapping[str, kdb.Region],
) -> Callable[[kdb.Box, str], list[kdb.Box]]:
    """:func:`boundary_sides` by role name, with each role's outline indexed
    once. A side can only lie on outline edges that touch its box, so a cut
    costs the edges around it, not the whole conductor's (issue #12011)."""
    import klayout.db as kdb

    built: dict[str, tuple[kdb.Layout, kdb.Shapes]] = {}

    def sides(box: kdb.Box, role: str) -> list[kdb.Box]:
        if role not in built:
            layout = kdb.Layout()
            shapes = layout.create_cell("OUTLINE").shapes(layout.layer())
            shapes.insert(regions[role].merged().edges())
            built[role] = (layout, shapes)
        near = kdb.Edges()
        for shape in built[role][1].each_touching(kdb.Shapes.SEdges, box):
            near.insert(shape.edge)
        return _sides_on(box, near)

    return sides


def _sides_on(box: kdb.Box, outline: kdb.Edges) -> list[kdb.Box]:
    import klayout.db as kdb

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
