"""Select per-net runset geometry that needs a curated PEX probe."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def net_probe_regions(
    lvs: Any,
    net: Any,
    metals: Mapping[int, str],
    uncertain: Mapping[int, Sequence[str]],
    landings: Mapping[int, Any],
) -> dict[int, Any]:
    """Collect the regions in layer order, including contact-to-metal landings.

    A derived device-port strip may be inside a larger metal island. Its
    shape adds no coverage if its only possible metal role already covers
    the entire strip on this same net. Contact landings cannot prove that
    coverage. An ambiguous role or uncovered portion still needs a probe.
    """
    regions = {}
    for layer in sorted(metals.keys() | uncertain.keys() | landings.keys()):
        region = lvs.polygons_of_net(net, layer, True)
        if region is not None and not region.is_empty():
            regions[layer] = region & landings[layer] if layer in landings else region

    for layer, candidates in uncertain.items():
        if layer not in regions or len(candidates) != 1:
            continue
        if any(
            role == candidates[0]
            and metal in regions
            and (regions[layer] - regions[metal]).is_empty()
            for metal, role in metals.items()
        ):
            del regions[layer]
    return regions


def role_layers(
    metals: Sequence[tuple[int, int]], poly: tuple[int, int] | None
) -> dict[str, tuple[int, int]]:
    """``{role: (layer, datatype)}`` of the metal roles and, when the deck
    has one, ``poly``."""
    gds_by_role = {f"metal{i}": pair for i, pair in enumerate(metals)}
    if poly is not None:
        gds_by_role["poly"] = poly
    return gds_by_role


def split_roles(roles: Mapping[int, str]) -> tuple[dict[int, str], dict[int, str]]:
    """``(stack, poly)``: the identified metal layers apart from the
    identified poly layers. Poly is a fallback for a net with no metal
    (issue #11841), so the two are probed under different rules."""
    stack = {layer: role for layer, role in roles.items() if role != "poly"}
    return stack, {layer: "poly" for layer, role in roles.items() if role == "poly"}


def join_probe_regions(
    lvs: Any,
    net: Any,
    stack: Mapping[int, str],
    uncertain: Mapping[int, Sequence[str]],
    landings: Mapping[int, Any],
    poly: Mapping[int, str],
) -> dict[int, Any]:
    """The regions to probe for ``net``: its metal stack or, only when that
    is empty, its identified poly. A bare poly gate line has nothing in the
    stack; a net with metal is never probed on poly."""
    regions = net_probe_regions(lvs, net, stack, uncertain, landings)
    if not regions and poly:
        regions = net_probe_regions(lvs, net, poly, {}, {})
    return regions
