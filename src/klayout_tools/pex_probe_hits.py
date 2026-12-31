"""Classify the curated extractor's answers to the runset-side probes, for the
net correspondence of the merged ``klt pex`` route (issues #6606, #12276).

A probe named ``kltcorr|...`` sits on an identified layer and confirms a hit or
a miss. A ``kltmaybe|...`` one tries a candidate role of an unidentified layer.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

#: Internal mark on a geometry gap whose layer has one metal's exact outline
#: under other metals. It never reaches a report.
LONE_OUTLINE = "lone_outline"


def probe_hits(
    probe_results: Sequence[Mapping[str, Any]],
) -> tuple[
    dict[int, set[tuple[str, int]]],
    dict[tuple[int, str], set[tuple[str, int] | None]],
    set[int],
]:
    """Return confirmed hits, uncertain fragments' results and nets with a probe
    miss. A fragment is ``(runset cluster, layer index)``; ``None`` among its
    results is a miss."""
    hits: dict[int, set[tuple[str, int]]] = defaultdict(set)
    maybes: dict[tuple[int, str], set[tuple[str, int] | None]] = defaultdict(set)
    missed: set[int] = set()
    for result in probe_results:
        parts = str(result.get("name") or "").split("|")
        if len(parts) != 4 or parts[0] not in {"kltcorr", "kltmaybe"}:
            continue
        if not parts[2].isdecimal():
            continue
        cluster = int(parts[2])
        hit = None
        if result.get("found"):
            hit = (str(result["net"]), int(result["cluster_id"]))
        if parts[0] == "kltmaybe":
            maybes[cluster, parts[3].partition("-")[0]].add(hit)
        elif hit is None:
            missed.add(cluster)
        else:
            hits[cluster].add(hit)
    return hits, maybes, missed


def settle_lone_outlines(
    incomplete: Sequence[Mapping[str, Any]],
    hits: Mapping[int, set[tuple[str, int]]],
    maybes: dict[tuple[int, str], set[tuple[str, int] | None]],
) -> list[dict[str, Any]]:
    """The gaps left once harmless layer ambiguities are dropped (issue #12276).

    A lone-outline fragment reproduces one metal's islands exactly while other
    metals cover them too, as a via landing pad does between the metals it
    joins. If every probe of it, on every candidate role, hits the one curated
    net that the same runset net's identified geometry hits, it lies on that
    net whichever metal it is. Its gap is dropped and its results leave
    ``maybes``, so they withhold nothing from that curated net either.
    """
    gaps = []
    for entry in incomplete:
        gap = {key: value for key, value in entry.items() if key != LONE_OUTLINE}
        if entry.get(LONE_OUTLINE):
            fragment = (gap["runset_cluster_id"], str(gap["layer_index"]))
            own = hits.get(gap["runset_cluster_id"], set())
            if len(own) == 1 and maybes.get(fragment) == own:
                del maybes[fragment]
                continue
        gaps.append(gap)
    return gaps
