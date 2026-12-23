"""Cut geometry per net: the contact/via regions the parasitics pass reads, and
the landing inventory of what its star leaves unpriced (issue #10571).

``klt extract --parasitics`` counts a net's series resistance from the sheet
resistance of its conductor fragments alone. Nothing in the written star or
``--distributed-rc`` ladder carries the resistance of a contact or via stack,
although a terminal's own stack sits in series with its leg and the deck
curates a per-cut value for most landing types (issues #3053, #6917).
:func:`net_cut_landings` counts those landings per net, so the default report
quantifies the omission instead of leaving a reader to reconcile the star
against ``--resistance-graph``.

A **landing** is a cut-layer polygon that touches this net's conductor on
*both* neighbouring levels -- the test ``--resistance-graph`` applies before
it prices a landing (``extract_graph_ports._graph_landings_and_ports``)
-- among the conductor roles the parasitics pass measured on the net
(``poly``, each curated ``metal<i>``) plus the source/drain roles of the
net's MOS transistors (``nfet_sd``, ``pfet_sd``). One merged cut-layer
polygon is one cut: the unit the graph prices (one landing polygon carries
the whole ``r_cut``), so a via bar drawn as a single rectangle counts once,
and so do two cut squares that touch. A cut with a modelled conductor on one
side only is where current leaves the modelled conductor -- a well tap, a
device layer other than MOS source/drain, poly on a deck with no poly
coefficient, a metal level with none -- and is not a landing here, exactly
as it is a terminal port rather than a landing in the graph.

Unlike the graph, the inventory does not need a price to count a landing: a
MOS source/drain contact is listed on every deck, with ``ohm_per_cut``
``None`` where ``diffusion_contacts`` curates none for its role (sky130).
The graph stops at such a contact and makes it a terminal port instead,
because a landing it cannot price would leave its whole net ``unsupported``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_cut_resistance import cut_resistance_resolver
from .extract_graph_mos import MOS_SD_ROLES, mos_sd_layers

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .extract_cut_resistance import CutResistanceResolver

#: The conductor roles a contact-layer cut lands from, in the priority order
#: ``--resistance-graph`` resolves a cut that touches more than one of them:
#: ``nfet_sd``, then ``pfet_sd``, then ``poly``.
_CONTACT_LOWER_ROLES = (*MOS_SD_ROLES, "poly")


def _net_port_regions(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    contact_layer_index: int | None,
    via_index: list[int] | None,
) -> tuple[kdb.Region | None, list[kdb.Region]]:
    """``(contacts, vias)`` -- one net's own inter-layer landing geometry, as
    the per-fragment square count consumes it (issue #2359).

    ``contacts`` is the net's geometry on the contact layer (``None`` when
    the deck registered none), joining poly/diffusion to ``metals[0]``;
    ``vias[i]`` is its geometry on ``deck.vias[i]``, joining ``metals[i]`` to
    ``metals[i + 1]``. Both are read through the same ``polygons_of_net``
    Pass 1 already uses, once per net, and shared across every role they can
    bound. An absent index simply yields no ports, leaving the affected
    fragments on the whole-fragment fit.
    """
    contacts = (
        None
        if contact_layer_index is None
        else l2n.polygons_of_net(net, contact_layer_index)
    )
    vias = [l2n.polygons_of_net(net, index) for index in via_index or ()]
    return contacts, vias


def source_drain_regions(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, source_drain_layers: Mapping[int, str]
) -> dict[str, kdb.Region]:
    """This net's MOS source/drain geometry by role (``nfet_sd``/``pfet_sd``).

    Read from the net's own MOS ``S``/``D`` terminals -- the same
    ``shapes_of_terminal`` the graph's ``mos_graph_inputs`` builds its
    source/drain roles from -- keeping only shapes on a registered
    source/drain layer. ``source_drain_layers`` is :func:`mos_sd_layers`'s
    ``direct`` map, registered-layer index to role, built once per run. The
    cost follows the net's MOS terminal count (nothing for a gate-only net),
    and diffusion no device claims is not a terminal, so a cut on it is where
    current leaves the modelled conductor. Roles with no geometry on this net
    are omitted, so a lookup misses rather than testing an empty region.
    """
    import klayout.db as kdb

    regions: dict[str, kdb.Region] = {}
    for terminal in net.each_terminal():
        name = terminal.terminal_def().name
        device_class = terminal.device().device_class()
        if name not in ("S", "D") or not isinstance(
            device_class, kdb.DeviceClassMOS3Transistor
        ):
            continue
        for index, shapes in l2n.shapes_of_terminal(terminal).items():
            role = source_drain_layers.get(index)
            if role is None or shapes.is_empty():
                continue
            if role not in regions:
                regions[role] = kdb.Region()
            regions[role].insert(shapes)
    return regions


def count_landings(
    cuts: kdb.Region,
    lower_roles: Sequence[str],
    upper_role: str,
    conductors: Mapping[str, kdb.Region],
) -> dict[tuple[str, str], int]:
    """``{(lower role, upper role): cut count}`` for one cut layer's polygons.

    ``cuts`` must be merged, so each polygon is one cut. A polygon counts
    when it overlaps (shares area with) the net's ``upper_role`` conductor,
    and is attributed to the first role in ``lower_roles`` it overlaps too;
    the rest are one-sided and dropped. The work is one region query per
    role, not one per cut polygon, so a supply net's via arrays add no
    per-cut queries.
    """
    counts: dict[tuple[str, str], int] = {}
    upper = conductors.get(upper_role)
    if upper is None or cuts.is_empty():
        return counts
    landing = cuts.overlapping(upper)
    for lower_role in lower_roles:
        lower = conductors.get(lower_role)
        if lower is None:
            continue
        mine = landing.overlapping(lower)
        if mine.is_empty():
            continue
        counts[lower_role, upper_role] = mine.count()
        landing = landing.outside(mine)
    return counts


def net_cut_landings(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    contacts: kdb.Region | None,
    vias: Sequence[kdb.Region],
    conductors: Mapping[str, kdb.Region],
    source_drain_layers: Mapping[int, str],
    resolve: CutResistanceResolver,
) -> list[dict[str, Any]]:
    """One net's ``cut_landings[]`` entries, sorted by role pair.

    ``conductors`` maps each conductor role the parasitics pass measured on
    ``net`` (``"poly"``, ``"metal<i>"``) to the net's geometry on it.
    ``contacts`` (``None`` when the deck registers no contact layer) and
    ``vias[i]`` (index-aligned with ``deck.vias``) are the net's cut-layer
    geometry. ``resolve`` prices a landing's ``(lower, upper)`` role pair and
    answers ``None`` for a type the deck curates no value for.

    Each entry is ``{"lower_role", "upper_role", "cut_count",
    "ohm_per_cut"}``. ``ohm_per_cut`` is ``None`` for an unpriced landing and
    a published ``0.0`` stays ``0.0`` (gf180mcu's low-R corner), so the three
    cases -- unpriced, priced zero, and no landing at all (an empty list) --
    read apart. The count is a count of physical cuts, not a resistance: cuts
    side by side share current and cuts on different branches are not in
    series, so no single series value is derived here.
    """
    counts: dict[tuple[str, str], int] = {}
    if contacts is not None and not contacts.is_empty():
        lower_conductors = source_drain_regions(l2n, net, source_drain_layers)
        lower_conductors.update(conductors)
        counts.update(
            count_landings(
                contacts.merged(), _CONTACT_LOWER_ROLES, "metal0", lower_conductors
            )
        )
    for level, via in enumerate(vias):
        counts.update(
            count_landings(
                via.merged(), (f"metal{level}",), f"metal{level + 1}", conductors
            )
        )
    return [
        {
            "lower_role": lower,
            "upper_role": upper,
            "cut_count": count,
            "ohm_per_cut": resolve(lower, upper),
        }
        for (lower, upper), count in sorted(counts.items())
    ]


class CutLandingInventory:
    """The per-net landing inventory, fed by the parasitics pass as it
    measures each conductor role -- the same ``begin_net``/``add_role`` shape
    as :class:`extract_graph_ports.ResistanceGraphCollector`, whose landings
    this counts without building or solving the graph.

    Always on, unlike the opt-in graph collector: the default ``--parasitics``
    report is the one that has to say what its star leaves out.
    """

    def __init__(
        self,
        l2n: kdb.LayoutToNetlist,
        deck: ExtractionDeck,
        parasitics_deck: ParasiticsDeck,
    ) -> None:
        self._l2n = l2n
        self._source_drain_layers = mos_sd_layers(l2n, deck.mos_flavours).direct
        self._resolve = cut_resistance_resolver(None, parasitics_deck)
        self._net: kdb.Net | None = None
        self._contacts: kdb.Region | None = None
        self._vias: Sequence[kdb.Region] = ()
        self._conductors: dict[str, kdb.Region] = {}

    def begin_net(
        self, net: kdb.Net, contacts: kdb.Region | None, vias: Sequence[kdb.Region]
    ) -> None:
        """Start ``net`` with its cut-layer geometry, as :func:`_net_port_regions`
        read it (``contacts`` ``None`` when the deck registers no contact layer)."""
        self._net = net
        self._contacts = contacts
        self._vias = vias
        self._conductors = {}

    def add_role(self, name: str, region: kdb.Region) -> None:
        """Record the net's non-empty geometry on conductor role ``name``."""
        self._conductors[name] = region

    def finish_net(self) -> list[dict[str, Any]]:
        """The ``cut_landings[]`` entries for the net begun last."""
        assert self._net is not None, "begin_net() must precede finish_net()"
        return net_cut_landings(
            self._l2n,
            self._net,
            self._contacts,
            self._vias,
            self._conductors,
            self._source_drain_layers,
            self._resolve,
        )
