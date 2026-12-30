"""Assign curated metal and poly roles to a runset database's layers (issues
#6606, #11841, #11907), for the net correspondence of the merged ``klt pex``
route.

A layer the database saved with its stream layer/datatype is identified by
it. An anonymous one is compared with the source stream's masks, and stays
unidentified when a mask that is not a declared metal fits it exactly. A
second copy of a conductor does that. The comparison cannot tell which of the
two the runset read, so only the parasitics file's
``correspondence_ignore_layers`` sets a copy aside.

Poly is identified outright or not at all: by its layer/datatype, or as an
anonymous layer that fits no metal and reproduces the complete islands of the
source poly mask and of no other. A layer that merely lies inside that mask,
such as a derived gate strip, is never taken for poly.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from .pex_errors import PexError


def format_layer(pair: tuple[int, int]) -> str:
    """``layer/datatype``, the spelling the parasitics file uses."""
    return f"{pair[0]}/{pair[1]}"


def union_of_net_regions(lvs: Any, nets: Sequence[Any], layer_index: int) -> Any:
    """The runset database's whole per-layer region, accumulated over every
    net of the selected circuit, including subcircuit shapes."""
    import klayout.db as kdb

    region: Any = None
    for net in nets:
        part = lvs.polygons_of_net(net, layer_index, True)
        if part is not None and not part.is_empty():
            region = part if region is None else region + part
    return kdb.Region() if region is None else region


def _connects_layer(lvs: Any, nets: Sequence[Any], layer_index: int) -> bool:
    """Whether the database connects anything on this layer to a net of the
    selected circuit. A label layer holds texts and no polygons, so both are
    asked for."""
    return any(
        (found := of_net(net, layer_index, True)) is not None and not found.is_empty()
        for net in nets
        for of_net in (lvs.polygons_of_net, lvs.texts_of_net)
    )


def _same_islands(mask: Any, region: Any) -> bool:
    """Whether ``region`` is exactly the islands of ``mask`` that it touches."""
    return (mask.overlapping(region) ^ region).is_empty()


def _anonymous_role(
    region: Any,
    metal_masks: Mapping[str, Any],
    other_masks: Sequence[tuple[tuple[int, int], Any]],
    metals: Sequence[tuple[int, int]],
) -> tuple[str | None, list[str], list[str]]:
    """``(role, candidate roles, coincident layers)`` of an anonymous layer.

    It can omit islands absent from the selected circuit. Compare complete
    overlapping islands, so a via cut inside a pad cannot identify the pad's
    metal. Coincident masks leave the source ambiguous, and the third item
    names every stream layer/datatype that fits."""
    if region.is_empty():
        return None, [], []
    area = region.area()
    candidates = []
    for role, mask in metal_masks.items():
        overlap = region & mask
        if not overlap.is_empty() and overlap.area() >= 0.99 * area:
            candidates.append(role)
    if not candidates:
        return None, [], []
    exact = [role for role in candidates if _same_islands(metal_masks[role], region)]
    others = [pair for pair, mask in other_masks if _same_islands(mask, region)]
    if len(candidates) == 1 and exact and not others:
        return exact[0], [], []
    if others and not exact:
        return None, [], []  # identified contact, via or other non-metal mask
    fits = sorted([*(metals[int(role[5:])] for role in exact), *others])
    coincident = [format_layer(pair) for pair in fits] if len(fits) > 1 else []
    return None, candidates, coincident


def _anonymous_role_or_poly(
    region: Any,
    metal_masks: Mapping[str, Any],
    other_masks: Sequence[tuple[tuple[int, int], Any]],
    metals: Sequence[tuple[int, int]],
    poly: tuple[int, int] | None,
) -> tuple[str | None, list[str], list[str]]:
    """:func:`_anonymous_role`, then the poly test for a layer that has
    neither a metal role nor a metal candidate."""
    role, candidates, fits = _anonymous_role(region, metal_masks, other_masks, metals)
    if role or candidates or region.is_empty():
        return role, candidates, fits
    same = [pair for pair, mask in other_masks if _same_islands(mask, region)]
    return ("poly" if same == [poly] else None), [], []


def _stream_masks(
    layout: Any,
    cell: Any,
    role_by_gds: Mapping[tuple[int, int], str],
    ignored: Collection[tuple[int, int]],
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], Any]]]:
    """Merge each source mask so touching shapes form complete conductor
    islands. A declared-ignored layer/datatype takes no part."""
    import klayout.db as kdb

    metal_masks = {}
    other_masks = []
    for layer in layout.layer_indexes():
        info = layout.get_info(layer)
        pair = (info.layer, info.datatype)
        if pair in ignored:
            continue
        mask = kdb.Region(cell.begin_shapes_rec(layer)).merged()
        role = role_by_gds.get(pair)
        if role is not None:
            metal_masks[role] = mask
        elif not mask.is_empty():
            other_masks.append((pair, mask))
    return metal_masks, other_masks


def layer_roles(
    lvs: Any,
    circuit: Any,
    layout: Any,
    top_cell: Any,
    metals: Sequence[tuple[int, int]],
    ignored: Collection[tuple[int, int]] = (),
    poly: tuple[int, int] | None = None,
) -> tuple[dict[int, str], dict[int, list[str]], dict[int, list[str]]]:
    """``(roles, uncertain, coincident)`` by database layer index. Use the
    stream layer/datatype first, then compare anonymous layers. A role is
    ``metal<i>`` or, for the deck's ``poly`` layer, ``poly``.

    A database that itself connects a declared-ignored layer/datatype, as
    shapes or as labels, contradicts the declaration, which is then an error."""
    role_by_gds = {pair: f"metal{i}" for i, pair in enumerate(metals)}
    # Poly is named by its own pair, and never weighed as a metal mask.
    role_by_pair = role_by_gds | ({poly: "poly"} if poly else {})
    nets = list(circuit.each_net())
    roles = {}
    anonymous = []
    for layer in lvs.layer_indexes():
        info = lvs.layer_info(layer)
        pair = (info.layer, info.datatype)
        if info.layer < 0:
            anonymous.append(layer)
        elif pair in ignored and _connects_layer(lvs, nets, layer):
            raise PexError(
                "net correspondence: the parasitics file lists "
                f"{format_layer(pair)} in correspondence_ignore_layers, but the "
                "runset database connects that layer to nets of "
                f"'{circuit.name}'; remove it from the list"
            )
        elif pair in role_by_pair:
            roles[layer] = role_by_pair[pair]
    uncertain = {}
    coincident = {}
    if anonymous:
        metal_masks, other_masks = _stream_masks(layout, top_cell, role_by_gds, ignored)
        for layer in anonymous:
            region = union_of_net_regions(lvs, nets, layer)
            role, candidates, fits = _anonymous_role_or_poly(
                region, metal_masks, other_masks, metals, poly
            )
            if role is not None:
                roles[layer] = role
            elif candidates:
                uncertain[layer] = candidates
                if fits:
                    coincident[layer] = fits
    return roles, uncertain, coincident


_COINCIDENCE_REMEDY = (
    "If neither the runset nor the extraction deck reads one of them, list it "
    "in correspondence_ignore_layers in the --parasitics-file. Otherwise have "
    "the runset connect the conductor's input layer itself, so its database "
    "keeps the layer/datatype"
)


def _coincidences(
    incomplete: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str]]:
    """``(source layers, runset nets)`` for each set of coincident source
    layers named by the ``incomplete`` geometry gaps."""
    nets: dict[tuple[str, ...], set[str]] = {}
    for gap in incomplete:
        if fits := gap.get("coincident_layers"):
            nets.setdefault(tuple(fits), set()).add(gap["runset_net"])
    return [
        (", ".join(fits), ", ".join(sorted(names)))
        for fits, names in sorted(nets.items())
    ]


def coincidence_warnings(incomplete: Sequence[Mapping[str, Any]]) -> list[str]:
    """One warning per set of coincident source layers that left nets without
    parasitics, saying what to do about it. ``incomplete`` is the report's
    ``net_correspondence.incomplete_geometry``."""
    return [
        "net correspondence: an unnamed runset layer fits source layers "
        f"{fits} equally, so no parasitics are attached to net(s) {names}. "
        f"{_COINCIDENCE_REMEDY}"
        for fits, names in _coincidences(incomplete)
    ]


def coincidence_cause(incomplete: Sequence[Mapping[str, Any]]) -> str:
    """The same cause and remedy as one clause, for a refusal that discards the
    report and its warnings (issue #12176). Empty when no gap in
    ``incomplete`` names coincident layers."""
    causes = [
        f"an unnamed runset layer on net(s) {names} fits source layers {fits} equally"
        for fits, names in _coincidences(incomplete)
    ]
    return f"{'; '.join(causes)}. {_COINCIDENCE_REMEDY}" if causes else ""
