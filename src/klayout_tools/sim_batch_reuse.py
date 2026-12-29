"""What a ``batch`` ``--resume`` says about the ``models.lib`` its corners ran
under (issue #10653).

A request's ``models.lib`` can be one the worker reads from its own PDK
(``models.pdk`` with a PDK-relative ``lib``, or a ``$PDK_ROOT/...`` path). The
submitting host cannot see that file, so when the runner image changes between
an interrupted run and its ``--resume``, the resumed report put corners
simulated under the old library beside corners simulated under the new one and
said nothing: ``models_lib_comparison`` compares each worker with the client,
never the workers with each other, and a checkpoint kept no library identity.

The identity is the ``runner_models_lib_sha256`` each job reports, beside the
``corner_ids`` of the corners it returned. This module gathers that evidence
for each corner of a resumed report -- from this invocation's job blocks, else
from what the checkpoint recorded -- and reports it as
``environment.resume.models_lib_reuse``: ``match`` (one library), ``mismatch``
(two or more) or ``not_comparable`` (a corner's library could not be
identified). The last two also add one ``severity: "warning"`` entry to the
report's top-level ``diagnostics[]``. Nothing here changes a status or an exit
code, and no verdict stops the reuse.

Only the corners that load ``models.lib`` count. A process corner selects a
section of it; a corner with no process axis, or one whose every section names
its own library, never reads it, so the worker's hash says nothing about them.

The record of the libraries that ``checkpoint.json`` and the completion record
``batch-complete.json`` both keep lives here too (:func:`recorded_payload`,
:func:`recorded_libraries`): the key is a ``batch`` concern, not theirs.

The init observation each worker reports (issue #11663) is kept the same way,
and for the same reason: a ``--resume`` does not re-read the job of a corner
it already holds (:func:`recorded_ngspice_init`, :func:`reused_ngspice_init`).
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from . import _warn, sim_staging
from ._digest import normalize_sha256
from .sim_batch_contract_worker import bounded_ngspice_init
from .sim_batch_fleet_rollups import job_records

if TYPE_CHECKING:
    from .sim import _ResolvedSimRequest

#: Top-level ``diagnostics[]`` code of a resumed report whose corners ran under
#: two or more worker model libraries (issue #10653).
REUSE_MISMATCH_CODE = "resume_models_lib_mixed"

#: Top-level ``diagnostics[]`` code of a resumed report with a corner whose
#: worker model library could not be identified (issue #10653).
REUSE_UNVERIFIED_CODE = "resume_models_lib_unverified"

#: Both codes, for ``sim._GRADING_MARKER_CODES``: a report-level record
#: written after grading, which ``options.fail_on_diagnostic`` cannot select.
REUSE_CODES = (REUSE_MISMATCH_CODE, REUSE_UNVERIFIED_CODE)

#: ``reason`` of a ``not_comparable`` block: a job of this invocation reported
#: no library hash for the corners it ran.
RUNNER_HASH_UNAVAILABLE = "runner_hash_unavailable"

#: ``reason`` of a ``not_comparable`` block: an earlier run's result was
#: reused and nothing recorded which library produced it.
REUSED_IDENTITY_UNAVAILABLE = "reused_identity_unavailable"

#: The checkpoint and completion-record key: ``{corner_id: models_lib_sha256}``.
RECORDED_LIBRARIES = "worker_models_lib_sha256"

#: The checkpoint and completion-record key: the distinct ``observations[]``
#: and, under ``corners``, each corner's index into them.
RECORDED_NGSPICE_INIT = "worker_ngspice_init"

#: Corner ids a warning names at most; the block lists them all.
_NAMED_IDS = 4

_WHERE = "environment.resume.models_lib_reuse lists every corner by library"

__all__ = [
    "RECORDED_LIBRARIES",
    "RECORDED_NGSPICE_INIT",
    "REUSE_CODES",
    "REUSE_MISMATCH_CODE",
    "REUSE_UNVERIFIED_CODE",
    "REUSED_IDENTITY_UNAVAILABLE",
    "RUNNER_HASH_UNAVAILABLE",
    "diagnostic",
    "models_lib_reuse",
    "recorded_init_payload",
    "recorded_libraries",
    "recorded_ngspice_init",
    "recorded_payload",
    "reused_ngspice_init",
    "worker_models_lib_by_corner",
    "worker_ngspice_init_by_corner",
]


def _job_blocks(remote_environment: Any) -> list[dict[str, Any]]:
    """The job blocks of an ``environment.remote``: each ``fleet[]`` member
    under sharding, else the single job's block itself."""
    if not isinstance(remote_environment, dict):
        return []
    fleet = remote_environment.get("fleet")
    if not isinstance(fleet, list):
        return [remote_environment]
    return [entry for entry in fleet if isinstance(entry, dict)]


def _reported_by_corner(
    remote_environment: dict[str, Any] | None,
) -> dict[str, str | None]:
    """``{corner_id: models_lib_sha256 | None}`` for every corner the job
    blocks of ``remote_environment`` name (``corner_ids``): the hash each
    job's runner reported, or ``None`` when it reported none."""
    reported: dict[str, str | None] = {}
    for block in _job_blocks(remote_environment):
        ids = block.get("corner_ids")
        if not isinstance(ids, list):
            continue
        digest = normalize_sha256(block.get("runner_models_lib_sha256"))
        for corner_id in ids:
            if isinstance(corner_id, str):
                reported[corner_id] = digest
    return reported


def worker_models_lib_by_corner(
    remote_environment: dict[str, Any] | None,
) -> dict[str, str]:
    """``{corner_id: models_lib_sha256}`` for every corner the job blocks of
    ``remote_environment`` name whose runner reported a library hash
    (issue #10653): what a batch checkpoint records beside the corners a
    ``--resume`` may later reuse."""
    return {
        corner_id: digest
        for corner_id, digest in _reported_by_corner(remote_environment).items()
        if digest is not None
    }


def worker_ngspice_init_by_corner(
    remote_environment: dict[str, Any] | None,
) -> dict[str, dict[str, Any] | None]:
    """``{corner_id: ngspice_init | None}`` for every corner the job records
    of ``remote_environment`` name (issue #11663): the bounded block each job's
    worker reported, or ``None`` when it reported no usable one."""
    named: dict[str, dict[str, Any] | None] = {}
    for record in job_records(remote_environment):
        ids = record.get("corner_ids") if record else None
        if not record or not isinstance(ids, list):
            continue
        block = bounded_ngspice_init(record.get("worker_environment"))
        named.update((cid, block) for cid in ids if isinstance(cid, str))
    return named


def recorded_payload(
    recorded: dict[str, str], completed: Container[str]
) -> dict[str, Any]:
    """The keys that keep ``recorded``, each corner's worker library, in a
    checkpoint or completion record (issue #10653): the entries whose corner
    ``completed`` still records, or ``{}`` when none is left -- a document
    that recorded no evidence keeps its original keys."""
    kept = {
        corner_id: value
        for corner_id, value in recorded.items()
        if corner_id in completed
    }
    return {RECORDED_LIBRARIES: kept} if kept else {}


def recorded_init_payload(
    recorded: dict[str, Any], completed: Container[str]
) -> dict[str, Any]:
    """:func:`recorded_payload` for the init observations (issue #11663). Each
    distinct one is written once: it can hold 32 KB of init lines, and a
    campaign has thousands of corners."""
    observations: list[dict[str, Any]] = []
    seen: dict[int, int] = {}  # the corners of one job share one block
    corners: dict[str, int] = {}
    for corner_id, block in recorded.items():
        if corner_id not in completed or not block:
            continue
        index = seen.get(id(block))
        if index is None:
            if block not in observations:
                observations.append(block)
            index = seen[id(block)] = observations.index(block)
        corners[corner_id] = index
    if not corners:
        return {}
    return {RECORDED_NGSPICE_INIT: {"observations": observations, "corners": corners}}


def recorded_ngspice_init(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{corner_id: ngspice_init}`` the checkpoint or completion record
    ``document`` recorded for its corners (issue #11663), each bounded again;
    ``{}`` when it recorded none."""
    recorded = document.get(RECORDED_NGSPICE_INIT)
    if not isinstance(recorded, dict):
        return {}
    observations = recorded.get("observations")
    corners = recorded.get("corners")
    if not isinstance(observations, list) or not isinstance(corners, dict):
        return {}
    blocks = [bounded_ngspice_init({"ngspice_init": value}) for value in observations]
    return {
        str(corner_id): block
        for corner_id, index in corners.items()
        if type(index) is int and 0 <= index < len(blocks) and (block := blocks[index])
    }


def recorded_libraries(document: dict[str, Any]) -> dict[str, str]:
    """``{corner_id: models_lib_sha256}`` the checkpoint or completion record
    ``document`` recorded for its corners (issue #10653), or ``{}`` when it
    recorded none or its entry is malformed."""
    recorded = document.get(RECORDED_LIBRARIES)
    if not isinstance(recorded, dict):
        return {}
    return {
        str(corner_id): digest
        for corner_id, digest in recorded.items()
        if isinstance(digest, str) and digest
    }


def _ran(corner: dict[str, Any]) -> bool:
    """Whether ``corner`` is a result, not the report synthesized for a unit
    that never ran: such a corner has no library to identify."""
    from .sim_batch_resume import NEVER_RAN_CODES

    return not any(
        isinstance(diagnostic, dict) and diagnostic.get("code") in NEVER_RAN_CODES
        for diagnostic in corner.get("diagnostics") or ()
    )


def reused_ngspice_init(
    reused: dict[str, dict[str, Any]], checkpoint: Any
) -> list[dict[str, Any] | None]:
    """The init observations of the ``reused`` corners (issue #11663): one per
    corner that ran, as recorded with its result; ``None`` where nothing was. A
    job record naming the corner is no substitute: ``corner_ids`` also lists
    the rows a job skipped, whose results something else produced."""
    recorded = {} if checkpoint is None else checkpoint.worker_ngspice_init
    return [
        recorded.get(corner_id) for corner_id, corner in reused.items() if _ran(corner)
    ]


def models_lib_reuse(
    run: _ResolvedSimRequest,
    backend: str,
    corners: Sequence[dict[str, Any]],
    reused: Iterable[str],
    remote_environment: dict[str, Any] | None,
    checkpoint: Any,
) -> dict[str, Any] | None:
    """``environment.resume.models_lib_reuse`` (issue #10653), or ``None``
    when there is nothing to compare: not a ``batch`` ``--resume``, no corner
    loads ``models.lib``, the library ships with the job
    (``options.stage_model_inputs``, whose bytes the resume fingerprint
    already keys), or no corner that loads it ran.

    ``run`` is the resolved request, ``corners`` the report's, ``reused`` the
    corner ids whose results an earlier run produced, ``remote_environment``
    the report's final ``environment.remote`` and ``checkpoint`` the run's,
    for the libraries it recorded. Each ``libraries[]`` entry is one worker
    library -- its ``runner_models_lib_sha256``, ``null`` when no job reported
    one -- with its ``corner_ids`` in report order and how many of them were
    ``reused``.
    """
    from .sim import needs_models_lib

    loading = {
        point.corner_id for point in run.corner_points if needs_models_lib(point)
    }
    if not (run.resume and backend == "batch" and loading):
        return None
    if sim_staging.stage_model_inputs_requested(run.request):
        return None
    reported = _reported_by_corner(remote_environment)
    earlier = {} if checkpoint is None else checkpoint.worker_models_lib
    from_earlier = set(reused)
    libraries: dict[str | None, dict[str, Any]] = {}
    for corner in corners:
        corner_id = str(corner["corner_id"])
        if corner_id not in loading or not _ran(corner):
            continue
        digest = reported.get(corner_id) or earlier.get(corner_id)
        library = libraries.setdefault(
            digest,
            {"runner_models_lib_sha256": digest, "corner_ids": [], "reused": 0},
        )
        library["corner_ids"].append(corner_id)
        library["reused"] += corner_id in from_earlier
    if not libraries:
        return None
    block: dict[str, Any] = {
        "status": _status(libraries),
        "libraries": list(libraries.values()),
    }
    if block["status"] == "match":
        return block
    if block["status"] == "mismatch":
        block["warning"] = _mismatch_warning(block["libraries"])
        return block
    block["reason"], block["warning"] = _unverified(block["libraries"], reported)
    return block


def _status(libraries: dict[str | None, dict[str, Any]]) -> str:
    """``mismatch`` when two or more libraries are identified, else
    ``not_comparable`` when a corner's is not, else ``match``."""
    if sum(1 for digest in libraries if digest) >= 2:
        return "mismatch"
    return "not_comparable" if None in libraries else "match"


def _short(digest: str | None) -> str:
    return f"sha256 {digest[:12]}" if digest else "an unidentified library"


def _corners(ids: Sequence[str]) -> str:
    """``ids`` as prose: how many corners, and the first few of them."""
    named = ", ".join(ids[:_NAMED_IDS])
    if len(ids) > _NAMED_IDS:
        named += f", ... (+{len(ids) - _NAMED_IDS} more)"
    return f"{len(ids)} corner{'' if len(ids) == 1 else 's'} ({named})"


def _mismatch_warning(libraries: Sequence[dict[str, Any]]) -> str:
    identified = [entry for entry in libraries if entry["runner_models_lib_sha256"]]
    each = "; ".join(
        f"{_corners(entry['corner_ids'])} ran under "
        f"{_short(entry['runner_models_lib_sha256'])}, {entry['reused']} reused"
        for entry in libraries
    )
    return (
        "this --resume report combines corners that ran under "
        f"{len(identified)} different model libraries read by the batch "
        f"workers from their own PDK: {each}. Results from different libraries "
        f"may not be comparable. {_WHERE}; to simulate the whole request under "
        "one library, run it again without --resume in a new output directory"
    )


def _unverified(
    libraries: Sequence[dict[str, Any]], reported: dict[str, str | None]
) -> tuple[str, str]:
    """``(reason, warning)`` for a block with an unidentified library and at
    most one identified. The warning names the corners whose job reported no
    hash apart from those nothing was recorded for; when it has both,
    ``reason`` is the job's."""
    digests = [entry["runner_models_lib_sha256"] for entry in libraries]
    unnamed: list[str] = libraries[digests.index(None)]["corner_ids"]
    silent = [corner_id for corner_id in unnamed if corner_id in reported]
    unrecorded = [corner_id for corner_id in unnamed if corner_id not in reported]
    causes = []
    if silent:
        causes.append(
            f"the batch job(s) that ran {_corners(silent)} reported no "
            "models_lib hash (a runner image that predates it, or a job that "
            "failed before reporting)"
        )
    if unrecorded:
        causes.append(
            f"no worker library hash was recorded for {_corners(unrecorded)} "
            "reused from an earlier run"
        )
    known = next((digest for digest in digests if digest), None)
    others = f"the other corners ({_short(known)})" if known else "each other"
    return RUNNER_HASH_UNAVAILABLE if silent else REUSED_IDENTITY_UNAVAILABLE, (
        "this --resume report cannot say whether its corners ran under one "
        f"model library: {'; '.join(causes)}, so they may not have run under "
        f"the same library as {others}. {_WHERE}"
    )


def diagnostic(block: dict[str, Any] | None) -> dict[str, Any] | None:
    """The top-level ``diagnostics[]`` entry of a ``models_lib_reuse`` block
    that is not a ``match`` (issue #10653), with its ``klt sim: warning:``
    line on stderr; ``None`` for a ``match`` or when there is no block."""
    if block is None or block["status"] == "match":
        return None
    _warn.warn(f"klt sim: warning: {block['warning']}")
    return {
        "code": REUSE_MISMATCH_CODE
        if block["status"] == "mismatch"
        else REUSE_UNVERIFIED_CODE,
        "severity": "warning",
        "message": block["warning"],
    }
