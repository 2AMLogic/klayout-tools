"""The layout of a batch shard map: which shards it lists, how it is written,
and how ``--attach`` reads them back (issue #8440).

A plain run's map lists ``hosts`` contiguous slices of the request. A map a
``--resume`` writes also lists the shards it harvested, beside the replacement
shards it dispatched for the outstanding units, so its shards need not be
slices of the request at all; each entry's recorded ``units`` (checked against
its ``units_sha256``) say what its job ran. A resumed dispatch keeps the
group of every shard whose job may still be running and splits only the units
left (issue #10613). Split out of :mod:`sim_batch_shards` to keep both under
the per-file size ratchet. :func:`open_manifest` opens a run's map with
everything it records."""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_pdk

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

#: Top-level key the ``--resume`` harvest writes (issue #10613): what its
#: probe read of each launched shard's ``status.json`` -- the state, or
#: ``None`` when it could not be read -- by job id. An entry's ``state`` says
#: ``launched`` for a running job and a failed one alike, and only the
#: dispatch that follows needs the difference; the next manifest write drops it.
PROBED_KEY = "probed"

#: Entry field a resumed dispatch stamps once it has waited out a ``launching``
#: shard that never published a ``status.json`` (issue #10613, the bound of
#: #9100). It keeps its ``job_id`` -- a late ``done`` is still harvested by id --
#: and a later ``--resume`` that still cannot read it submits the units again;
#: one that reads any state clears the stamp.
UNSTARTED_WAITED_FIELD = "unstarted_waited_at"

#: Map states of a shard whose job is not running: never launched, or its
#: outputs already taken. Nothing it recorded needs to be kept.
_NOT_RUNNING = frozenset({"pending", "submitted", "collected"})

#: Stands, in a probe record's place, for a shard the harvest did not read.
_UNPROBED = object()


def given_up(entry: dict[str, Any], probed: dict[str, Any]) -> bool:
    """Whether a resume already waited out a ``launching`` shard and this
    one's harvest (``probed``) could not read it either (issue #10613): its
    units take a new job. Never a ``launched`` shard, whose job was paid for,
    nor one no harvest read."""
    if entry.get("state") != "launching" or not entry.get(UNSTARTED_WAITED_FIELD):
        return False
    return probed.get(str(entry["job_id"]), _UNPROBED) is None


def attached(entry: dict[str, Any], probed: dict[str, Any]) -> bool:
    """Whether a recorded shard's job may still be running, so a resumed
    dispatch keeps its job id and unit list and polls it instead of launching
    its units again (issue #10613). ``False`` for a shard that never launched
    or was collected, one the harvest did not read (it ran no probe, so
    nothing says the job is alive), one whose job the harvest read terminal,
    and one a resume gave up. One the harvest could not read counts:
    re-attaching is what tells a slow job from a missing one."""
    if entry.get("state") in _NOT_RUNNING or given_up(entry, probed):
        return False
    observed = probed.get(str(entry["job_id"]), _UNPROBED)
    return observed is not _UNPROBED and observed not in sim_batch.BATCH_TERMINAL_STATES


def kept_groups(
    prior: dict[str, dict[str, Any]], probed: dict[str, Any], corner_points: list[Any]
) -> tuple[list[list[Any]], list[Any]]:
    """``(kept, rest)``: each attached entry's recorded points, in index
    order, and the outstanding units no entry claims (issue #10613). An entry
    whose units cannot be recovered, name a unit that is not outstanding, or
    repeat an earlier entry's is passed over."""
    kept: list[list[Any]] = []
    taken: set[str] = set()
    by_id = {point.corner_id: point for point in corner_points}
    for key in sorted(prior, key=int):
        entry = prior[key]
        units = recorded_units(entry) if attached(entry, probed) else None
        if (
            units is None
            or taken.intersection(units)
            or any(unit not in by_id for unit in units)
        ):
            continue
        kept.append([by_id[unit] for unit in units])
        taken.update(units)
    return kept, [point for point in corner_points if point.corner_id not in taken]


def resumed_shards(
    manifest: sim_batch._ShardManifest, corner_points: list[Any], hosts: int
) -> list[list[Any]]:
    """The shards a resumed dispatch runs (issue #10613): each attached
    entry's recorded group, in index order, then the units left split under
    the hosts those entries leave free -- at least one job. A kept group is
    neither split nor merged, so its job is polled, never launched twice; the
    manifest then counts this plan, so a lower ``--hosts`` drops no shard."""
    kept, rest = kept_groups(manifest.prior, manifest.probed, corner_points)
    if not kept:
        return sim_batch._shard_corner_points(corner_points, hosts)
    free = min(max(1, hosts - len(kept)), len(rest))
    shards = [*kept, *(sim_batch._shard_corner_points(rest, free) if rest else [])]
    manifest.hosts = len(shards)
    return shards


def active_entries(document: dict[str, Any], hosts: int) -> list[dict[str, Any]]:
    """Ignore the stale tail older clients left beyond the stored host count."""
    from .sim_batch_observer import is_retired_job

    return [
        entry
        for entry in document["shards"]
        if 0 <= int(entry["index"]) < hosts and not is_retired_job(entry["job_id"])
    ]


#: What a shard map records of the run beside its shards, each kept verbatim
#: by every rewrite: the request its shards were submitted from (issue #4878)
#: and -- a gated run without a pin only -- the PDK requirement its fingerprint
#: was keyed with (issue #10900).
IDENTITY_FIELDS = ("request_sha256", "request_sections", "pdk_requirement")


def pdk_requirement_field(request: dict[str, Any] | None) -> dict[str, Any]:
    """The map field recording the host's own PDK stamp as keyed into a run's
    fingerprint (issue #10900): it lets a later ``--attach`` tell a stamp that
    changed on the host from a changed request. Empty unless the requirement
    is read from the host (a gated run without a ``models.pdk_expect`` pin): a
    recorded pin reads just like a host stamp, so an attach could not tell
    that the pin was dropped. Empty too with no request at hand (an attach,
    which keeps what the map recorded)."""
    if request is None or not sim_batch_pdk.requirement_read_from_host(request):
        return {}
    return {"pdk_requirement": sim_batch_pdk.checkpoint_requirement(request)}


def open_manifest(
    artifacts_dir: str,
    shard_fingerprint: str | None,
    hosts: int,
    *,
    resume: bool,
    config: BatchConfig,
    request: dict[str, Any] | None = None,
    request_identity: dict[str, Any] | None = None,
    submit_only: bool = False,
    attach: bool = False,
) -> sim_batch._ShardManifest | None:
    """Open the run's shard map, recording where the jobs live (issue #3896)
    and -- given the ``request`` of a gated, unpinned run -- the PDK
    requirement its fingerprint was keyed with (issue #10900); ``None`` when
    the run has no fingerprint to key it by. ``request_identity`` is recorded
    by a sharded ``--submit-only`` only (issue #4620). ``attach`` words a
    refusal for ``--attach <shard map>``."""
    if shard_fingerprint is None:
        return None
    return sim_batch._ShardManifest.open(
        artifacts_dir,
        shard_fingerprint,
        hosts,
        resume=resume,
        submit_only=submit_only,
        attach=attach,
        location={
            "jobs_prefix": getattr(config, "jobs_prefix", None),
            "region": getattr(config, "region", None),
            "profile": getattr(config, "profile", None),
            **(request_identity or {}),
            **pdk_requirement_field(request),
        },
    )


def retained_identity(
    stored: dict[str, Any], location: dict[str, Any] | None
) -> dict[str, Any]:
    """The location fields a resumed manifest is opened with: ``location``
    plus the request identity and the PDK requirement the map on disk
    (``stored``) recorded, so the rewrites of an ``--attach`` or ``--resume``
    collect keep them (issue #9983: a rewrite that dropped ``request_sha256``
    left a collected map no later ``--attach`` could refuse; issue #10900: a
    rewrite that dropped ``pdk_requirement`` would likewise). Each recorded
    field goes forward verbatim, a legacy digest included. A map recording
    none stays without one -- its identity is never inferred from the
    attaching request -- and a submit that supplies its own keeps that."""
    kept = {key: stored[key] for key in IDENTITY_FIELDS if key in stored}
    return {**kept, **(location or {})}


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
        and len(set(units)) == len(units)
    ):
        return None
    return units if sim_batch._ids_digest(units) == entry.get("units_sha256") else None


def recover_legacy_units(
    entries: Collection[dict[str, Any]], corner_points: list[Any], hosts: int
) -> bool:
    """Fill missing unit lists from digest-matched slices of the original request."""
    missing = [entry for entry in entries if "units" not in entry]
    if not missing:
        return False
    partition = sim_batch._shard_corner_points(corner_points, hosts)
    by_digest = {
        sim_batch._units_digest(points): [point.corner_id for point in points]
        for points in partition
        if points
    }
    recovered = False
    for entry in missing:
        digest = entry.get("units_sha256")
        units = by_digest.get(digest) if isinstance(digest, str) else None
        if units is not None:
            entry["units"] = units
            recovered = True
    return recovered


def pending_entry(index: int, job_id: str, digest: str, **extra: Any) -> dict[str, Any]:
    """A minted job before its first submission."""
    return {
        "index": index,
        "job_id": job_id,
        "units_sha256": digest,
        "state": "pending",
        "submitted_at": None,
        "launch_started_at": None,
        "launched_at": None,
        "collected_at": None,
        "interrupted_at": None,
        UNSTARTED_WAITED_FIELD: None,
        **{k: v for k, v in extra.items() if v is not None},
    }


def advance_entry(entry: dict[str, Any], phase: str) -> dict[str, Any] | None:
    """Apply a launch phase to one shard, preserving prior allocation evidence."""
    current = entry.get("state")
    if phase in ("launch_refused", "launch_skipped"):
        return {**entry, "state": "submitted"} if current == "launching" else None

    stamps = sim_batch._ShardManifest._STATE_FIELDS
    order = list(stamps)
    state = "launched" if phase == "allocated" else phase
    evidence = {"allocation_confirmed": True} if phase == "allocated" else {}
    if current in order and order.index(current) >= order.index(state):
        if evidence and entry.get("allocation_confirmed") is not True:
            return {**entry, **evidence}
        return None
    updated = {**entry, "state": state, **evidence}
    field = stamps[state]
    if entry.get(field) is None:
        updated[field] = datetime.now(timezone.utc).isoformat()
    return updated


def stamp_entry(manifest: sim_batch._ShardManifest, index: int, field: str) -> None:
    """Set ``field`` on shard ``index`` to the current UTC time and publish
    the map: a fact observed about the job that never advances its ``state``
    -- ``interrupted_at`` (issue #8518), ``unstarted_waited_at`` (issue
    #10613) -- so the entry keeps its ``job_id``. A stamp already set is
    kept."""
    key = str(index)
    with manifest._lock:
        entry = manifest._entries.get(key) or manifest.prior.get(key)
        if entry is None:
            return
        entry = manifest._entries.setdefault(key, dict(entry))
        if entry.get(field) is None:
            entry[field] = datetime.now(timezone.utc).isoformat()
        manifest._flush_locked()


def confirm_finished_allocation(path: str, job_id: str, *, sharded: bool) -> None:
    """Merge a late sighting into the current record under output ownership.

    Another run may have replaced the receipt or repurposed a shard index
    since the original worker released the directory.
    """
    from . import _warn, sim_batch_receipt
    from .output_lock import OutputLockError, hold_output_dir

    try:
        with hold_output_dir(os.path.dirname(path)):
            document = sim_batch_receipt._read_receipt_file(path)
            if document is None:
                return
            rows = document.get("shards", []) if sharded else [document]
            if not isinstance(rows, list):
                return
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or row.get("job_id") != job_id
                    or row.get("allocation_confirmed") is True
                ):
                    continue
                if sharded:
                    row.update(advance_entry(row, "allocated") or {})
                else:
                    row["allocation_confirmed"] = True
                sim_batch._write_batch_receipt(path, document)
                return
    except OutputLockError as exc:
        _warn.warn(f"klt sim: could not record allocation of {job_id}: {exc}")


def _records(entry: dict[str, Any], units: list[str], digest: str) -> bool:
    """Whether an entry records exactly ``units`` (a legacy one without a
    unit list is trusted by its digest alone)."""
    return entry["units_sha256"] == digest and entry.get("units", units) == units


def _kept_entry(
    prior: dict[str, dict[str, Any]],
    taken: set[str],
    probed: dict[str, Any],
    key: str,
    units: list[str],
    digest: str,
) -> tuple[str, dict[str, Any]] | None:
    """The prior entry a shard of ``units`` at index ``key`` keeps: its own
    when that still records exactly these units, else the lowest *attached*
    index that does (issue #10613) -- a resumed plan moves a kept shard only
    when its own index is gone, and any other entry is matched by position
    alone, as before. An entry an earlier shard took, or one a resume gave up,
    is passed over; ``None`` when the shard needs a new job."""
    own = prior.get(key)
    if own is not None and _records(own, units, digest) and not given_up(own, probed):
        return key, own
    moved = sorted(
        (k for k in prior if k != key and attached(prior[k], probed)), key=int
    )
    for candidate in moved:
        if candidate not in taken and _records(prior[candidate], units, digest):
            return candidate, prior[candidate]
    return None


def dispatch_entries(
    prior: dict[str, dict[str, Any]],
    shards: Sequence[Sequence[Any]],
    probed: dict[str, Any] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Plan the whole dispatch, separating reusable jobs from new pending
    jobs. A shard keeps the prior entry that records exactly its units
    (:func:`_kept_entry`), re-indexed to the shard's place; ``probed`` is the
    harvest's record (issue #10613), which says what was given up and which
    entries may have moved."""
    reusable: dict[str, dict[str, Any]] = {}
    pending: dict[str, dict[str, Any]] = {}
    taken: set[str] = set()
    for index, points in enumerate(shards):
        if not points:
            continue
        key, units = str(index), [p.corner_id for p in points]
        digest = sim_batch._ids_digest(units)
        kept = _kept_entry(prior, taken, probed or {}, key, units, digest)
        if kept is None:
            pending[key] = pending_entry(
                index, sim_batch.new_job_id(), digest, units=units
            )
            continue
        taken.add(kept[0])
        reusable[key] = {**kept[1], "index": index, "units": units}
    return reusable, pending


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
) -> list[dict[str, Any]]:
    """The active dispatch entries in index order, including prior job states."""
    merged = {**prior, **entries}
    return [merged[key] for key in sorted(merged, key=int) if int(key) < hosts]


def written_map(
    in_place: list[dict[str, Any]],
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
        "shards": [*in_place, *kept],
    }


def map_document(
    manifest: sim_batch._ShardManifest, entries: dict[str, dict[str, Any]] | None = None
) -> dict[str, Any]:
    """The shard map a manifest writes: its schema version and resume
    fingerprint, the recorded job location and request identity, and the
    shards (:func:`written_map`). A writer can supply the entries it intends to
    commit while the manifest still holds the last published state."""
    if entries is None:
        entries = manifest._entries
    return {
        "schema_version": 1,
        "fingerprint": manifest._fingerprint,
        **manifest._location,
        **written_map(
            in_place_entries(manifest.prior, entries, manifest.hosts),
            manifest.hosts,
            manifest._retained,
        ),
    }


def _publish_batch_json(path: str, document: dict[str, Any]) -> None:
    """Write ``document`` as JSON through a temp file and a rename, so a
    reader never sees a half-written file. An :class:`OSError` propagates
    after the temp file is removed."""
    tmp_path = f"{path}.tmp.{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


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
) -> list[list[Any]]:
    """The shard grouping ``--attach`` reads from the map's own recorded unit
    lists rather than by slicing the request ``hosts`` ways (issue #8440).

    A map a ``--resume`` wrote lists the harvested shards beside the
    replacement ones, so its shards are no longer the contiguous slices of the
    request that ``hosts`` implies; the entry's ``units`` (checked against its
    ``units_sha256``) say what each job ran. Entries at an index ``>= hosts``
    are ignored, as the map writer ignores them (#8446). A unit no usable
    entry covers is returned as one trailing group, which the attach reports
    lost. Legacy entries are recovered independently by digest."""
    entries = {int(key): entry for key, entry in prior.items() if 0 <= int(key) < hosts}
    recover_legacy_units(entries.values(), corner_points, hosts)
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
    from the shard map (:func:`recorded_shards`); a ``--resume`` that found a
    retained map keeps the shards still attached to their jobs (issue #10613)."""
    if attach_only and manifest is not None:
        return recorded_shards(manifest.prior, corner_points, hosts)
    if manifest is not None and manifest.prior:
        return resumed_shards(manifest, corner_points, hosts)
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
