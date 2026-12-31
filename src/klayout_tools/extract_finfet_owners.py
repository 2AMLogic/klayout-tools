"""Which FinFET card terminals the drawn geometry joins to each V0.

An ASAP7 source, drain or gate reaches metal through local interconnect (SDT,
LISD, LIG) that the parasitics deck has no resistance for, so the resistance
graph sees only the V0s. A body reaches them through its n-well and an N+ tap.
A card can attach to a written network only at a V0 its own geometry is joined
to; placement does not show which one that is.

In network mode each device records a point on the shape of every finger's S,
D and G, because a merged device keeps the extractor's terminal shapes for one
finger alone. Ordinary extraction records nothing.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from functools import partial
from typing import TYPE_CHECKING, Any

from ._time_budget import checked
from ._unionfind import UnionFind
from .extract_graph_mos import graph_port_name, mos_contact_owners

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence

    import klayout.db as kdb

    from .decks.finfet import FinFETExtractionDeck
    from .extract_network_mapping import PortOwner

#: Device properties: the finger count, then per finger a list
#: ``[Sx, Sy, Dx, Dy, Gx, Gy]`` in um, in the device's own frame
#: (``Device.trans`` places it in the cell). One property per finger keeps a
#: merge from rewriting the points already held.
_COUNT_PROPERTY = "klt_finfet_fingers"
_FINGER_PROPERTY = "klt_finfet_finger_"
_POINT_OFFSET = {"S": 0, "D": 2, "G": 4}
_SOURCE_DRAIN_LAYERS = ("nsd", "psd")
_GATE_LAYERS = ("gate",)
#: The well, and the diffusion that taps it (N+ in the n-well).
_WELL, _TAP = "well", "nsd"


def record_terminal_points(
    device: kdb.Device,
    dbu: float,
    source: kdb.Polygon,
    drain: kdb.Polygon,
    gate: kdb.Polygon,
) -> None:
    """Keep one boundary point of each terminal shape of ``device``'s finger."""
    points = [next(iter(shape.each_point_hull())) for shape in (source, drain, gate)]
    device.set_property(_COUNT_PROPERTY, 1)
    device.set_property(
        _FINGER_PROPERTY + "0",
        [value * dbu for point in points for value in (point.x, point.y)],
    )


def _fingers(device: kdb.Device) -> Iterator[list[float]]:
    for index in range(device.property(_COUNT_PROPERTY) or 0):
        yield device.property(_FINGER_PROPERTY + str(index))


def terminal_points(device: kdb.Device, terminal: str) -> list[kdb.DPoint]:
    """Cell coordinates (um) of the recorded points of ``terminal``'s fingers."""
    import klayout.db as kdb

    at = _POINT_OFFSET[terminal]
    return [
        device.trans * kdb.DPoint(finger[at], finger[at + 1])
        for finger in _fingers(device)
    ]


def merge_terminal_points(a: kdb.Device, b: kdb.Device, *, swapped: bool) -> None:
    """Give ``a`` the finger points of ``b``, whose S and D may be reversed.
    Only ``b``'s fingers are written; without recorded points, nothing is."""
    import klayout.db as kdb

    count = a.property(_COUNT_PROPERTY)
    if count is None:
        return
    order = ("D", "S", "G") if swapped else ("S", "D", "G")
    into_a = a.trans.inverted() * b.trans
    for finger in _fingers(b):
        moved = [
            into_a * kdb.DPoint(finger[at], finger[at + 1])
            for at in (_POINT_OFFSET[name] for name in order)
        ]
        a.set_property(
            _FINGER_PROPERTY + str(count),
            [value for point in moved for value in (point.x, point.y)],
        )
        count += 1
    a.set_property(_COUNT_PROPERTY, count)


def _interconnect_joins(deck: FinFETExtractionDeck) -> set[frozenset[str]]:
    """The deck's layer connections below metal 1, as ``extract_finfet`` makes
    them. The well is left out: it is not an ideal conductor, so it joins no
    two tap conductors; bodies are traced through it separately."""
    contact = "lisd" if deck.sd_contact is None else "sd_contact"
    pairs = [(layer, contact) for layer in _SOURCE_DRAIN_LAYERS]
    pairs += [(contact, "lisd"), ("gate", "lig"), ("lisd", "v0"), ("lig", "v0")]
    if deck.lig_lisd_connected:
        pairs.append(("lig", "lisd"))
    return {frozenset(pair) for pair in pairs}


def _touching(
    pieces: list[tuple[str, kdb.Polygon]], joins: set[frozenset[str]]
) -> Iterator[tuple[int, int]]:
    """Index pairs of connected pieces, by a left-to-right sweep."""
    import klayout.db as kdb

    boxes = [polygon.bbox() for _, polygon in pieces]
    active: list[int] = []
    for i in checked(sorted(range(len(pieces)), key=lambda i: boxes[i].left)):
        active = [j for j in active if boxes[j].right >= boxes[i].left]
        layer, polygon = pieces[i]
        for j in active:
            other_layer, other = pieces[j]
            if (
                frozenset((layer, other_layer)) in joins
                and boxes[i].touches(boxes[j])
                and not kdb.Region(polygon).interacting(kdb.Region(other)).is_empty()
            ):
                yield i, j
        active.append(i)


def _point_lookup(
    pieces: Sequence[tuple[str, kdb.Polygon]], layers: tuple[str, ...]
) -> Callable[[kdb.Point], Iterator[int]]:
    """Find the pieces of ``layers`` that hold a point, edges included."""
    import klayout.db as kdb

    held = sorted(
        (
            (polygon.bbox(), i, polygon)
            for i, (name, polygon) in enumerate(pieces)
            if name in layers
        ),
        key=lambda item: item[0].left,
    )
    lefts = [box.left for box, _, _ in held]
    widest = max((box.width() for box, _, _ in held), default=0)

    def at(point: kdb.Point) -> Iterator[int]:
        probe = kdb.Region(kdb.Box(point.x - 1, point.y - 1, point.x + 1, point.y + 1))
        first = bisect_left(lefts, point.x - widest)
        for box, i, polygon in held[first : bisect_right(lefts, point.x)]:
            if (
                box.contains(point)
                and not probe.interacting(kdb.Region(polygon)).is_empty()
            ):
                yield i

    return at


def _net_polygons(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, names: Sequence[str]
) -> list[tuple[str, kdb.Polygon]]:
    """``(layer name, polygon)`` of ``net`` on each registered layer of ``names``."""
    registered = l2n.layer_names()
    return [
        (name, polygon)
        for name in names
        if name in registered
        for polygon in checked(
            l2n.polygons_of_net(net, l2n.layer_index(name)).merged().each()
        )
    ]


def _body_lookup(
    wells: Sequence[tuple[str, kdb.Polygon]],
    pieces: Sequence[tuple[str, kdb.Polygon]],
    conductors: UnionFind,
    landings: Mapping[Any, list[str]],
) -> Callable[[kdb.Point], set[Any]]:
    """Find the tap conductors with a V0 on the well island under a point."""
    taps = [i for i, (name, _) in enumerate(pieces) if name == _TAP]
    joined = [*wells, *(pieces[i] for i in taps)]
    tapped: dict[int, set[Any]] = {}
    for pair in _touching(joined, {frozenset((_WELL, _TAP))}):
        island, tap = sorted(pair)
        root = conductors.find(taps[tap - len(wells)])
        if root in landings:
            tapped.setdefault(island, set()).add(root)
    island_at = _point_lookup(wells, (_WELL,))

    def at(point: kdb.Point) -> set[Any]:
        return {root for i in island_at(point) for root in tapped.get(i, ())}

    return at


def _terminal_roots(
    points: Sequence[kdb.Point],
    reach: Callable[[kdb.Point], Iterable[Any]],
    *,
    one_per_finger: bool,
) -> set[Any]:
    """Conductors the fingers of one terminal reach. A body is resistive well up
    to its tap, so with ``one_per_finger`` a finger that reaches no tap, or two
    separate ones, leaves the whole terminal unverified (an empty set)."""
    found: set[Any] = set()
    for point in points:
        roots = set(reach(point))
        if one_per_finger and len(roots) != 1:
            return set()
        found |= roots
    return found


def finfet_contact_owners(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: FinFETExtractionDeck,
    cuts: kdb.Region,
    dbu: float,
    unverified: set[tuple[int, int]] | None = None,
) -> list[PortOwner]:
    """Claim each V0 of ``cuts`` for every MOS S, D, G or B of ``net`` that the
    drawn geometry joins to it: S, D and G through the local interconnect, B
    through its well and a physical tap. Terminal mapping refuses a V0 with two
    claims: which card it feeds cannot be established. A MOS terminal that
    reaches no V0 this way is added to ``unverified`` as ``(device id,
    terminal id)``, so that mapping does not place its card by distance. One V0
    alone leaves no choice to make: no claim, and nothing unverified."""
    import klayout.db as kdb

    if cuts.count() < 2:
        return []
    joins = _interconnect_joins(deck)
    pieces = _net_polygons(l2n, net, sorted({name for pair in joins for name in pair}))
    conductors = UnionFind(range(len(pieces)))
    for i, j in _touching(pieces, joins):
        conductors.union(i, j)

    landings: dict[Any, list[str]] = {}
    via_at = _point_lookup(pieces, ("v0",))
    for cut in checked(cuts.each()):
        port = graph_port_name("via", cut.bbox(), dbu)
        for i in via_at(next(iter(cut.each_point_hull()))):
            landings.setdefault(conductors.find(i), []).append(port)

    def joined_at(layers: tuple[str, ...]) -> Callable[[kdb.Point], Iterator[Any]]:
        piece_at = _point_lookup(pieces, layers)
        return lambda point: (
            root for i in piece_at(point) if (root := conductors.find(i)) in landings
        )

    diffusion = joined_at(_SOURCE_DRAIN_LAYERS)
    reach = {
        "S": diffusion,
        "D": diffusion,
        "G": joined_at(_GATE_LAYERS),
        # The channel points (recorded as G) lie in the body's well.
        "B": _body_lookup(
            _net_polygons(l2n, net, (_WELL,)), pieces, conductors, landings
        ),
    }
    owners: list[PortOwner] = []
    for ref in checked(net.each_terminal()):
        terminal = ref.terminal_def().name
        device = ref.device()
        if device.property(_COUNT_PROPERTY) is None:
            continue  # a resistor or capacitor owns its ports elsewhere
        points = [
            kdb.Point(round(where.x / dbu), round(where.y / dbu))
            for where in terminal_points(device, "G" if terminal == "B" else terminal)
        ]
        roots = _terminal_roots(points, reach[terminal], one_per_finger=terminal == "B")
        if not roots and unverified is not None:
            unverified.add((device.id(), ref.terminal_id()))
        owners.extend(
            (device.id(), ref.terminal_id(), port)
            for root in sorted(roots)
            for port in landings[root]
        )
    return owners


def contact_owner_rule(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    finfet: FinFETExtractionDeck | None,
    dbu: float,
    unverified: set[tuple[int, int]],
) -> Callable[[kdb.Region], list[PortOwner]]:
    """The contact ownership rule of ``net``'s deck: ``finfet``, or planar."""
    if finfet is None:
        return partial(mos_contact_owners, l2n, net, dbu=dbu)
    return partial(
        finfet_contact_owners, l2n, net, finfet, dbu=dbu, unverified=unverified
    )
