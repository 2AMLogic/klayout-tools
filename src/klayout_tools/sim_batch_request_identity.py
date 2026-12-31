"""Request digests that tie a ``batch`` job back to the request it came from.

Shard maps, submit receipts, completion records and checkpoints each compare
one of these. :mod:`klayout_tools.sim_batch_shards` re-exports them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

#: ``request.batch`` fields that steer submission only (how long to wait for
#: spot capacity or for one launch command, how many jobs to keep in flight) and
#: never change what a shard computes. They are left out of
#: :func:`request_sha256` so a sharded ``--submit-only --wait-for-capacity`` can
#: be collected by an ``--attach <map>`` that (by design) cannot repeat that flag
#: (issue #4878), and a ``--resume`` after a launch timeout can raise
#: ``launch_timeout_s`` (issue #11162).
_SUBMISSION_ONLY_BATCH_FIELDS = (
    "capacity_wait_s",
    "launch_timeout_s",
    "max_concurrent_jobs",
)


def _canonical_sha256(document: Any) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def legacy_request_sha256(request: dict[str, Any]) -> str:
    """The digest of the whole request document, as maps written before
    issue #4878 recorded it; ``--attach`` still accepts it."""
    return _canonical_sha256(request)


def request_sha256(request: dict[str, Any]) -> str:
    """Digest of the request document (canonical JSON), so a caller can tie a
    later status read back to the request it submitted. Submission-only
    ``batch`` fields (:data:`_SUBMISSION_ONLY_BATCH_FIELDS`) are excluded."""
    return _canonical_sha256(without_submission_only(request))


def corner_request_sha256(request: dict[str, Any]) -> str:
    """:func:`request_sha256` that also drops a ``batch`` block the exclusion
    emptied, so a request that never had one (``--wait-for-capacity`` folds
    ``batch.capacity_wait_s`` in) hashes the same as the original file
    (issue #5194). Used by corner receipts and shard maps."""
    return _canonical_sha256(without_submission_only(request, drop_empty=True))


receipt_request_sha256 = corner_request_sha256


def dispatched_request_sha256(request: dict[str, Any]) -> str:
    """What a blocking run records as ``dispatch_request_sha256``:
    :func:`corner_request_sha256` without ``models.pdk_expect`` and
    ``options.require_pdk_match``. Those select the PDK requirement, which the
    resume fingerprint already keys (issue #10900), so a retry that drops an
    equivalent pin still names the same jobs."""
    return corner_request_sha256(_without_pdk_selectors(request))


def collection_request_sha256(request: dict[str, Any]) -> str:
    """What a request must still match to collect a job under the identity its
    worker was given: everything but where and how jobs are dispatched
    (``backend``, ``batch``, ``remote``) and the PDK selectors the resume
    fingerprint keys. ``options`` stay, so raising a timeout reruns a corner."""
    kept = _without_pdk_selectors(request)
    return _canonical_sha256(
        {k: v for k, v in kept.items() if k not in _EXECUTION_ONLY_FIELDS}
    )


def _without_pdk_selectors(request: dict[str, Any]) -> dict[str, Any]:
    kept = dict(request)
    for section, field in (
        ("models", "pdk_expect"),
        ("options", "require_pdk_match"),
    ):
        block = kept.get(section)
        if isinstance(block, dict):
            kept[section] = {k: v for k, v in block.items() if k != field}
            if not kept[section]:
                del kept[section]
    return kept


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
    them (``options.retry_on_convergence_error``). A field added later prevents
    reuse unless it is listed as execution-only."""
    kept = {k: v for k, v in request.items() if k not in _EXECUTION_ONLY_FIELDS}
    options = kept.get("options")
    if isinstance(options, dict):
        del kept["options"]
        options = {k: v for k, v in options.items() if k not in _EXECUTION_ONLY_OPTIONS}
        if options:
            kept["options"] = options
    return _canonical_sha256(kept)


def without_submission_only(
    request: dict[str, Any], *, drop_empty: bool = False
) -> dict[str, Any]:
    """The request fields used to identify and collect an already submitted job."""
    batch = request.get("batch")
    if drop_empty and batch == {}:
        return {k: v for k, v in request.items() if k != "batch"}
    if not (
        isinstance(batch, dict)
        and any(k in batch for k in _SUBMISSION_ONLY_BATCH_FIELDS)
    ):
        return request
    kept = {k: v for k, v in batch.items() if k not in _SUBMISSION_ONLY_BATCH_FIELDS}
    if drop_empty and not kept:
        return {k: v for k, v in request.items() if k != "batch"}
    return {**request, "batch": kept}


def request_section_digests(
    request: dict[str, Any], *, split_options: bool | None = None
) -> dict[str, str]:
    """Hash each request field, splitting batch and nonempty options by key.

    When comparing an existing map, use the granularity it recorded for options.
    """
    if split_options is None:
        split_options = bool(request.get("options"))
    sections: dict[str, str] = {}
    for key, value in without_submission_only(request).items():
        if isinstance(value, dict) and (
            key == "batch" or (key == "options" and split_options)
        ):
            for sub, sub_value in value.items():
                sections[f"{key}.{sub}"] = _canonical_sha256(sub_value)[:12]
        else:
            sections[key] = _canonical_sha256(value)[:12]
    return sections


def differing_request_fields(
    recorded: dict[str, str], request: dict[str, Any]
) -> list[str]:
    """Fields whose digest differs between a map's record and ``request``."""
    split_options = None
    if any(key.startswith("options.") for key in recorded):
        split_options = True
    elif "options" in recorded:
        split_options = False
    current = request_section_digests(request, split_options=split_options)
    return sorted(
        key
        for key in set(recorded) | set(current)
        if recorded.get(key) != current.get(key)
    )


#: Where a submit receipt and a shard map keep a corner request's submitted
#: ``options.timeout_s`` (issue #11882). ``--timeout-s`` is folded into that
#: field before the request is digested, and a later ``--attach`` without the
#: flag cannot recover the value from a digest.
SUBMITTED_TIMEOUT_KEY = "submitted_timeout_s"


def submitted_timeout(request: dict[str, Any]) -> dict[str, Any]:
    """The :data:`SUBMITTED_TIMEOUT_KEY` entry to record for ``request``."""
    value = (request.get("options") or {}).get("timeout_s")
    if value is None or "decks" in request or "commands" in request:
        return {}
    return {SUBMITTED_TIMEOUT_KEY: value}


def timeout_hint(record: dict[str, Any], request: dict[str, Any]) -> str:
    """The clause a request-mismatch refusal appends when ``record`` (a receipt
    or shard map) holds a timeout ``request`` does not carry, else ``""``.

    ``--timeout-s`` is parsed as a float that must be positive, and ``600.0``
    digests apart from ``600``: a recorded integer, or a float at or below
    zero, can only be restored in the request file.

    A shard-map ``--attach`` can also launch a shard the submit left unlaunched,
    so a map listing one as ``submitted`` says that too."""
    recorded = record.get(SUBMITTED_TIMEOUT_KEY)
    current = (request.get("options") or {}).get("timeout_s")
    if not isinstance(recorded, (int, float)) or (
        type(current) is type(recorded) and current == recorded
    ):
        return ""
    if isinstance(recorded, float) and recorded > 0:
        shown = int(recorded) if recorded.is_integer() else recorded
        hint = f"; submitted with options.timeout_s {shown}: pass --timeout-s {shown}"
    else:
        kind = "an integer" if isinstance(recorded, int) else "a value"
        hint = (
            f"; submitted with options.timeout_s {recorded}, {kind} "
            "--timeout-s cannot express: set it in the request file"
        )
    rows = record.get("shards") or []  # a shard map's; a receipt has none
    if any(isinstance(row, dict) and row.get("state") == "submitted" for row in rows):
        hint += (
            ". If a shard listed as submitted never started, a plain --attach or "
            "--resume can launch it even if the submitter heartbeat cannot be read. "
            "Use --attach --collect-partial to collect without launching"
        )
    return hint


def shard_map_request_fields(request: dict[str, Any]) -> dict[str, Any]:
    """The request identity a shard map records (issue #4878)."""
    return {
        "request_sha256": corner_request_sha256(request),
        "request_sections": request_section_digests(request),
        **submitted_timeout(request),
    }
