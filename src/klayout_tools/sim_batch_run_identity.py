"""What names the run a completion record or a checkpoint came from: the
request fields its corners depend on, its units and its resolved circuit.
Split out of :mod:`sim_batch_complete` and :mod:`sim_batch_shards` for size."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
from typing import Any

from . import sim_batch, sim_closure_paths
from .sim_batch_shards import _canonical_sha256

#: Request fields that decide where a corner runs, for how long and what is
#: kept afterwards, never what it measures. A resume may change them (raise a
#: timeout, ask for another instance) and still reuse finished corners.
_EXECUTION_ONLY_FIELDS = frozenset({"backend", "batch", "remote"})
_EXECUTION_ONLY_OPTIONS = frozenset(
    {
        "fail_fast_probe",
        "keep_artifacts",
        "max_workers",
        "mem_per_worker_mb",
        "progress_interval_s",
        "resume",
        "timeout_s",
        "wall_clock_budget_s",
    }
)


def resume_request_sha256(request: dict[str, Any]) -> str:
    """Digest of the request fields a finished corner depends on, for the
    checkpoint and the completion record. The resume fingerprint omits some of
    them (``options.ngspice_init``). Everything outside the two execution-only
    sets above counts, so a field added later prevents reuse until listed."""
    kept = {k: v for k, v in request.items() if k not in _EXECUTION_ONLY_FIELDS}
    options = kept.get("options")
    if isinstance(options, dict):
        del kept["options"]
        options = {k: v for k, v in options.items() if k not in _EXECUTION_ONLY_OPTIONS}
        if options:
            kept["options"] = options
    return _canonical_sha256(kept)


def map_records_request(artifacts_dir: str) -> bool:
    """Whether the shard map in ``artifacts_dir`` names the request its jobs
    were submitted from. Only ``--submit-only`` records one; corners harvested
    from any other map cannot be tied to a request."""
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get("request_sha256") is not None
    except (OSError, ValueError, AttributeError):
        return False


def units_sha256(corner_points: Sequence[Any]) -> str:
    """Digest of each unit's identity, in request order: its corner id plus
    the Monte Carlo sample index and seeds it draws. The record's own seed
    check: corner ids carry no seeds and the fingerprint carries the drawn
    ones only via #8390, so this is what tells a seed-42 record from a
    seed-43 request wherever the fingerprint alone does not."""
    units = [
        [point.corner_id, point.sample_index, point.mc_seed] for point in corner_points
    ]
    blob = json.dumps(units, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def netlist_identity(digests: Any) -> str | None:
    """Digest of the resolved circuit: the top netlist's bytes plus the
    ``.include`` closure (every transitive file's path and bytes). ``None``
    when either is unavailable, or when a closure entry is unhashed (a
    directive left to the executing host: ``sha256`` ``None``) -- only that
    host holds the file's bytes, so its descriptor reads the same whatever
    the file holds now and an identity over it would match an edited file.
    The identity then cannot prove a record still describes this circuit, so
    :func:`sim_batch_complete.load` refuses rather than guess."""
    closure = getattr(digests, "closure", {}).get("netlist_closure")
    top = getattr(digests, "sha256", None)
    if top is None or closure is None:
        return None
    if any(
        not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str)
        for entry in closure
    ):
        return None
    # Naming an ignored include (#10246) must not change which run this is.
    entries = sim_closure_paths.default_shape(closure)
    blob = json.dumps([top, entries], sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
