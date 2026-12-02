"""The layout of a batch shard map: which shards it lists, and how ``--attach``
reads them back (issue #8440).

A plain run's map lists ``hosts`` contiguous slices of the request. A map a
``--resume`` writes also lists the shards it harvested, beside the replacement
shards it dispatched for the outstanding units, so its shards need not be
slices of the request at all; each entry's recorded ``units`` (checked against
its ``units_sha256``) say what its job ran. Split out of
:mod:`sim_batch_shards` to keep both under the per-file size ratchet."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from . import sim_batch


def recorded_units(entry: dict[str, Any]) -> list[str] | None:
    """The corner ids a shard map entry lists (``units``, issue #5775), or
    ``None`` unless they are a non-empty list of strings that hashes to the
    entry's own ``units_sha256`` -- an edited or truncated list is never
    trusted (issue #8440)."""
    units = entry.get("units")
    if not (
        isinstance(units, list)
        and units
        and all(isinstance(unit, str) for unit in units)
    ):
        return None
    return units if sim_batch._ids_digest(units) == entry.get("units_sha256") else None


def completed_entries(
    prior: dict[str, dict[str, Any]], shards: Sequence[Sequence[Any]]
) -> list[dict[str, Any]]:
    """The prior entries a resumed dispatch of ``shards`` carries into the map
    it writes (issue #8440), in index order.

    A resume harvests the finished shards and dispatches only the outstanding
    units, re-split under the new count (#4821), so the replacement shards
    take indices ``0..hosts-1`` and would overwrite the harvested entries; the
    map would then describe part of the request and ``--attach``, given all of
    it, could not find the jobs that ran the rest. An entry is kept when its
    recorded units are valid (:func:`recorded_units`) and disjoint from the
    dispatched ones and from every entry kept before it, so the written units
    stay pairwise disjoint. An entry sharing a unit with a dispatched shard is
    stale (those units run again under a new job) and is dropped."""
    seen = {point.corner_id for points in shards for point in points}
    kept: list[dict[str, Any]] = []
    for key in sorted(prior, key=int):
        units = recorded_units(prior[key])
        if units is None or seen.intersection(units):
            continue
        seen.update(units)
        kept.append(prior[key])
    return kept


def in_place_entries(
    prior: dict[str, dict[str, Any]],
    entries: dict[str, dict[str, Any]],
    hosts: int,
    retained: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The map entries a dispatch of ``hosts`` shards writes at their own
    index: ``entries`` (this run's records) over ``prior``. A shard this run
    has not reached keeps the prior mapping (a second interruption needs it),
    but only below ``hosts``, which nothing dispatches at or beyond (#4821): a
    prior entry there is stale and dropped (#8440). A ``retained`` entry is
    written after these instead (:func:`written_map`)."""
    merged = {**prior, **entries}
    gone = {entry["job_id"] for entry in retained}
    return [
        merged[key]
        for key in sorted(merged, key=int)
        if int(key) < hosts and merged[key]["job_id"] not in gone
    ]


def written_map(
    prior: dict[str, dict[str, Any]],
    entries: dict[str, dict[str, Any]],
    hosts: int,
    retained: list[dict[str, Any]],
) -> dict[str, Any]:
    """The ``hosts`` and ``shards`` a shard map is written with: the dispatched
    shards (:func:`in_place_entries`), then the ``retained`` ones re-indexed
    after them, so ``hosts`` counts every listed shard and no index repeats
    (issue #8440)."""
    kept = [{**e, "index": hosts + offset} for offset, e in enumerate(retained)]
    return {
        "hosts": hosts + len(kept),
        "shards": [*in_place_entries(prior, entries, hosts, retained), *kept],
    }


def _entry_points(
    entry: dict[str, Any], by_id: dict[str, Any], seen: set[str]
) -> list[Any] | None:
    """The request's points one map entry's recorded units name, or ``None``
    when the list fails its digest, names a unit the request does not have, or
    repeats one an earlier entry already claimed (issue #8440)."""
    units = recorded_units(entry)
    if units is None or seen.intersection(units) or any(u not in by_id for u in units):
        return None
    return [by_id[unit] for unit in units]


def _recorded_groups(
    entries: dict[int, dict[str, Any]], by_id: dict[str, Any], hosts: int
) -> tuple[list[list[Any]], set[str]]:
    """Each usable entry's points, at the entry's own index, and the unit ids
    they cover; an unusable entry leaves its slot empty."""
    shards: list[list[Any]] = [[] for _ in range(hosts)]
    seen: set[str] = set()
    for index in sorted(entries):
        points = _entry_points(entries[index], by_id, seen)
        if points:
            shards[index] = points
            seen.update(point.corner_id for point in points)
    return shards, seen


def recorded_shards(
    prior: dict[str, dict[str, Any]], corner_points: list[Any], hosts: int
) -> list[list[Any]] | None:
    """The shard grouping ``--attach`` reads from the map's own recorded unit
    lists rather than by slicing the request ``hosts`` ways (issue #8440).

    A map a ``--resume`` wrote lists the harvested shards beside the
    replacement ones, so its shards are no longer the contiguous slices of the
    request that ``hosts`` implies; the entry's ``units`` (checked against its
    ``units_sha256``) say what each job ran. Entries at an index ``>= hosts``
    are ignored, as the map writer ignores them (#8446). A unit no usable
    entry covers is returned as one trailing group, which the attach reports
    lost. ``None`` for a map that records no unit lists (written before
    #5775), which is sliced by ``hosts`` as before."""
    entries = {int(key): entry for key, entry in prior.items() if int(key) < hosts}
    if any("units" not in entry for entry in entries.values()):
        return None
    by_id = {point.corner_id: point for point in corner_points}
    shards, seen = _recorded_groups(entries, by_id, hosts)
    leftover = [point for point in corner_points if point.corner_id not in seen]
    return [*shards, leftover] if leftover else shards


def fleet_shards(
    manifest: sim_batch._ShardManifest | None,
    corner_points: list[Any],
    hosts: int,
    attach_only: bool,
) -> list[list[Any]]:
    """The shards a batch fleet run dispatches -- or, for ``--attach``, reads
    from the shard map (:func:`recorded_shards`)."""
    if attach_only and manifest is not None:
        recorded = recorded_shards(manifest.prior, corner_points, hosts)
        if recorded is not None:
            return recorded
    return sim_batch._shard_corner_points(corner_points, hosts)


def in_request_order(
    corners: list[dict[str, Any]], corner_points: list[Any], shards: list[list[Any]]
) -> list[dict[str, Any]]:
    """``corners`` (merged in shard order, one per unit of ``shards``) in
    ``corner_points`` order. A no-op unless ``shards`` do not already
    concatenate to the request, as the recorded shards of a resumed map need
    not (issue #8440). Positional, never by the report's own ids: a shard's
    corners follow its points, whatever the worker named them."""
    order = {point.corner_id: position for position, point in enumerate(corner_points)}
    units = [point.corner_id for points in shards for point in points]
    if units == list(order) or len(corners) != len(units):
        return corners
    ranked = sorted(range(len(corners)), key=lambda at: order[units[at]])
    return [corners[at] for at in ranked]
