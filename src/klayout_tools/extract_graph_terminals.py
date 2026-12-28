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

The device's contact is the modelled landing nearest the body edge among
the cuts that touch the conductor KLayout recorded for the terminal
(``shapes_of_terminal``: the whole conductor region at the body face, a
poly route leaving the head included). Landings farther away stay on the
path. A terminal with no modelled landing at its head keeps ``body_edge``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .extract_resistance_graph import LandingInput, PortInput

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


#: The additive ``parasitics.model.resistor_terminal`` disclosure (issue
#: #11573), set on the report when some drawn-resistor terminal sits at a
#: contacted end.
RESISTOR_TERMINAL_MODEL_NOTE = (
    "drawn-resistor terminals sit at the contacted end (the conductor the "
    "head's contact lands on; head poly and contact left to the device "
    "card) for every device class whose card carries the compact model's "
    "end term (ResistorDevice fixed_offset_ohm / end_term_ohm_um), and at "
    "the body edge for every other device; per net: "
    "resistance_graph.terminal_details[].site"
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


def _resistor_heads(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, drawn_of: Mapping[str, kdb.Region | None]
) -> list[tuple[Any, str, kdb.Region]]:
    """``(terminal ref, role, conductor region)`` of every drawn-resistor
    terminal on ``net`` whose recorded conductor is a role the graph drew."""
    import klayout.db as kdb

    heads = []
    for ref in net.each_terminal():
        if not isinstance(ref.device().device_class(), kdb.DeviceClassResistor):
            continue
        for index, region in l2n.shapes_of_terminal(ref).items():
            role = l2n.layer_name(index)
            if role in drawn_of and not region.is_empty():
                heads.append((ref, role, region.merged()))
    return heads


def _head_landing(
    cut: kdb.Box, role: str, landings: Sequence[LandingInput]
) -> LandingInput | None:
    """The landing of ``cut`` with ``role`` on the side of the head."""
    return next(
        (
            landing
            for landing in landings
            if role in (landing.lower_role, landing.upper_role)
            and landing.box.inside(cut)
        ),
        None,
    )


def _other_role(landing: LandingInput, role: str) -> str:
    return landing.upper_role if role == landing.lower_role else landing.lower_role


@dataclass
class _Head:
    role: str
    ref: Any
    #: Body cut edges of the head's conductor, by box.
    edges: set[tuple[int, int, int, int]]
    #: The contacted-end port, when the terminal's card carries an end term.
    port: PortInput | None = None


@dataclass(frozen=True)
class ResistorEnds:
    """One net's drawn-resistor terminals (``heads``), each with its body
    edges and, under the contacted-end convention, the port replacing them."""

    heads: tuple[_Head, ...] = ()

    def port_for(self, port: PortInput) -> tuple[PortInput, Any] | None:
        """The port to build in place of an unowned ``device@`` ``port``:
        itself at a resistor body edge, the terminal's contacted-end port
        (owned by the terminal) under that convention, or ``None`` when an
        later body edge of an already replaced terminal repeats it."""
        if len(port.patches) != 1:
            return port, None
        role, box = port.patches[0]
        for head in self.heads:
            if head.role == role and _key(box) in head.edges:
                if head.port is None:
                    return port, None
                return (head.port, head.ref) if head.port.name == port.name else None
        return port, None

    def site_of(self, name: str, ports: Mapping[str, PortInput]) -> str:
        """The ``site`` of graph terminal ``name``."""
        if not name.startswith("device@"):
            kind = name.replace(":", "@").split("@", 1)[0]
            return _SITES.get(kind, kind)
        patches = ports[name].patches
        for head in self.heads:
            if head.port is not None and head.port.name == name:
                return CONTACTED_END
            if head.role == patches[0][0] and all(
                _key(box) in head.edges for _role, box in patches
            ):
                return BODY_EDGE
        return DEVICE_FACE

    @property
    def contacted(self) -> bool:
        """Whether any terminal sits at a contacted end."""
        return any(head.port is not None for head in self.heads)


def resistor_ends(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    contacts: kdb.Region | None,
    vias: Sequence[kdb.Region],
    landings: Sequence[LandingInput],
    dbu: float,
    end_term_classes: frozenset[str],
    drawn_of: Mapping[str, kdb.Region | None],
) -> ResistorEnds:
    """Classify ``net``'s drawn-resistor terminals against its cut
    ``landings``: ``contacts`` join the head conductor to ``metal0`` and
    ``vias[i]`` joins ``metal{i}`` to ``metal{i + 1}``. A terminal of a
    class in ``end_term_classes`` whose head touches a modelled landing gets
    a contacted-end port on the landings nearest its first body edge, named
    as that edge's body-edge port is."""
    import klayout.db as kdb

    from .extract_graph_mos import edge_boxes, graph_port_name
    from .extract_resistance_graph import PortInput

    heads: list[_Head] = []
    for ref, role, region in _resistor_heads(l2n, net, drawn_of):
        drawn = drawn_of[role]
        edges = (
            {_key(box) for box in edge_boxes(region.edges().inside_part(drawn))}
            if drawn is not None
            else set()
        )
        head = _Head(role, ref, edges)
        heads.append(head)
        if ref.device().device_class().name not in end_term_classes or not edges:
            continue
        touching = []
        joins = [contacts, *vias]
        for cut_region in joins:
            if cut_region is None:
                continue
            for polygon in cut_region.merged().each():
                probe = kdb.Region(polygon)
                if (probe & region).is_empty():
                    continue
                landing = _head_landing(polygon.bbox(), role, landings)
                if landing is not None:
                    touching.append(landing)
        if not touching:
            continue
        first = kdb.Box(*min(edges))
        nearest = min(_box_distance(first, landing.box) for landing in touching)
        patches = tuple(
            sorted(
                (
                    (_other_role(landing, role), landing.box)
                    for landing in touching
                    if _box_distance(first, landing.box) == nearest
                ),
                key=lambda patch: _key(patch[1]),
            )
        )
        head.port = PortInput(graph_port_name("device", first, dbu), tuple(patches))
    return ResistorEnds(tuple(heads))


def terminal_details(
    terminals: Sequence[str], ports: Sequence[PortInput], ends: ResistorEnds
) -> list[dict[str, Any]]:
    """``terminal_details[]`` parallel to ``terminals``: the site of each
    terminal and the conductor roles its patches sit on."""
    by_name = {port.name: port for port in ports}
    return [
        {
            "name": name,
            "site": ends.site_of(name, by_name),
            "roles": sorted({role for role, _box in by_name[name].patches}),
        }
        for name in terminals
    ]
