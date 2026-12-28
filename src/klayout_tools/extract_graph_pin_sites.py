"""Labelled pin sites of the resistance graph: where a promoted pin
attaches to its own conductor.

Moved byte-for-byte out of :mod:`klayout_tools.extract_graph_ports` when the
drawn-resistor terminal conventions (issue #11573) needed room there; that
module re-exports every public name, so existing importers are unchanged.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping

    import klayout.db as kdb

    from .extract_resistance_graph import PortInput, RoleInput


class PinSite(NamedTuple):
    name: str
    role: str
    x: int
    y: int


def pin_label_layers(l2n: kdb.LayoutToNetlist) -> dict[int, str]:
    """Map registered label layer indices to their conductor roles."""
    return {
        l2n.layer_index(name): name.removesuffix("_label")
        for name in l2n.layer_names()
        if name.endswith("_label")
    }


def pin_label_sites(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    label_layers: Mapping[int, str],
    pin_names: set[str] | None,
) -> set[PinSite]:
    """Matching (``None``: all) labels on this net's own geometry, in dbu."""
    return {
        PinSite(text.string, role, text.x, text.y)
        for index, role in label_layers.items()
        for text in l2n.texts_of_net(net, index, False).each()
        if pin_names is None or text.string in pin_names
    }


def promoted_pin_site(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, label_layers: dict[int, str]
) -> PinSite | None:
    """Locate a uniquely labeled external terminal in integer dbu."""
    if (
        not net.cluster_id
        or net.pin_count() != 1
        or not net.terminal_count()
        or net.subcircuit_pin_count()
    ):
        return None
    name = next(net.each_pin()).pin().name()
    sites = pin_label_sites(l2n, net, label_layers, {name})
    return sites.pop() if len(sites) == 1 else None


def _pin_spans(region: kdb.Region, site: PinSite) -> tuple[kdb.Box, kdb.Box] | None:
    """Return the transverse and longitudinal spans through the pin anchor."""
    import klayout.db as kdb

    box = region.bbox()
    point = kdb.Point(site.x, site.y)
    probes = (
        kdb.Edge(box.left, site.y, box.right, site.y),
        kdb.Edge(site.x, box.bottom, site.x, box.top),
    )
    spans = []
    for probe in probes:
        touching = [
            e for e in (kdb.Edges(probe) & region).merged().each() if e.contains(point)
        ]
        if len(touching) != 1:
            return None
        spans.append(touching[0])
    across, along = sorted(spans, key=lambda edge: edge.length())
    return across.bbox(), along.bbox()


def _pin_contact(
    role: RoleInput, site: PinSite, across: kdb.Box, along: kdb.Box
) -> tuple[kdb.Box, RoleInput]:
    """Return the pin footprint and the mesh refinement for its conductor."""
    import klayout.db as kdb

    width = max(across.width(), across.height())
    if width == max(along.width(), along.height()):
        # A pad with equal spans has no preferred transverse direction.
        return kdb.Box(site.x - 1, site.y - 1, site.x + 1, site.y + 1), role
    horizontal = along.height() == 0
    # An interior edge alone adds a parallel path across the existing mesh
    # edge. A thin area contracts the pieces on the pin cross section.
    sleeve = across.enlarged(1, 0) if horizontal else across.enlarged(0, 1)
    # Resolve current spreading near either end before modelling the long
    # uniform run, with at most four extra mesh lines regardless of length.
    lo, hi = (along.left, along.right) if horizontal else (along.bottom, along.top)
    cuts = tuple(c for d in (width, 2 * width) for c in (lo + d, hi - d) if lo < c < hi)
    if horizontal:
        return sleeve, replace(role, extra_cut_x=role.extra_cut_x + cuts)
    return sleeve, replace(role, extra_cut_y=role.extra_cut_y + cuts)


def add_promoted_pin_port(
    ports: list[PortInput],
    roles: list[RoleInput],
    site: PinSite | None,
    dbu: float,
    *,
    edge_contact: bool = False,
) -> None:
    """Attach the pin at its own conductor cross section."""
    import klayout.db as kdb

    from .extract_resistance_graph import PortInput

    if site is None:
        return
    for i, role in enumerate(roles):
        if role.name != site.role:
            continue
        region = kdb.Region(list(role.polygons))
        spans = _pin_spans(region, site)
        if spans is None:
            return
        footprint, refined_role = _pin_contact(role, site, *spans)
        contact = region & kdb.Region(footprint)
        if not contact.is_box():
            return
        label = f"pin:{site.name}@{site.x * dbu:.4f},{site.y * dbu:.4f}"
        box = contact.bbox()
        if edge_contact and max(box.width(), box.height()) > 2:
            # The upper probe uses the physical section. Its current mesh
            # accounts for a line electrode inside the sheet.
            box = spans[0]
        ports.append(PortInput(label, ((role.name, box),)))
        roles[i] = refined_role
        return
