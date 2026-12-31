"""Cut geometry per net: the contact/via regions the parasitics pass reads, and
the landing inventory of what its star leaves unpriced (issue #10571).

``klt extract --parasitics`` counts a net's series resistance from the sheet
resistance of its conductor fragments alone. Nothing in the written star or
``--distributed-rc`` ladder carries the resistance of a contact or via stack,
although a terminal's own stack sits in series with its leg and the deck
curates a per-cut value for most landing types (issues #3053, #6917).
:class:`CutLandingInventory` counts those landings per net, so the default
report quantifies the omission instead of leaving a reader to reconcile the
star against ``--resistance-graph``.

A **landing** is a cut-layer polygon that overlaps this net's conductor on
*both* neighbouring levels -- the test ``--resistance-graph`` applies before
it prices a landing (``extract_graph_ports._graph_landings_and_ports``).
The conductors are each ``metal<i>`` the parasitics pass measured on the net,
the source/drain roles of the net's MOS transistors (``nfet_sd``,
``pfet_sd``) and the net's ``poly``. One merged cut-layer polygon is one cut:
the unit the graph prices (one landing polygon carries the whole ``r_cut``),
so a via bar drawn as a single rectangle counts once, and so do two cut
squares that touch.

Unlike the graph, the inventory needs neither a price nor a sheet resistance
to count a landing. A MOS source/drain contact is listed with ``ohm_per_cut``
``None`` where ``diffusion_contacts`` curates none for its role (sky130), and
a poly contact is listed on a deck with no poly sheet resistance (sg13g2,
which does price the contact). The graph makes both a terminal port instead.

Every other cut on the net is **unlisted**: a well tap, a device layer other
than MOS source/drain, a MiM top-plate via, a FinFET local-interconnect
contact, a metal level with no coefficient, a cut that only abuts its
conductor. The star omits those too, so ``unlisted_cut_count`` counts them:
an empty ``cut_landings`` with a zero count is a net without cuts.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from .extract_cut_resistance import cut_resistance_resolver
from .extract_graph_mos import MOS_SD_ROLES, contacted_mos_diffusion, mos_sd_layers
from .extract_sub_metals import conductor_key, sub_metal_ports

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .extract_sub_metals import SubMetalLanding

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


def _metal_port_regions(
    contacts: kdb.Region | None, vias: list[kdb.Region], level: int
) -> list[kdb.Region]:
    """One net's inter-layer landings on metal ``level`` (issue #2359): the
    contacts underneath level ``0``, plus the via layers immediately below
    and above it (``vias[level - 1]`` and ``vias[level]``, index-aligned with
    ``deck.vias``).

    These are the points a lumped series current can actually enter or leave
    this net's conductor on this level through -- everything else on the
    fragment is a stub, not a terminal. Returned **one region per landing
    layer**, never pre-merged (issue #7028): a li1 pad joining a licon row
    to an mcon row has two distinct interfaces, and combining them into one
    point cloud lets the rows' own span pick the current axis. Returns an
    empty list when the caller supplied no contact/via geometry, which
    simply leaves every fragment on the whole-fragment fit.
    """
    ports: list[kdb.Region] = []
    if level == 0 and contacts is not None:
        ports.append(contacts)
    if 0 <= level - 1 < len(vias):
        ports.append(vias[level - 1])
    if 0 <= level < len(vias):
        ports.append(vias[level])
    return ports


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
) -> tuple[dict[tuple[str, str], int], int]:
    """``({(lower role, upper role): cut count}, unlisted cut count)`` for one
    cut layer's polygons.

    ``cuts`` must be merged, so each polygon is one cut. A polygon is listed
    when it overlaps (shares area with) the net's ``upper_role`` conductor,
    and is attributed to the first role in ``lower_roles`` it overlaps too;
    the rest are unlisted, so the two results add up to ``cuts.count()``. The
    work is one region query per role, not one per cut polygon, so a supply
    net's via arrays add no per-cut queries.
    """
    counts: dict[tuple[str, str], int] = {}
    total = cuts.count()
    upper = conductors.get(upper_role)
    if upper is None or not total:
        return counts, total
    landing = cuts.overlapping(upper)
    for lower_role in lower_roles:
        lower = conductors.get(lower_role)
        if lower is None:
            continue
        mine, landing = landing.split_overlapping(lower)
        if not mine.is_empty():
            counts[lower_role, upper_role] = mine.count()
    return counts, total - sum(counts.values())


def _side_cut_layers(
    l2n: kdb.LayoutToNetlist, deck: ExtractionDeck
) -> Iterator[tuple[int, int | None]]:
    """``(registered layer index, deck.vias index or None)`` of each cut layer
    the extraction wires outside ``deck.contact`` and ``deck.vias``.

    A MiM capacitor's top-plate via is registered as its own layer, and the
    plate-overlapping part is cut out of the routing via layer it may share
    (sky130 ``via3``); the index names that layer, because the registration
    holds its routing cuts as well. A FinFET deck's source/drain contact
    joins diffusion to the local interconnect below ``deck.contact``."""
    names = set(l2n.layer_names())
    seen = set()
    for capacitor in getattr(deck, "capacitors", ()):
        name = f"{capacitor.name}_top_via"
        drawn = capacitor.top_plate_via
        if name in names and drawn not in seen:
            seen.add(drawn)
            shared = deck.vias.index(drawn) if drawn in deck.vias else None
            yield l2n.layer_index(name), shared
    if "sd_contact" in names:
        yield l2n.layer_index("sd_contact"), None


class CutLandingInventory:
    """The per-net cut inventory, fed by the parasitics pass as it measures
    each metal level -- the same ``begin_net``/``add_role`` shape as
    :class:`extract_graph_ports.ResistanceGraphCollector`, whose landings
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
        self._mos_layers = mos_sd_layers(l2n, deck.mos_flavours)
        self._source_drain_layers = self._mos_layers.direct
        self._poly_index = (
            l2n.layer_index("poly") if "poly" in l2n.layer_names() else None
        )
        self._side_cuts = tuple(_side_cut_layers(l2n, deck))
        self._resolve = cut_resistance_resolver(None, parasitics_deck)
        self._level_indices = {
            level.name: l2n.layer_index(conductor_key(level))
            for level in deck.sub_metals
        }
        self._sub_metals: Sequence[SubMetalLanding] = ()
        self._net: kdb.Net | None = None
        self._contacts: kdb.Region | None = None
        self._vias: Sequence[kdb.Region] = ()
        self._conductors: dict[str, kdb.Region] = {}

    def begin_net(
        self,
        net: kdb.Net,
        contacts: kdb.Region | None,
        vias: Sequence[kdb.Region],
        sub_metals: Sequence[SubMetalLanding] = (),
    ) -> None:
        """Start ``net`` with its cut-layer geometry, as :func:`_net_port_regions`
        read it (``contacts`` ``None`` when the deck registers no contact layer)."""
        self._net = net
        self._contacts = contacts
        self._vias = vias
        self._sub_metals = sub_metals
        self._conductors = {}

    def add_role(self, name: str, region: kdb.Region) -> None:
        """Record the net's non-empty geometry on conductor role ``name``."""
        self._conductors[name] = region

    def _contact_conductors(self, net: kdb.Net) -> dict[str, kdb.Region]:
        """The conductors a contact-layer cut of ``net`` can join. Poly is the
        net's whole poly, read here rather than taken from the measured role:
        a deck without a poly sheet resistance measures none, and its poly
        contacts are left out of the star all the same."""
        conductors = source_drain_regions(self._l2n, net, self._source_drain_layers)
        if self._poly_index is not None:
            conductors["poly"] = self._l2n.polygons_of_net(net, self._poly_index)
        return conductors

    def _sub_metal_diffusion(self, net: kdb.Net) -> dict[str, kdb.Region]:
        """:func:`source_drain_regions`, plus the physical diffusion the net's
        ``sub_metals`` diffusion cuts land on (an LDMOS terminal's own shapes
        do not reach its contacted stripes)."""
        import klayout.db as kdb

        regions = source_drain_regions(self._l2n, net, self._source_drain_layers)
        cuts = kdb.Region()
        for cut in self._sub_metals:
            if cut.joins == "diffusion":
                cuts += cut.region
        if not cuts.is_empty():
            found = contacted_mos_diffusion(self._l2n, net, self._mos_layers, cuts)
            for role, region in found.items():
                regions[role] = regions.get(role, kdb.Region()) + region
        return regions

    def sub_metal_ports(
        self, metal_index: Sequence[int]
    ) -> dict[str | int, list[kdb.Region]]:
        """:func:`~klayout_tools.extract_sub_metals.sub_metal_ports` of the net
        begun last, against its conductor on each side of every cut."""
        net = self._net
        assert net is not None, "begin_net() must precede sub_metal_ports()"
        if not self._sub_metals:
            return {}
        import klayout.db as kdb

        indices: dict[str | int, int] = dict(enumerate(metal_index))
        indices.update(self._level_indices)
        if self._poly_index is not None:
            indices["poly"] = self._poly_index
        wanted = {end for cut in self._sub_metals for end in (cut.level, cut.joins)}
        conductors = {
            role: self._l2n.polygons_of_net(net, index)
            for role, index in indices.items()
            if role in wanted
        }
        if "diffusion" in wanted:
            diffusion = kdb.Region()
            for region in self._sub_metal_diffusion(net).values():
                diffusion += region
            conductors["diffusion"] = diffusion
        return sub_metal_ports(self._sub_metals, conductors)

    def _side_cut_count(self, net: kdb.Net) -> int:
        """Cuts of ``net`` on the :func:`_side_cut_layers`, leaving out those
        its routing via layer already accounts for."""
        count = 0
        for index, shared in self._side_cuts:
            cuts = self._l2n.polygons_of_net(net, index).merged()
            if shared is not None and shared < len(self._vias):
                cuts = cuts.not_overlapping(self._vias[shared])
            count += cuts.count()
        return count

    def finish_net(self) -> dict[str, Any]:
        """The report fields for the net begun last: ``cut_landings``, one
        entry per landing type sorted by role pair, and ``unlisted_cut_count``,
        the net's other cuts.

        Each entry is ``{"lower_role", "upper_role", "cut_count",
        "ohm_per_cut"}``. ``ohm_per_cut`` is ``None`` for an unpriced landing
        and a published ``0.0`` stays ``0.0`` (gf180mcu's low-R corner), so an
        unpriced landing, a priced zero and no landing at all read apart. The
        count is a count of physical cuts, not a resistance: cuts side by side
        share current and cuts on different branches are not in series, so no
        single series value is derived here.
        """
        net = self._net
        assert net is not None, "begin_net() must precede finish_net()"
        counts: Counter[tuple[str, str]] = Counter()
        unlisted = self._side_cut_count(net)
        conductors = self._conductors
        cuts = [(cut.region, *cut.role_pair()) for cut in self._sub_metals]
        if self._contacts is not None and not self._contacts.is_empty():
            cuts.append((self._contacts, _CONTACT_LOWER_ROLES, "metal0"))
        if cuts:
            conductors.update(self._contact_conductors(net))
        if self._sub_metals:
            conductors.update(self._sub_metal_diffusion(net))
            conductors.update(
                (name, self._l2n.polygons_of_net(net, index))
                for name, index in self._level_indices.items()
            )
        cuts.extend(
            (via, (f"metal{i}",), f"metal{i + 1}") for i, via in enumerate(self._vias)
        )
        for region, lower_roles, upper in cuts:
            landings, other = count_landings(
                region.merged(), lower_roles, upper, conductors
            )
            counts.update(landings)
            unlisted += other
        return {
            "cut_landings": [
                {
                    "lower_role": lower,
                    "upper_role": upper,
                    "cut_count": count,
                    "ohm_per_cut": self._resolve(lower, upper),
                }
                for (lower, upper), count in sorted(counts.items())
            ],
            "unlisted_cut_count": unlisted,
        }
