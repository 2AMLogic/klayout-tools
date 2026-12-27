"""The two identity digests a completion record is matched on (issue #8379):
which units it covers and which resolved circuit they ran. Split out of
:mod:`sim_batch_complete`, which re-imports them under the same names, to keep
that module under its file-size ceiling."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from . import sim_closure_paths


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
