"""Preflight checks for ``klt sim --cancel``: the shard map's shape, request
and destination (issue #12375), the stopped set's JSON files (issue #12616)
and the saved cancel records common to both.

Every refusal here comes before the first cancel and leaves the map untouched.
"""

from __future__ import annotations

import json
import math
from typing import Any

from . import (
    sim_batch,
    sim_batch_pdk,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_batch_submit_plan,
    sim_commands,
    sim_decks,
    sim_decks_shard_map,
)
from ._batch_common import is_job_id
from .sim_errors import SimError
from .sim_staging_data import STAGED_DATA_FILES_FIELD

#: The map row key holding the last cancel of that row's job.
CANCEL_FIELD = "cancel"

#: Row states that name a job which may be live.
CANCELLABLE = ("submitted", "launching", "launched")

#: The outcome fields carried between the map record and the report.
RECORD_KEYS = (
    "outcome",
    "attempted_at",
    "detail",
    "error_code",
    "hint",
    "status_state",
    "warnings",
    "unterminated_instances",
)

_OUTCOMES = (
    "cancelled",
    "finished",
    "nothing_to_cancel",
    "unterminated",
    "failed",
    "unknown",
)

#: Header fields that tie a map's jobs to one request and one destination.
_BINDING = (
    "fingerprint",
    "mode",
    "bucket_sha256",
    "jobs_prefix",
    "region",
    "profile",
    "request_sha256",
    sim_batch_shard_map.DISPATCH_DIGEST_FIELD,
)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A second key must never hide a job list, destination or previous outcome."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _finite_float(text: str) -> float:
    """Reject non-JSON constants and literals that would be rewritten as infinity."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def read_set_json(path: str) -> Any:
    """Decode a set manifest or its supporting fleet evidence without ambiguity."""
    with open(path, encoding="utf-8") as handle:
        return json.load(
            handle,
            object_pairs_hook=_unique_object,
            parse_constant=_finite_float,
            parse_float=_finite_float,
        )


def settled(record: dict[str, Any]) -> bool:
    """Whether an outcome shows there is nothing left to cancel. A first run
    and a repeat reading the saved record apply the same rule."""
    outcome = record.get("outcome")
    if outcome == "nothing_to_cancel":
        return record.get("status_state") in sim_batch.BATCH_TERMINAL_STATES
    return outcome in ("cancelled", "finished")


def binding(document: dict[str, Any]) -> dict[str, Any]:
    """What must not change between validating a map and writing a result."""
    return {key: document[key] for key in _BINDING if key in document}


def refusal(path: str, reason: str) -> SimError:
    return SimError(
        f"--cancel: shard map {path} {reason}. Nothing was cancelled",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def read_map(path: str) -> dict[str, Any]:
    """The map at ``path``, or :class:`ValueError` if it cannot be acted on."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if isinstance(document, dict) and document.get("mode") == sim_decks.DECK_MODE:
            # Validate the same deck document whose rows we will act on.
            document = sim_decks_shard_map.read_document(path, action="--cancel")
        _check_shape(document)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            f"is missing, unreadable, unsupported or inconsistent ({exc})"
        ) from exc
    return document


def _check_shape(document: Any) -> None:
    if not isinstance(document, dict):
        raise ValueError("not a JSON object")
    version = document["schema_version"]
    if type(version) is not int or version != 1:
        raise ValueError("unsupported schema_version")
    if not (isinstance(document["fingerprint"], str) and document["fingerprint"]):
        raise ValueError("invalid fingerprint")
    hosts = document["hosts"]
    if type(hosts) is not int or hosts < 1:
        raise ValueError("invalid hosts")
    rows = document["shards"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("shards must be a list of objects")
    states: tuple[str | None, ...] = (None, "pending", "collected", *CANCELLABLE)
    is_deck_map = document.get("mode") == sim_decks.DECK_MODE
    if is_deck_map != (sim_decks_shard_map.SLICES_KEY in document):
        raise ValueError("deck mode and deck_slices must agree")
    if is_deck_map:
        states = (*states, "failed")  # a deck shard held back before launch
    for row in rows:
        _check_row(row, states)
    _check_units(document)
    sim_batch_shard_map.replacement_job_ids(document)
    sim_batch_shard_map.active_entries(document, hosts)  # no duplicate slot or job


def _check_units(document: dict[str, Any]) -> None:
    """Each deck belongs to one shard, and a corner row's unit list matches its
    digest. The deck reader has already matched deck rows to ``deck_slices``."""
    slices = document.get(sim_decks_shard_map.SLICES_KEY)
    if slices is not None:
        decks = [deck for ids in slices for deck in ids]
        if len(set(decks)) != len(decks):
            raise ValueError("a deck is listed more than once")
        return
    for row in document["shards"]:
        if "units" in row and sim_batch_shard_map.recorded_units(row) is None:
            raise ValueError(f"shard {row['index']} units do not match its digest")


def _check_row(row: dict[str, Any], states: tuple[str | None, ...]) -> None:
    index = row["index"]
    if type(index) is not int or index < 0:
        raise ValueError(f"invalid shard index {index!r}")
    if not is_job_id(row["job_id"]):
        raise ValueError(f"invalid recorded job ID {row['job_id']!r}")
    if not isinstance(row["units_sha256"], str):
        raise ValueError(f"shard {index} has no units_sha256")
    if row.get("state") not in states:
        raise ValueError(f"shard {index} has unrecognized state {row.get('state')!r}")
    if not isinstance(row.get("location", {}), dict):
        raise ValueError(f"shard {index} has an invalid location")
    if CANCEL_FIELD in row and not _valid_record(row[CANCEL_FIELD], row["job_id"]):
        raise ValueError(f"shard {index} has an invalid cancel record")


def _valid_record(record: Any, job_id: str | None = None) -> bool:
    """Check a saved record. Only a shard row can retain a replaced job's record."""
    if not (isinstance(record, dict) and isinstance(record.get("job_id"), str)):
        return False
    if job_id is not None and record["job_id"] != job_id:
        return True  # another job's record is neither trusted nor shown
    texts = ("attempted_at", "detail", "error_code", "hint")
    lists = [record.get(key, []) for key in ("warnings", "unterminated_instances")]
    state = record.get("status_state")
    return (
        record.get("outcome") in _OUTCOMES
        and all(isinstance(record.get(key, ""), str) for key in texts)
        and (state is None or isinstance(state, str))
        and all(
            isinstance(items, list) and all(isinstance(item, str) for item in items)
            for items in lists
        )
        # Instances left running and the outcome that reports them go together.
        and bool(lists[1]) == (record["outcome"] == "unterminated")
        # The queued-job hint contradicts a settled outcome.
        and not (record.get("hint") and settled(record))
    )


def check_request(path: str, document: dict[str, Any], request: dict[str, Any]) -> None:
    """Refuse a request other than the one the map's jobs were submitted from,
    as far as the map records it. An older corner map records no request
    digest; an older deck map is still identified by its fingerprint."""
    slices = document.get(sim_decks_shard_map.SLICES_KEY)
    decks = request.get(sim_decks.DECKS_FIELD)
    other_kind = sim_commands.COMMANDS_FIELD in request or (slices is None) != (
        decks is None
    )
    if other_kind:
        raise refusal(path, "records a different kind of request from the one given")
    if slices is not None:
        known = {deck.get("id") for deck in decks or () if isinstance(deck, dict)}
        missing = sorted({i for ids in slices for i in ids} - known)
        if missing:
            raise refusal(path, f"names decks {missing} the request does not declare")
    digests = ("request_sha256", sim_batch_shard_map.DISPATCH_DIGEST_FIELD)
    recorded = any(key in document for key in digests)
    if not recorded and slices is None:
        return
    # None of these changes which jobs a request names: the PDK gate (its flag
    # is refused with ``--cancel``), the client switch ``options.resume``, and
    # the marker a submit adds for a netlist that ships data files.
    forms = [
        {**form, **marker}
        for base in (request, sim_batch_pdk.apply_request_gate(request, True))
        for form in sim_decks_shard_map.resume_switch_forms(base)
        for marker in ({}, {STAGED_DATA_FILES_FIELD: True})
    ]
    if recorded:
        differs = all(
            sim_batch_shards.shard_map_mismatch(document, form, require_digest=True)
            is not None
            for form in forms
        )
    else:
        differs = document["fingerprint"] not in {
            sim_batch_shards.request_sha256(form) for form in forms
        }
    if differs:
        raise refusal(
            path,
            "was submitted from a different request. Pass the request file and "
            "run overrides it was submitted with, or omit the request to cancel "
            "what the map records",
        )


def check_destination(document: dict[str, Any], config: sim_batch.BatchConfig) -> None:
    """Every part of the destination the map records, in its header or in a
    row, must be the one this command resolves to."""
    resolved = sim_decks_shard_map.job_location(config)
    records = [document, *(row.get("location", {}) for row in document["shards"])]
    differ = sorted(
        {
            key
            for record in records
            for key, value in resolved.items()
            if key in record and record[key] != value
        }
    )
    if differ:
        raise ValueError(
            f"records a different batch {', '.join(differ)} from the one this "
            "command resolves to. Pass the request file the jobs were submitted "
            "with, or restore its KLT_BATCH_* settings",
        )


def verify_legacy_bucket(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
) -> None:
    """A map without a bucket digest cannot be matched by its header. Apply the
    check the recovery readers apply before they reuse such a map's jobs."""
    if "bucket_sha256" in document:
        return
    # check_destination has compared every field the map does record.
    resolved = sim_decks_shard_map.job_location(config)
    del resolved["bucket_sha256"]
    document = {**resolved, **document}
    try:
        if sim_decks_shard_map.SLICES_KEY in document:
            reason = sim_decks_shard_map.location_mismatch(document, config, request)
        else:
            reason = sim_batch_submit_plan.location_mismatch(request, document, config)
    except sim_batch.BatchError as exc:
        raise SimError(
            f"--cancel: cannot verify jobs in {path}: {exc}. Nothing was cancelled",
            code=exc.code,
        ) from exc
    if reason is not None:
        raise refusal(path, f"cannot be matched to this destination: {reason}")
