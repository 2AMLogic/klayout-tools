"""The coupling capacitors of the merged ``klt pex`` leg: coupling report
rows name nets by label only, so each end is resolved to a matched cluster's
written node, the substrate references included.

A leaf beside :mod:`klayout_tools.pex_merged_leg`, its only caller. A
**private implementation module, not part of the public API**.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .extract_detect_substrate_label import is_synthesized_substrate_net_name
from .pex_merged_cards import _format_number
from .pex_merged_names import fresh_name


def _substrate_references(
    curated_nets: Sequence[Mapping[str, Any]],
    parasitic_nets: Sequence[Mapping[str, Any]],
    substrate: str,
    nodes: Mapping[int, str],
    hubs: dict[int, str],
) -> dict[str, list[int]]:
    """``{name: clusters}`` of the substrate nets coupling rows can name but no
    ground row describes. A matched one has its written node as its hub."""
    measured = {entry["net"] for entry in parasitic_nets}
    references: dict[str, list[int]] = defaultdict(list)
    for entry in curated_nets:
        name, cluster = entry["name"], entry["net_id"]
        if name not in measured and is_synthesized_substrate_net_name(name, substrate):
            references[name].append(cluster)
            if cluster in nodes:
                hubs[cluster] = nodes[cluster]
    return references


def _coupling_cards(
    parasitic_nets: Sequence[Mapping[str, Any]],
    hubs: Mapping[int, str],
    nodes: Mapping[int, str],
    instances: set[str],
    references: Mapping[str, Sequence[int]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Coupling rows name labels only. Both ends must resolve uniquely across
    the full curated report, including islands outside the matched set.
    ``references`` are the substrate clusters, which have no row of their own."""
    ids: dict[str, list[int]] = defaultdict(list)
    for name, clusters in references.items():
        ids[name].extend(clusters)
    pairs: dict[tuple[str, str], float] = {}
    for entry in parasitic_nets:
        name = entry["net"]
        ids[name].append(entry["net_id"])
        for other in entry.get("coupled", []):
            a, b = sorted((name, other["net"]))
            pairs[a, b] = float(other["capacitance_ff"])

    cards = []
    omitted = []
    for (a, b), capacitance in sorted(pairs.items()):
        if len(ids[a]) != 1 or len(ids[b]) != 1:
            reason = "ambiguous_label"
        elif ids[a][0] not in hubs or ids[b][0] not in hubs:
            reason = "unmatched_endpoint"
        else:
            i, j = ids[a][0], ids[b][0]
            # Joined node names can repeat: (A, B_C) and (A_B, C).
            instance = fresh_name(f"C{nodes[i]}_{nodes[j]}_plcc", instances)
            cards.append(
                f"{instance} {hubs[i]} {hubs[j]} {_format_number(capacitance * 1e-15)}"
            )
            continue
        omitted.append({"curated_nets": [a, b], "reason": reason})
    return cards, omitted
