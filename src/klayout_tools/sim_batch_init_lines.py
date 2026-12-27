"""Which batch artifacts can say what ``options.ngspice_init`` produced them
(issue #11270).

The resume fingerprint did not always key those lines, so a shard map or
completion record written before it did matches a request with or without
them. One is used only when it carries :data:`MARKER` (its fingerprint keys
the lines) or a request digest naming this exact request. Anything else is
refused before a result is reused or a job is submitted.
"""

from __future__ import annotations

import json
import os
from typing import Any

from . import sim_batch
from .sim_checkpoint_file import INIT_KEYED
from .sim_errors import SimError

#: Merged into every shard map and completion record written now.
MARKER = {INIT_KEYED: True}


def _refuse(what: str, document: dict[str, Any], accepted: tuple[str, ...], then: str):
    if document.get(INIT_KEYED) is True or document.get("request_sha256") in accepted:
        return
    raise SimError(
        f"{what} was written before options.ngspice_init was fingerprinted, with "
        f"nothing to show which lines produced it; {then}",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def _map_digests(request: dict[str, Any]) -> tuple[str, ...]:
    from . import sim_batch_shards  # deferred: it imports this module

    return (
        sim_batch_shards.request_sha256(request),
        sim_batch_shards.legacy_request_sha256(request),
    )


def refuse_record(path: str, document: dict[str, Any], request: dict[str, Any]) -> None:
    """A completion record, before ``--resume`` replays it."""
    from . import sim_batch_shards  # deferred: it imports this module

    _refuse(
        f"--resume: completion record {path}",
        document,
        (sim_batch_shards.resume_request_sha256(request),),
        "delete it or drop --resume to run the request again",
    )


def refuse_map(
    action: str, path: str, document: dict[str, Any], request: dict[str, Any]
) -> None:
    """A shard map, before ``--resume`` or ``--attach`` harvests its jobs."""
    _refuse(
        f"{action}: shard map {path}",
        document,
        _map_digests(request),
        "delete it and run the request again",
    )


def refuse_submit_over(
    artifacts_dir: str, fingerprint: str, request: dict[str, Any]
) -> None:
    """``--submit-only`` keeps a retained map's jobs on a fingerprint match
    alone, then records its own request as theirs, so it has to ask first."""
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        kept = document["fingerprint"] == fingerprint and document["shards"]
    except (OSError, ValueError, KeyError, TypeError):
        return  # no map, or one the manifest refuses as unreadable
    if kept:
        _refuse(
            f"--submit-only: shard map {path}",
            document,
            _map_digests(request),
            "use a distinct -o directory, or delete it to submit the request again",
        )
