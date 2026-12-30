"""The ``boundary_paths`` check of a cited ``klt pex`` report's
``digital_in_place`` block (issue #10244), split out of
:mod:`klayout_tools.signoff_pex_disclosure` for its size-ratchet ceiling
(issue #11089) -- the :mod:`klayout_tools.signoff_yield_disclosure`
precedent: pure functions over the envelope's ``extraction`` dict, importing
nothing from the module they were split out of, re-imported there by name.

``klt signoff`` never re-derives the statement: it recomputes what ``klt
pex`` would have written for the extraction the same envelope describes and
holds the quoted block to it, so a tampered or hand-written entry fails. Which
statement applies follows the envelope's own engine disclosure -- the curated
engine's, from its ``parasitic_integrity`` / ``substrate_dc_tie`` fields, or a
merged runset leg's (issue #11089), from the ``net_correspondence`` block the
merge published. A merged report saved before issue #12071 reworded one of
that statement's scopes is held to the text of its own time. A plain runset
leg never carries the block (``klt pex`` refuses the declaration there), so an
engine statement without a correspondence that attached at least one card is
refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .pex_boundary_paths import (
    boundary_paths,
    critical_net_reach,
    legacy_merged_boundary_paths,
    merged_boundary_paths,
)

#: ``klt extract --engine klayout-runset``'s engine name, as ``klt pex``
#: echoes it in ``extraction.engine`` (the spelling ``signoff.py`` reads too).
_RUNSET_ENGINE = "klayout-runset"

#: The ``net_correspondence`` lists the merged statement is computed from;
#: the merge publishes every one, empty or not.
_CORRESPONDENCE_LISTS = (
    "matched",
    "unmatched_runset_nets",
    "unmatched_curated_clusters",
    "omitted_couplings",
)


def _reported_reach(extraction: Mapping[str, Any]) -> tuple[bool, bool] | None:
    """Use the per-net RC models of the emitted networks, including star fallbacks."""
    names = extraction.get("critical_nets")
    integrity = extraction.get("parasitic_integrity")
    nets = integrity.get("nets") if isinstance(integrity, dict) else None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return None
    if not isinstance(nets, list) or not all(
        isinstance(n, dict) and isinstance(n.get("net"), str) for n in nets
    ):
        return None
    return critical_net_reach(names, nets)


def _curated_paths(
    paths: Mapping[str, Any], extraction: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The curated engine's statement for this extraction -- or ``None``
    when the quoted ``lateral`` flag is not a boolean, the selected nets'
    RC models cannot be read, a flag claims a reach the extraction did not
    have, or the substrate tie is not an object."""
    coupling = paths.get("inter_block_coupling")
    lateral = coupling.get("lateral") if isinstance(coupling, dict) else None
    reach = _reported_reach(extraction)
    if reach is None or type(lateral) is not bool:
        return None
    matched, ladder = reach
    if (lateral and not matched) or (
        ladder and extraction.get("distributed_rc") is not True
    ):
        return None
    tie = extraction.get("substrate_dc_tie")
    if tie is not None and not isinstance(tie, dict):
        return None
    # PEX adds reference_node to the extraction summary only.
    return boundary_paths(
        lateral_coupling=lateral,
        distributed_rc=ladder,
        substrate_dc_tie={k: v for k, v in tie.items() if k != "reference_node"}
        if tie
        else None,
    )


def _merged_paths(extraction: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The statements the merged runset leg may have written for this
    extraction (issue #11089): the current one, and the pre-#12071 one for a
    correspondence that predates it. Empty when the envelope is not a merged
    leg that attached at least one parasitic card -- the only runset shape
    ``klt pex`` writes the block for. The correspondence's lists and count have
    the JSON types the producer writes, so a malformed block is refused rather
    than read."""
    corr = extraction.get("net_correspondence")
    if not isinstance(corr, dict):
        return []
    attached = corr.get("attached_card_count")
    tie = corr.get("substrate_return")
    if type(attached) is not int or attached < 1:
        return []
    if not all(
        isinstance(corr.get(key), list) for key in _CORRESPONDENCE_LISTS
    ) or not (tie is None or isinstance(tie, dict)):
        return []
    legacy = legacy_merged_boundary_paths(corr)
    return [merged_boundary_paths(corr), *([legacy] if legacy else [])]


def _boundary_paths_ok(paths: object, extraction: Mapping[str, Any]) -> bool:
    """Check the quoted scope, tie and reach against the extraction in this report."""
    if not isinstance(paths, dict):
        return False
    if extraction.get("engine") == _RUNSET_ENGINE:
        accepted = _merged_paths(extraction)
    else:
        curated = _curated_paths(paths, extraction)
        accepted = [] if curated is None else [curated]
    return any(
        paths.keys() == expected.keys()
        and all(_path_matches(paths[name], fields) for name, fields in expected.items())
        for expected in accepted
    )


def _path_matches(path: object, fields: Mapping[str, Any]) -> bool:
    if not isinstance(path, dict):
        return False
    # Python equates False with 0; the evidence fields have JSON types.
    return all(
        key in path and type(path[key]) is type(value) and path[key] == value
        for key, value in fields.items()
    )
