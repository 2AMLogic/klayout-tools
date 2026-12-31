"""Which FinFET card terminals the drawn local interconnect joins to each V0.

An ASAP7 source, drain or gate reaches metal through local interconnect (SDT,
LISD, LIG) that the parasitics deck has no resistance for, so the resistance
graph sees only the V0s. A card can attach to a written network only at a V0
its own geometry is joined to; placement does not show which one that is.

Each device records a point on the shape of every finger's S, D and G, because
a merged device keeps the extractor's terminal shapes for one finger alone.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING, Any

from ._time_budget import checked
from ._unionfind import UnionFind
from .extract_graph_mos import graph_port_name

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    import klayout.db as kdb

    from .decks.finfet import FinFETExtractionDeck
    from .extract_network_mapping import PortOwner

#: Device property prefix; the value is a list of ``[x, y]`` points in um, in
#: the device's own frame (``Device.trans`` places it in the cell).
_POINTS_PROPERTY = "klt_finfet_points_"
_SOURCE_DRAIN_LAYERS = ("nsd", "psd")
_GATE_LAYERS = ("gate",)


def record_terminal_points(
    device: kdb.Device, dbu: float, **shapes: kdb.Polygon
) -> None:
    """Keep one boundary point of each terminal's shape on ``device``."""
    for name, shape in shapes.items():
        point = next(iter(shape.each_point_hull()))
        device.set_property(_POINTS_PROPERTY + name, [[point.x * dbu, point.y * dbu]])


def terminal_points(device: kdb.Device, terminal: str) -> list[kdb.DPoint]:
    """Cell coordinates (um) of the recorded points of ``terminal``'s fingers."""
    import klayout.db as kdb

    return [
        device.trans * kdb.DPoint(x, y)
        for x, y in device.property(_POINTS_PROPERTY + terminal) or []
    ]


def merge_terminal_points(a: kdb.Device, b: kdb.Device, *, swapped: bool) -> None:
    """Give ``a`` the finger points of ``b``, whose S and D may be reversed."""
    theirs = {"S": "D", "D": "S"} if swapped else {}
    into_a = a.trans.inverted()
    for name in ("S", "D", "G"):
        held = a.property(_POINTS_PROPERTY + name) or []
        added = [into_a * p for p in terminal_points(b, theirs.get(name, name))]
        a.set_property(_POINTS_PROPERTY + name, held + [[p.x, p.y] for p in added])


def _interconnect_joins(deck: FinFETExtractionDeck) -> set[frozenset[str]]:
    """The deck's layer connections below metal 1, as ``extract_finfet`` makes
    them (the well carries no signal between a card's terminals)."""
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


def finfet_contact_owners(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: FinFETExtractionDeck,
    cuts: kdb.Region,
    dbu: float,
) -> list[PortOwner]:
    """Claim each V0 of ``cuts`` for every MOS S, D or G of ``net`` that the
    local interconnect joins to it. Terminal mapping refuses a V0 with two
    claims: which card it feeds cannot be established. One V0 alone leaves no
    choice to make, and gets no claim."""
    import klayout.db as kdb

    if cuts.count() < 2:
        return []
    joins = _interconnect_joins(deck)
    registered = l2n.layer_names()
    pieces: list[tuple[str, kdb.Polygon]] = [
        (name, polygon)
        for name in sorted({name for pair in joins for name in pair})
        if name in registered
        for polygon in checked(
            l2n.polygons_of_net(net, l2n.layer_index(name)).merged().each()
        )
    ]
    conductors = UnionFind(range(len(pieces)))
    for i, j in _touching(pieces, joins):
        conductors.union(i, j)

    landings: dict[Any, list[str]] = {}
    via_at = _point_lookup(pieces, ("v0",))
    for cut in checked(cuts.each()):
        port = graph_port_name("via", cut.bbox(), dbu)
        for i in via_at(next(iter(cut.each_point_hull()))):
            landings.setdefault(conductors.find(i), []).append(port)

    shape_at = {
        "S": _point_lookup(pieces, _SOURCE_DRAIN_LAYERS),
        "G": _point_lookup(pieces, _GATE_LAYERS),
    }
    shape_at["D"] = shape_at["S"]
    owners: list[PortOwner] = []
    for ref in checked(net.each_terminal()):
        terminal = ref.terminal_def().name
        device = ref.device()
        roots = {
            conductors.find(i)
            for where in terminal_points(device, terminal)
            for i in shape_at[terminal](
                kdb.Point(round(where.x / dbu), round(where.y / dbu))
            )
        }
        owners.extend(
            (device.id(), ref.terminal_id(), port)
            for root in sorted(roots)
            for port in landings.get(root, ())
        )
    return owners
