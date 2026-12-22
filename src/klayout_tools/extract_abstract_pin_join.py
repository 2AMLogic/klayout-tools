"""Resolve route trees on separate pads of an abstracted pin after probing."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks.extraction import ExtractionDeck

#: ``own(<probe-layer name>, <top-cell dbu point>)``: does the abstracted
#: instance itself draw conductor on that probe layer under that point?
OwnConductor = Callable[[str, "kdb.Point"], bool]

#: ``probe(<probe layer region>, <top-cell dbu point>)``: the net under that
#: point on that layer, or ``None`` -- :meth:`kdb.LayoutToNetlist.probe_net`'s
#: contract, which every pin access point is resolved through.
PinProbe = Callable[["kdb.Region", "kdb.Point"], "kdb.Net | None"]

#: How many times :class:`NetPolygons` must have answered for one net on one
#: probe layer before it reads that net's polygons back (issue #10077). A rail
#: is probed once per placement of every fill, tap and signal cell on it, so a
#: supply net clears this within its first few instances; a signal net that
#: two or three pins share never does and keeps its plain probes.
_POPULAR_NET_PROBES = 8

#: Side of one :class:`NetPolygons` grid cell, in micrometres.
_PROBE_GRID_UM = 32.0

#: Bound the cost of covering a non-rectilinear polygon. Rectilinear nets
#: can be decomposed exactly into rectangles regardless of vertex count.
_MAX_PROBE_POLYGON_POINTS = 16

#: Bound the number of candidate pieces examined in even a dense grid cell.
_MAX_PROBE_BUCKET_ENTRIES = 32


#: The :func:`_wire_abstract_cells` ``probe_layers`` roles that are **body
#: identity** rather than signal interconnect -- issue #2142.
#:
#: ``nwell``/``tap`` are *field* layers: a well strap or a substrate/guard
#: ring is one electrically continuous shape spanning most of a block, so the
#: net probed off one is the same net for every coordinate it covers. That
#: makes them uniquely dangerous as a *fallback* probe target for an
#: abstracted cell's pin -- every pin whose own conductor happens to miss at
#: its access point lands on the **same** design-wide net, which is exactly
#: the "several of one macro's separately declared pins collapsed onto one
#: net, and that net is a top-level net that is not one of the macro's ports"
#: shape issue #2142 reports. They are therefore probed only when a pin's own
#: declared role *is* that layer (a ``deck.well_label`` pin), never as a
#: cross-layer fallback -- see :func:`_probe_single_abstract_pin_point`.
_BODY_IDENTITY_PROBE_ROLES = frozenset({"nwell", "tap"})

#: Probe role of a ``--abstract-cell-lef`` ``PORT`` box drawn on an n-well
#: layer (issue #8319): a standard cell's n-well body pin (sky130 ``VPB``,
#: gf180mcu ``VNW``). It is probed on the restored ``nwell`` conductor
#: (#2082/#2434) and nowhere else -- never the cross-layer metal fallback,
#: whose first conductor under the LEF box centre is whatever signal happens
#: to cross the well there (the per-instance arbitrariness issue #4363
#: excluded these pins over). A miss leaves the pin unconnected and warned.
LEF_NWELL_BODY_ROLE = "nwell_body"


#: Probe role of a ``--abstract-cell-lef`` ``PORT`` box on a substrate layer
#: (issue #10174): a standard cell's p-well body pin (sky130 ``VNB``). No probe
#: layer carries the name, so the box takes the cross-layer metal fallback to
#: bind its pin but never lands: the conductor under it is another pin's.
LEF_SUBSTRATE_BODY_ROLE = "substrate_body"


def lef_layer_is_substrate(layer: str) -> bool:
    """``True`` for a LEF ``LAYER`` naming a substrate body (#3749, #10174)."""
    return any(tag in layer.lower() for tag in ("pwell", "psub", "subs"))


#: Point roles that probe the ``nwell`` conductor only (LEF n-well box, or
#: text on the deck's ``well_label`` layer).
_NWELL_BODY_POINT_ROLES = frozenset({LEF_NWELL_BODY_ROLE, "nwell"})


def _nwell_bound_pin_names(
    pins: list[tuple[str, list[tuple[Any, str | None]]]], unbound_pins: set[str]
) -> list[str]:
    """Issue #8319: pins that are n-well-bound -- every access point a well
    one (LEF n-well box or ``well_label`` text) and every instance landed on
    the ``nwell`` conductor, never via the cross-layer metal fallback a
    rail-labelled pin takes."""
    return sorted(
        name
        for name, points in pins
        if points
        and name not in unbound_pins
        and all(role in _NWELL_BODY_POINT_ROLES for _point, role in points)
    )


class OwnConductors:
    """Routing conductor one abstracted cell type draws itself (issue #9968).

    A point with no probe role (no PDK layer map, or a LEF layer the map does
    not name) has no declared conductor to land on, so the probe takes the
    lowest conductor under it. That hit is landing evidence only when the
    instance itself draws conductor there on the layer the probe hit: a route
    lands on that pad, whereas a wire merely crossing the footprint on another
    layer leaves the cell's own geometry empty. Queried per point through the
    cell's spatial index, never by flattening the whole cell.
    """

    def __init__(
        self, layout: kdb.Layout, cell: kdb.Cell, deck: ExtractionDeck
    ) -> None:
        self.cell = cell
        self.layers = {
            f"metal{index}": found
            for index, pair in enumerate(deck.metals)
            if (found := layout.find_layer(*pair)) is not None
        }

    def at(self, trans: kdb.ICplxTrans) -> OwnConductor:
        """The :data:`OwnConductor` test for the instance placed at ``trans``."""
        import klayout.db as kdb

        inverse = trans.inverted()

        def covers(name: str, point: kdb.Point) -> bool:
            layer = self.layers.get(name)
            if layer is None:
                return False
            local = inverse * point
            box = kdb.Box(local.x, local.y, local.x + 1, local.y + 1)
            shapes = kdb.Region(self.cell.begin_shapes_rec_touching(layer, box))
            return not shapes.interacting(kdb.Region(box)).is_empty()

        return covers


class NetPolygons:
    """A :data:`PinProbe` that answers a recurring net from its own polygons.

    ``LayoutToNetlist.probe_net`` costs time in proportion to the extracted
    netlist's size, not to the point asked of it (measured in
    ``benchmarks/abstract-cells/README.md``, issue #10077). Every placement
    of a fill or tap cell therefore paid a full probe to be told it sits on
    the same two rails as its neighbours -- and on a flat block of several
    hundred thousand instances those probes are the bulk of the pin-wiring
    pass. Once one net has answered :data:`_POPULAR_NET_PROBES` times on one
    probe layer, its merged polygons on that layer are read back once
    (:meth:`kdb.LayoutToNetlist.shapes_of_net`). Rectilinear polygons are
    indexed as boxes or decomposed into long rectangles. Small polygons of
    any shape are retained, except that a rectilinear ring is split into
    its strips. The resulting pieces are bucketed by the grid cells they
    touch, with a limit on entries per grid cell, so a lookup never tests the
    full geometry of a large notched rail. Short pieces of complex rails,
    complex angled polygons and extra bucket entries are left to the
    direct probe. A point a dbu inside an indexed piece is that net
    without a probe.

    **The answer is the one ``probe_net`` gives.** The polygons are the
    net's own shapes on the same registered layer, in the initial cell's
    frame. A point a whole database unit inside such a polygon has that
    net's shape under it, and every probe layer ``extract.py`` registers is
    connected to itself, so no shape of another net can overlap it there.
    A point less than one database unit inside an indexed piece is left to
    ``probe_net``: the margin also excludes the original polygon's edge,
    where a neighbouring shape could also answer.

    Nothing is inferred from a cell type or a pin name. An island, an open
    supply or a miswired rail resolves through its own net's polygons, or
    misses them and is probed, exactly as before; the polygons of two
    distinct nets never both cover a point.
    """

    def __init__(self, l2n: kdb.LayoutToNetlist, dbu: float) -> None:
        import klayout.db as kdb

        self._kdb = kdb
        self._l2n = l2n
        self._cell = max(1, round(_PROBE_GRID_UM / dbu))
        #: ``(layer, cluster id)`` -> probes answered so far.
        self._counts: dict[tuple[kdb.Region, int], int] = {}
        self._nets: dict[int, kdb.Net] = {}
        #: ``(layer, grid x, grid y)`` -> ``(cluster id, box..., region or None)``.
        self._grid: dict[
            tuple[kdb.Region, int, int],
            list[tuple[int, int, int, int, int, kdb.Region | None]],
        ] = {}

    def __call__(self, region: kdb.Region, point: kdb.Point) -> kdb.Net | None:
        x, y = point.x - 1, point.y - 1
        for owner, left, bottom, right, top, shape in self._grid.get(
            (region, x // self._cell, y // self._cell), ()
        ):
            if left <= x and right >= x + 2 and bottom <= y and top >= y + 2:
                if shape is None:
                    return self._nets[owner]
                box = self._kdb.Region(self._kdb.Box(x, y, x + 2, y + 2))
                if not shape.covering(box).is_empty():
                    return self._nets[owner]

        net = self._l2n.probe_net(region, point)
        if net is None:
            return None
        key = (region, net.cluster_id)
        count = self._counts.get(key, 0) + 1
        self._counts[key] = count
        if count == _POPULAR_NET_PROBES:
            self._index(region, net)
        return net

    def _index(self, region: kdb.Region, net: kdb.Net) -> None:
        kdb = self._kdb
        shapes = kdb.Shapes()
        self._l2n.shapes_of_net(net, region, True, shapes)
        self._nets[net.cluster_id] = net
        for polygon in kdb.Region(shapes).merged().each():
            for piece in _probe_pieces(polygon, self._cell):
                box = piece.bbox()
                entry = (
                    net.cluster_id,
                    box.left,
                    box.bottom,
                    box.right,
                    box.top,
                    None if piece.is_box() else kdb.Region(piece),
                )
                cell = self._cell
                for cx in range(box.left // cell, box.right // cell + 1):
                    for cy in range(box.bottom // cell, box.top // cell + 1):
                        # A non-box piece joins only the buckets it reaches:
                        # one around an empty interior stays out of it.
                        if not piece.is_box() and not piece.touches(
                            kdb.Box(
                                cx * cell, cy * cell, (cx + 1) * cell, (cy + 1) * cell
                            )
                        ):
                            continue
                        bucket = self._grid.setdefault((region, cx, cy), [])
                        if len(bucket) < _MAX_PROBE_BUCKET_ENTRIES:
                            bucket.append(entry)


def _probe_pieces(
    polygon: kdb.Polygon, cell: int
) -> Sequence[kdb.Polygon | kdb.SimplePolygon]:
    """Return pieces with a bounded vertex count for cached containment.

    A rectilinear rail with tap stubs decomposes exactly into boxes. Cache
    the long strips that many pins can land on. Omitting pieces shorter than
    a grid cell keeps the stubs from filling every bucket with tiny boxes.
    Angled polygons can have rounding at trapezoid edges, so only small
    original polygons are indexed in that case.

    A rectilinear polygon with holes -- a supply ring around the core --
    is decomposed into its strips even when it is small: kept whole it
    would need a containment test at every point it encloses (#10077).
    Every strip of a small ring is kept, and only the long ones otherwise.
    :meth:`NetPolygons._index` also enters a piece kept whole only in the
    buckets it touches, which keeps an angled ring or a ring with a gap
    out of its empty interior.
    """
    box = polygon.bbox()
    small = polygon.num_points() <= _MAX_PROBE_POLYGON_POINTS
    if small and (polygon.holes() == 0 or not polygon.is_rectilinear()):
        return [polygon]
    if not polygon.is_rectilinear():
        return []
    mode = (
        polygon.TD_htrapezoids
        if box.width() >= box.height()
        else polygon.TD_vtrapezoids
    )
    return [
        piece
        for piece in polygon.decompose_trapezoids(mode)
        if small or max(piece.bbox().width(), piece.bbox().height()) >= cell
    ]


def _probe_single_abstract_pin_point(
    l2n: kdb.LayoutToNetlist,
    point: kdb.Point,
    role: str | None,
    probe_layers: list[tuple[str, kdb.Region]],
    own: OwnConductor | None = None,
    probe: PinProbe | None = None,
) -> tuple[kdb.Net | None, bool]:
    """Probe one access point and return its net and landing flag.

    Each point carries its own label or fragment layer (#2142). A macro can
    label the same pin on several layers. Probe the declared layer first.
    A hit there returns ``(net, True)`` and supplies landing evidence for
    :meth:`AbstractPinJoins.record` (#7561). A LEF point has no translated
    GDS layer without a PDK layer map; ``role`` is then ``None`` and the first
    conductor the bottom-up scan finds lands only where ``own`` reports the
    instance's own conductor (:class:`OwnConductors`, #9968). A substrate box
    (:data:`LEF_SUBSTRATE_BODY_ROLE`) takes that fallback too but never lands
    (#10174); any other cross-layer hit returns ``(net, False)``.

    ``probe`` is the :data:`PinProbe` every layer is asked through --
    :class:`NetPolygons` under :func:`_wire_abstract_cells` (#10077), which
    answers a recurring net from its polygons and otherwise ``probe_net``.
    ``None`` asks ``l2n.probe_net`` directly.

    **The cross-layer fallback never reaches ``nwell``/``tap``** unless one
    of them *is* this point's own ``role`` (a ``deck.well_label`` pin) --
    :data:`_BODY_IDENTITY_PROBE_ROLES`. Those are field layers whose probed
    net is the same design-wide net at every coordinate a well strap or
    guard/substrate ring covers, so using one as a "nothing else is here"
    fallback answer binds *every* pin that misses its own conductor onto the
    same foreign net at once -- the collapse issue #2142 reports, and the
    residual half of the exposure PR #622's review only reordered
    ``probe_layers`` for. A point with nothing but well/tap under it now
    resolves to ``None`` instead, which :func:`_wire_abstract_cells` already
    reports as a per-instance "no conductor found at its resolved access
    point" warning rather than silently shorting the pin into a rail.

    A :data:`LEF_NWELL_BODY_ROLE` point (a LEF n-well body pin, issue
    #8319) probes the ``nwell`` conductor only and has no fallback at all.

    If every eligible layer misses, return ``(None, False)``.
    :func:`_probe_abstract_pin_net` ranks hits across the pin's points (#1181).
    """
    probe = probe or l2n.probe_net
    declared_role = "nwell" if role == LEF_NWELL_BODY_ROLE else role
    if declared_role is not None:
        for name, region in probe_layers:
            if name == declared_role:
                net = probe(region, point)
                if net is not None:
                    return net, True
    if role == LEF_NWELL_BODY_ROLE:
        return None, False
    for name, region in probe_layers:
        if name in _BODY_IDENTITY_PROBE_ROLES and name != role:
            continue
        net = probe(region, point)
        if net is not None:
            return net, role is None and own is not None and own(name, point)
    return None, False


class AbstractPinJoins:
    """Remember extracted cluster IDs so no probe refers to an absorbed net.

    Each group records which candidates landed on an access point's declared
    conductor. A join involving an anonymous route requires a landing on both
    sides. A cross-layer probe can hit an unrelated wire over the pad.
    """

    def __init__(self, l2n: kdb.LayoutToNetlist | None = None) -> None:
        #: Per instance name, the :class:`OwnConductors` test for its probes.
        self.own: dict[str, OwnConductor] = {}
        #: The :data:`PinProbe` every pin point is asked through: a
        #: class:`NetPolygons` on ``l2n`` (#10077), or ``None`` for
        #: ``l2n.probe_net`` itself.
        self.probe: PinProbe | None = (
            NetPolygons(l2n, l2n.internal_layout().dbu) if l2n is not None else None
        )
        self.groups: list[tuple[str, str, list[int], frozenset[int]]] = []
        self.nets: dict[int, kdb.Net] = {}
        self.parents: dict[int, int] = {}
        self.def_names: dict[int, set[str]] = {}

    def record(
        self,
        instance: str,
        pin: str,
        winner: kdb.Net,
        candidates: dict[int, kdb.Net],
        landed: frozenset[int] | set[int] = frozenset(),
    ) -> None:
        """Remember one pin's candidate nets and which of their probes
        resolved on the access point's own declared conductor (``landed``,
        a subset of ``candidates``' keys). With no landings, only pairs
        sharing an explicit net name can be joined."""
        if len(candidates) > 1:
            self.nets.update(candidates)
            others = [key for key in candidates if key != winner.cluster_id]
            self.groups.append(
                (instance, pin, [winner.cluster_id, *others], frozenset(landed))
            )

    def read_def_names(
        self,
        l2n: kdb.LayoutToNetlist,
        layers: list[tuple[str, kdb.Region]],
        probes: dict[str, list[tuple[int, kdb.Point]]],
    ) -> None:
        """Recover DEF identity even when a different island owns the SPICE name."""
        if not self.groups:
            return
        for name, points in probes.items():
            for metal, point in points:
                net = l2n.probe_net(layers[metal][1], point)
                if net is not None and net.cluster_id in self.nets:
                    self.def_names.setdefault(net.cluster_id, set()).add(name)

    def _names(self, key: int) -> set[str]:
        names = self.def_names.get(key, set())
        name = self.nets[key].name
        return names | {name} if name else names

    def _root(self, key: int) -> int:
        path = []
        while key in self.parents:
            path.append(key)
            key = self.parents[key]
        for item in path:
            self.parents[item] = key
        return key

    def apply(self, circuit: kdb.Circuit) -> list[str]:
        # A single bare pad with no other pin, device or name has no route
        # tree in the emitted netlist. A common candidate of two different
        # pin groups can connect the groups even when neither chose it first.
        uses = Counter(key for _, _, keys, _landed in self.groups for key in keys)
        routed = {
            key
            for key, net in self.nets.items()
            if self._names(key)
            or net.subcircuit_pin_count()
            or net.terminal_count()
            or uses[key] > 1
        }
        joined: list[str] = []
        conflicts: list[str] = []
        unsupported: list[str] = []
        for instance, pin, keys, landed in self.groups:
            root = self._root(keys[0])
            for key in keys[1:]:
                other = self._root(key)
                if root == other or key not in routed:
                    continue
                winner, loser = self.nets[root], self.nets[other]
                pair = (
                    f"{instance}.{pin}: {winner.expanded_name()} and "
                    f"{loser.expanded_name()}"
                )
                root_names = self._names(root)
                other_names = self._names(other)
                names = root_names | other_names
                if len(names) > 1:
                    conflicts.append(f"{instance}.{pin}: {', '.join(sorted(names))}")
                    continue
                # Landing evidence belongs to the pads of this instance,
                # even if an earlier join changed their net representatives.
                if root_names.isdisjoint(other_names) and not (
                    keys[0] in landed and key in landed
                ):
                    unsupported.append(pair)
                    continue
                circuit.join_nets(winner, loser)
                self.parents[other] = root
                self.def_names[root] = names
                joined.append(pair)
        warnings = []
        if joined:
            warnings.append(
                "--abstract-cells joined routed pads of the same pin: "
                + "; ".join(joined)
            )
        if conflicts:
            warnings.append(
                "--abstract-cells pin pads have conflicting net names, kept separate: "
                + "; ".join(conflicts)
            )
        if unsupported:
            warnings.append(
                "--abstract-cells pin pads without connection evidence, "
                "kept separate: " + "; ".join(unsupported)
            )
        return warnings


def tied_instances(
    wired: list[tuple[kdb.SubCircuit, dict[str, int]]],
) -> list[tuple[str, str, str, list[str], int]]:
    """Read final connectivity after KLayout transfers absorbed nets' pins."""
    tied = []
    for instance, pins in wired:
        by_net: dict[str, list[str]] = {}
        for name, pin_id in pins.items():
            net = instance.net_for_pin(pin_id)
            by_net.setdefault(net.expanded_name(), []).append(name)
        for net_name, names in by_net.items():
            if len(names) > 1:
                tied.append(
                    (
                        instance.name,
                        instance.circuit_ref().name,
                        net_name,
                        names,
                        len(pins),
                    )
                )
    return tied
