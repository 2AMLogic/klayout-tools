"""The coupling capacitors of the merged ``klt pex`` leg, resolved to the
written nodes of matched clusters, including substrate references.

A leaf beside :mod:`klayout_tools.pex_merged_leg`, its only caller. A
**private implementation module, not part of the public API**.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .decks.parasitics import GATE_ROLE
from .extract_detect_substrate_label import is_synthesized_substrate_net_name
from .pex_merged_cards import _format_number
from .pex_merged_names import fresh_name


def carries_value(card: str) -> bool:
    """Whether ``card`` (``name node node value``) counts as a parasitic. A
    coupling row the curated report rounds to zero still gets its card -- a
    batch manifest fingerprints the netlist's bytes, so dropping it would
    strand a submitted run -- but that capacitor carries nothing."""
    name, *_, value = card.split()
    return not name.startswith("C") or float(value) > 0.0


def _substrate_references(
    curated_nets: Sequence[Mapping[str, Any]],
    parasitic_nets: Sequence[Mapping[str, Any]],
    substrate: str,
    nodes: Mapping[int, str],
    hubs: dict[int, str],
) -> dict[str, list[int]]:
    """``{name: clusters}`` of the substrate nets coupling rows can name but no
    ground row describes. A matched one has its written node as its hub."""
    measured = {entry["net_id"] for entry in parasitic_nets}
    references: dict[str, list[int]] = defaultdict(list)
    for entry in curated_nets:
        name, cluster = entry["name"], entry["net_id"]
        if cluster not in measured and is_synthesized_substrate_net_name(
            name, substrate
        ):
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
    """Deduplicate gate-sidewall pairs by cluster ID and resolve their hubs.

    Other rows retain the unique-label requirement.
    """
    ids: dict[str, list[int]] = defaultdict(list)
    for name, clusters in references.items():
        ids[name].extend(clusters)
    for entry in parasitic_nets:
        ids[entry["net"]].append(entry["net_id"])

    pairs: dict[tuple[tuple[str, int], tuple[str, int]], float] = {}
    for entry in parasitic_nets:
        for other in entry.get("coupled", []):
            a, b = entry["net"], other["net"]
            if "net_id" in other and any(
                role == GATE_ROLE for role, _ in other.get("cross_layer_pairs", ())
            ):
                i, j = entry["net_id"], other["net_id"]
            else:
                i = ids[a][0] if len(ids[a]) == 1 else -1
                j = ids[b][0] if len(ids[b]) == 1 else -1
            left, right = sorted(((a, i), (b, j)))
            pairs[left, right] = float(other["capacitance_ff"])

    cards = []
    omitted = []
    for ((a, i), (b, j)), capacitance in sorted(pairs.items()):
        if i == -1 or j == -1:
            reason = "ambiguous_label"
        elif i not in hubs or j not in hubs:
            reason = "unmatched_endpoint"
        else:
            # Joined node names can repeat: (A, B_C) and (A_B, C).
            instance = fresh_name(f"C{nodes[i]}_{nodes[j]}_plcc", instances)
            cards.append(
                f"{instance} {hubs[i]} {hubs[j]} {_format_number(capacitance * 1e-15)}"
            )
            continue
        omitted.append({"curated_nets": [a, b], "reason": reason})
    return cards, omitted
