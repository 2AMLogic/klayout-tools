"""Which batch artifacts can say what ``options.ngspice_init`` produced them
(issue #11270).

The resume fingerprint did not always key those lines, so a shard map or
completion record written before it did matches a request with or without
them. One is used only when it carries :data:`MARKER` (its fingerprint keys
the lines) or a request digest naming this exact request. Anything else is
refused before a result is reused or a job is submitted.
"""

from __future__ import annotations

from typing import Any, NoReturn

from . import sim_batch
from .sim_checkpoint_file import INIT_KEYED
from .sim_errors import SimError

#: Added to new shard maps and completion records, never to a legacy rewrite.
MARKER = {INIT_KEYED: True}


def _refuse(what: str, then: str) -> NoReturn:
    raise SimError(
        f"{what} was written before options.ngspice_init was fingerprinted, with "
        f"nothing to show which lines produced it; {then}",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def refuse_record(path: str, document: dict[str, Any], request: dict[str, Any]) -> None:
    """A completion record, before ``--resume`` replays it."""
    from . import sim_batch_shards  # deferred: it imports this module

    if document.get(INIT_KEYED) is True or document.get(
        "request_sha256"
    ) == sim_batch_shards.resume_request_sha256(request):
        return
    _refuse(
        f"--resume: completion record {path}",
        "delete it or drop --resume to run the request again",
    )


def refuse_map(
    action: str, path: str, document: dict[str, Any], request: dict[str, Any]
) -> None:
    """Check the loaded map before collecting or retaining its jobs."""
    from . import sim_batch_shard_fingerprint, sim_batch_shards

    if document.get(INIT_KEYED) is True:
        return
    if document.get("request_sha256") in (
        sim_batch_shards.request_sha256(request),
        sim_batch_shards.legacy_request_sha256(request),
    ):
        return
    if action == "--attach":
        then = sim_batch_shard_fingerprint.kept_map_route(document)
    elif action == "--submit-only":
        then = "use a distinct -o directory to submit the request again"
    else:
        then = "delete it and run the request again"
    _refuse(f"{action}: shard map {path}", then)
