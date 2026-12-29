"""``--attach`` routing for ``klt sim`` (issue #2978; ``--collect-partial``
and ``--adopt-legacy-fingerprint`` split out of :mod:`sim` to keep it under
its size ceiling)."""

from __future__ import annotations

from typing import Any

from . import sim_batch_legacy_fingerprint
from .sim_errors import SimError


def select_decks(
    request: dict[str, Any], job_id: str | None, ids: list[str]
) -> dict[str, Any]:
    """Scope a single-job attach before it checks the job's submitted deck IDs."""
    from .sim_decks import DECKS_FIELD

    entries = request.get(DECKS_FIELD)
    if not isinstance(entries, list) or not job_id or job_id.endswith(".json"):
        raise SimError("--attach-deck requires a deck-list request and --attach JOB_ID")
    selected = [
        entry for entry in entries if isinstance(entry, dict) and entry.get("id") in ids
    ]
    if not ids or len({entry["id"] for entry in selected}) != len(ids):
        raise SimError("--attach-deck IDs must be distinct decks in the request")
    return {**request, DECKS_FIELD: selected}


def apply_attach(
    engine_kwargs: dict[str, Any],
    attach_job_id: str | None,
    backend: str,
    hosts: int,
    submit_only: bool = False,
    collect_partial: bool = False,
    resume: bool | None = None,
    adopt_legacy: bool = False,
) -> None:
    """Issue #2978: route ``--attach <job_id>`` to the batch backend. A bare job
    id needs a single job (``hosts == 1``); a sharded run is re-attached
    through its ``batch-shards.json`` shard map, which records its own shard
    count, so ``hosts`` is not gated there (issue #5777).

    ``adopt_legacy`` (``--adopt-legacy-fingerprint``, issue #11555) is refused
    where it has nothing to recover and otherwise reaches the batch backend."""
    if collect_partial and (
        attach_job_id is None or not attach_job_id.endswith(".json")
    ):
        raise SimError(
            "--collect-partial requires --attach <batch-shards.json> (a shard "
            "map); it reads each shard once instead of waiting",
            code="collect_partial_requires_attach",
        )
    if adopt_legacy:
        sim_batch_legacy_fingerprint.refuse_misapplied(
            resume, attach_job_id, collect_partial
        )
        if backend == "batch":
            engine_kwargs["adopt_legacy_fingerprint"] = True
    if attach_job_id is None:
        return
    is_shard_map = attach_job_id.endswith(".json")
    if backend != "batch":
        raise SimError(
            f"--attach resolved to backend {backend!r}. Retry with --backend batch."
        )
    if hosts != 1 and not is_shard_map:
        raise SimError(
            "--attach with a bare job ID requires a single job (hosts = 1). "
            "For a sharded run, attach with its batch-shards.json shard map."
        )
    if submit_only:
        raise SimError(
            "--attach and --submit-only are mutually exclusive: attach "
            "resumes an already-submitted job, submit-only launches a new one"
        )
    engine_kwargs["attach_job_id"] = attach_job_id
    if collect_partial:
        engine_kwargs["collect_partial"] = True
