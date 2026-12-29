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


def join_probe_regions(
    lvs: Any,
    net: Any,
    stack: Mapping[int, str],
    uncertain: Mapping[int, Sequence[str]],
    landings: Mapping[int, Any],
    poly: Mapping[int, str],
    channel: Any,
) -> dict[int, Any]:
    """The regions to probe for ``net``: its metal stack or, only when that
    holds nothing, its identified poly (issue #11841). A bare poly gate line
    has nothing in the stack; a net with metal is never probed on poly.

    No poly point is taken over ``channel``, the source's diffusion: the
    geometry under a gate there belongs to the source, drain and substrate
    nets as much as to the gate.
    """
    regions = net_probe_regions(lvs, net, stack, uncertain, landings)
    if poly and all(region.is_empty() for region in regions.values()):
        found = net_probe_regions(lvs, net, poly, {}, {})
        regions = {layer: region - channel for layer, region in found.items()}
    return regions
