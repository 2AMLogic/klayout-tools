"""Where each resistance-graph terminal sits, and the drawn-resistor
terminal convention (issue #11573).

A drawn resistor's body is cut out of its conductor, so the graph finds the
device at the body's cut edge: a ``device@`` port on the head conductor,
the **body-edge** convention. Every ampere reaching that port crosses the
device's own head, and the head's contact when it has one. A compact model
whose card already carries that end term -- the deck entries
:attr:`~klayout_tools.decks.ResistorDevice.fixed_offset_ohm` /
``end_term_ohm_um`` give one (issues #518, #2652) -- would then count it
twice. For those devices :class:`ResistorEnds` puts the port on the
conductor the head's contact lands on instead, the **contacted-end**
convention, and the head and the contact are left to the model.

The device's registered body identifies its own face on the terminal
conductor, including when several cards share that conductor. Its landing
includes the cuts on the local overlap of head and routed conductor.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from ._time_budget import checked

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .extract_graph_mos import DevicePort
    from .extract_resistance_graph import PortInput

#: Per-terminal ``site`` values of ``resistance_graph.terminal_details[]``.
BODY_EDGE = "resistor_body_edge"
CONTACTED_END = "resistor_contacted_end"
DEVICE_FACE = "device_face"
_SITES = {"device": DEVICE_FACE, "via": "via", "pin": "pin", "plate": "plate"}


def end_term_resistor_classes(extraction_deck: ExtractionDeck) -> frozenset[str]:
    """The deck's drawn-resistor classes whose card value carries the compact
    model's end term, so the net must not add the head and contact again."""
    return frozenset(
        resistor.name
        for resistor in extraction_deck.resistors
        if resistor.fixed_offset_ohm or resistor.end_term_ohm_um
    )


def resistor_terminal_note(apply_resistor_fixed_offset: bool) -> str:
    """Describe the graph boundary and where this run accounts for the end term."""
    correction = (
        "applied to the extracted device resistance"
        if apply_resistor_fixed_offset
        else "deferred for a downstream consumer. The extracted device resistance "
        "contains the uncorrected body value"
    )
    return (
        "drawn-resistor terminals with a deck end term sit on the routed conductor "
        "at their head contacts where available "
        "(resistance_graph.terminal_details[].site). "
        f"The graph excludes the device end term. Its correction is {correction}."
    )


def has_contacted_end(parasitics_report: Mapping[str, Any]) -> bool:
    """Whether any net's graph has a terminal at a contacted end."""
    return any(
        detail.get("site") == CONTACTED_END
        for entry in parasitics_report.get("nets") or []
        for detail in (entry.get("resistance_graph") or {}).get("terminal_details")
        or []
    )


def resistor_terminal_rule(applied: bool) -> dict[str, str] | None:
    """The ``klt pex`` echo of the convention rule, present only when
    ``applied`` (some terminal sits at a contacted end)."""
    if not applied:
        return None
    return {"default": "body_edge", "card_end_term": "contacted_end"}


def _box_distance(a: kdb.Box, b: kdb.Box) -> float:
    """The Euclidean distance between two boxes (``0.0`` when they touch)."""
    dx = max(0, a.left - b.right, b.left - a.right)
    dy = max(0, a.bottom - b.top, b.bottom - a.top)
    return math.hypot(dx, dy)


def _key(box: kdb.Box) -> tuple[int, int, int, int]:
    return (box.left, box.bottom, box.right, box.top)


def index_resistor_bodies(
    bodies: Mapping[str, kdb.Region],
) -> dict[tuple[str, int, int], kdb.Polygon]:
    """Index the recognised bodies by the placement stamped by KLayout's
    resistor extractor (bounding-box centre, as for resistor bend models)."""
    return {
        (name, body.bbox().center().x, body.bbox().center().y): body
        for name, region in bodies.items()
        for body in region.merged().each()
    }


@dataclass
class ResistorHead:
    ref: kdb.NetTerminalRef
    role: str
    region: kdb.Region
    faces: tuple[kdb.Box, ...]
    has_end_term: bool


def resistor_heads(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    dbu: float,
    bodies: Mapping[tuple[str, int, int], kdb.Polygon],
    classes: frozenset[str],
) -> list[ResistorHead]:
    """Intersect each terminal conductor with its own device's body boundary."""
    import klayout.db as kdb

    from .extract_graph_mos import edge_boxes

    if not bodies:
        return []
    heads = []
    for ref in checked(net.each_terminal()):
        dev = ref.device()
        name = dev.device_class().name
        center = dev.trans.disp
        body = bodies.get((name, round(center.x / dbu), round(center.y / dbu)))
        if body is None or ref.terminal_def().name not in ("A", "B"):
            continue
        boundary = kdb.Region(body).edges()
        for index, region in l2n.shapes_of_terminal(ref).items():
            region = region.merged()
            faces = tuple(sorted(edge_boxes(region.edges() & boundary), key=_key))
            if faces:
                heads.append(
                    ResistorHead(
                        ref, l2n.layer_name(index), region, faces, name in classes
                    )
                )
    return heads


class GraphCut(NamedTuple):
    """Physical cut polygon and its modelled patch on the neighbouring roles."""

    polygon: kdb.Polygon
    lower: str | None
    upper: str | None
    patch: kdb.Box

    def routed_role(self, role: str) -> str | None:
        if self.lower == role:
            return self.upper
        if self.upper == role:
            return self.lower
        # SG13G2 and similar decks price Metal1 but omit head poly.
        if self.lower is None and self.upper == "metal0" and role == "poly":
            return self.upper
        return None


class _Candidate(NamedTuple):
    distance: float
    cut: GraphCut
    routed: str


def _nearest_head(
    cut: GraphCut, heads: Sequence[ResistorHead]
) -> tuple[int, _Candidate] | None:
    """Assign a physical cut to the uniquely nearest face on its conductor."""
    import klayout.db as kdb

    box = cut.polygon.bbox()
    probe = kdb.Region(cut.polygon)
    candidates = []
    for i, head in enumerate(heads):
        routed = cut.routed_role(head.role)
        if routed is None or not box.overlaps(head.region.bbox()):
            continue
        if (head.region & probe).is_empty():
            continue
        distance = min(_box_distance(face, box) for face in head.faces)
        candidates.append((distance, i, routed))
    candidates.sort()
    if not candidates or (len(candidates) > 1 and candidates[1][0] == candidates[0][0]):
        return None
    distance, i, routed = candidates[0]
    return i, _Candidate(distance, cut, routed)


def _head_contacts(
    head: ResistorHead,
    candidates: Sequence[_Candidate],
    conductors: Mapping[str, kdb.Region],
) -> list[_Candidate]:
    """Include the whole contacted pad, leaving remote routing contacts in place."""
    import klayout.db as kdb

    if not candidates:
        return []
    nearest = min(c.distance for c in candidates)
    seeds: dict[str, kdb.Region] = {}
    for c in candidates:
        if c.distance == nearest:
            seeds.setdefault(c.routed, kdb.Region()).insert(c.cut.polygon)
    pads = {
        role: (head.region & conductors[role]).merged().overlapping(seed)
        for role, seed in seeds.items()
    }
    return [
        c
        for c in candidates
        if c.routed in pads
        and not (pads[c.routed] & kdb.Region(c.cut.polygon)).is_empty()
    ]


@dataclass
class ResistorEnds:
    ports: list[DevicePort] = field(default_factory=list)
    replaced: set[tuple[str, str]] = field(default_factory=set)
    sites: dict[str, str] = field(default_factory=dict)

    def site_of(self, name: str) -> str:
        kind = name.replace(":", "@").split("@", 1)[0]
        return self.sites.get(name, _SITES.get(kind, kind))


def resistor_ends(
    heads: Sequence[ResistorHead],
    cuts: Sequence[GraphCut],
    conductors: Mapping[str, kdb.Region],
    dbu: float,
) -> ResistorEnds:
    """Replace each owned face and any one-sided contacts by one card terminal."""
    from .extract_graph_mos import graph_port_name
    from .extract_resistance_graph import PortInput

    ends = ResistorEnds()
    by_head: dict[int, list[_Candidate]] = {}
    if any(head.has_end_term for head in heads):
        for cut in checked(cuts):
            owner = _nearest_head(cut, heads)
            if owner is not None:
                i, candidate = owner
                by_head.setdefault(i, []).append(candidate)
    for i, head in enumerate(checked(heads)):
        names = [graph_port_name("device", face, dbu) for face in head.faces]
        ends.sites.update(dict.fromkeys(names, BODY_EDGE))
        owned = (
            _head_contacts(head, by_head.get(i, []), conductors)
            if head.has_end_term
            else []
        )
        if not owned:
            continue
        ends.replaced.update((name, head.role) for name in names)
        patches = []
        for _, cut, routed in owned:
            patches.append((routed, cut.patch))
            if cut.lower is None:
                ends.replaced.add(
                    (graph_port_name("via", cut.polygon.bbox(), dbu), routed)
                )
        port = PortInput(
            names[0], tuple(sorted(patches, key=lambda p: (p[0], _key(p[1]))))
        )
        ends.ports.append((port, head.ref))
        ends.sites[port.name] = CONTACTED_END
    return ends


def terminal_details(
    terminals: Sequence[str], ports: Sequence[PortInput], ends: ResistorEnds
) -> list[dict[str, Any]]:
    """``terminal_details[]`` parallel to ``terminals``: the site of each
    terminal and the conductor roles its patches sit on."""
    by_name = {port.name: port for port in ports}
    return [
        {
            "name": name,
            "site": ends.site_of(name),
            "roles": sorted({role for role, _box in by_name[name].patches}),
        }
        for name in terminals
    ]
