"""``klt sim --cancel <dir>/set-manifest.json``: cancel every job a stopped
``--batch-set`` recorded (issue #12616).

A member's ``batch-receipt.json`` names one job, so a member that was retried
or sharded left jobs no receipt names. ``requests[].job_ids`` in the set
manifest lists them all, and every distinct ID there is cancelled once, one at
a time, through the single-job path
(:func:`~klayout_tools.sim_batch_cancel.cancel_job_with_config`). A finished
job comes back ``finished``; nothing is submitted or launched.

The whole manifest and the fleet of every member are checked before the first
cancel. A version 1 manifest records no destination, so the fleet is the one
this command resolves, as for one job ID, and each member that lists a job has
to be on it (:func:`_check_fleet`): the ``batch-receipt.json`` or
``batch-shards.json`` in its directory and its request file are both compared
with it, and the request alone places a member whose launch was refused for
capacity, which leaves no record. The provisioner marks a job
``cancelled`` when it sees no instance of it in the region it is given, so a
member whose region is not established is refused, not assumed.

Each outcome is written to its member as an entry of ``cancel``, the record a
shard map row keeps (:mod:`klayout_tools.sim_batch_cancel_map`): ``unknown``
before the command is sent, then the result, so an interrupted run leaves a
true record and a repeat sends only what is not settled. No other field of
the manifest changes.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
from datetime import UTC, datetime
from typing import Any

from . import sim_batch, sim_batch_cancel_map
from ._batch_common import is_job_id
from ._broken_pipe import print_diagnostic
from ._json_file import load_request_json
from .output_lock import hold_output_dir
from .sim_batch_cancel import resolve_cancel_config
from .sim_batch_cancel_checks import CANCEL_FIELD, RECORD_KEYS, _valid_record, settled
from .sim_batch_shards import _canonical_sha256
from .sim_decks_shard_map import job_location
from .sim_errors import SimError
from .sim_set_runtime import MANIFEST_SCHEMA_VERSION

#: Schema version of the set-cancel envelope (a new document, so it starts at 1).
CANCEL_SET_SCHEMA_VERSION = 1

#: The manifest is missing, unreadable, unsupported or inconsistent.
SET_MANIFEST_CODE = "batch_set_manifest_invalid"

#: The fleet the set's jobs were sent to is not established.
SET_DESTINATION_CODE = "batch_set_destination_unverified"

#: The files of a member directory that record where its jobs were sent.
_DESTINATION_RECORDS = (
    sim_batch.BATCH_RECEIPT_FILENAME,
    sim_batch.BATCH_SHARDS_FILENAME,
)

#: The ``batch`` fields of a request that choose where its jobs are sent.
_DECLARED_FIELDS = (
    "jobs_prefix",
    "region",
    "profile",
    "bucket",
    "provision_script_path",
)

#: The job store, as a request and as ``batch-fleet.env`` name it.
_STORE_SETTINGS = (
    ("bucket", "BATCH_JOB_BUCKET"),
    ("jobs_prefix", "BATCH_JOBS_PREFIX"),
)


def cancel_set_manifest(
    request: dict[str, Any] | None, path: str
) -> tuple[dict[str, Any], str]:
    """Cancel the jobs the set manifest at ``path`` lists and return
    (envelope, provisioner profile).

    ``request`` is the loaded positional request, or ``None``. It only resolves
    the destination, as for a single-job cancel.

    Raises :class:`SimError` before any fleet mutation or manifest write for a
    manifest that is missing, malformed, unsupported or inconsistent, or when
    the fleet is not established: no region, a member record or request naming
    another destination or unreadable, or a member whose region nothing shows.
    Raises
    :class:`~klayout_tools.output_lock.OutputLockError` while a run on this
    host owns the manifest's directory or one below it, or the set itself still
    runs: it owns the manifest path, wherever its members' directories are.
    """
    target = os.path.realpath(path)
    with hold_output_dir(os.path.dirname(target)):
        try:
            document = _read(target)
        except ValueError as exc:
            raise _refusal(path, str(exc), SET_MANIFEST_CODE) from exc
        config = resolve_cancel_config(request or {})
        try:
            _check_fleet(document, config)
        except ValueError as exc:
            raise _refusal(path, str(exc), SET_DESTINATION_CODE) from exc
        plan, skipped = _plan(document)
        jobs = [
            _cancel_job(config, target, item, f"{number}/{len(plan)}")
            for number, item in enumerate(plan, start=1)
        ]
    unresolved = [job["job_id"] for job in jobs if not job["resolved"]]
    unrecorded = [job["job_id"] for job in jobs if not job["recorded"]]
    envelope = {
        "schema_version": CANCEL_SET_SCHEMA_VERSION,
        "manifest_path": path,
        "status": "incomplete" if unresolved or unrecorded else "complete",
        "bucket": config.bucket,
        "region": config.region,
        "attempted": sum(job["attempted"] for job in jobs),
        "unresolved": len(unresolved),
        "unresolved_job_ids": unresolved,
        "unrecorded_job_ids": unrecorded,
        "jobs": jobs,
        "skipped": skipped,
    }
    return envelope, config.profile


def _refusal(path: str, reason: str, code: str) -> SimError:
    return SimError(
        f"--cancel: set manifest {path} {reason}. Nothing was cancelled", code=code
    )


def _read(path: str) -> dict[str, Any]:
    """The manifest at ``path``, or :class:`ValueError` if it cannot be acted on."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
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
    if type(version) is not int or version != MANIFEST_SCHEMA_VERSION:
        raise ValueError("unsupported schema_version")
    members = document["requests"]
    if not isinstance(members, list) or not all(isinstance(m, dict) for m in members):
        raise ValueError("requests must be a list of objects")
    for position, member in enumerate(members):
        _check_member(position, member)


def _check_member(position: int, member: dict[str, Any]) -> None:
    index = member["index"]
    if type(index) is not int or index != position:
        raise ValueError(f"invalid member index {index!r} at position {position}")
    if not (isinstance(member["request"], str) and member["request"]):
        raise ValueError(f"member {index} names no request")
    if not isinstance(member.get("dir", ""), str):
        raise ValueError(f"member {index} has an invalid dir")
    _check_ids(index, member)
    records = member.get(CANCEL_FIELD, [])
    if not isinstance(records, list) or not all(
        # A record is checked as its own job's, so none is passed over as foreign.
        isinstance(record, dict) and _valid_record(record, str(record.get("job_id")))
        for record in records
    ):
        raise ValueError(f"member {index} has an invalid cancel record")
    if len({record["job_id"] for record in records}) != len(records):
        raise ValueError(f"member {index} has two cancel records for one job")


def _check_ids(index: int, member: dict[str, Any]) -> None:
    ids = member["job_ids"]
    if not isinstance(ids, list):
        raise ValueError(f"member {index} job_ids must be a list")
    for job_id in ids:
        if not is_job_id(job_id):
            raise ValueError(f"member {index} records invalid job ID {job_id!r}")
    if len(set(ids)) != len(ids):
        raise ValueError(f"member {index} lists a job ID twice")
    # The set writes job_ids first, so job_id can lag the list, never lead it.
    single = member.get("job_id")
    if single is not None and single not in ids:
        raise ValueError(f"member {index} job_id {single!r} is not in its job_ids")


def _check_fleet(document: dict[str, Any], config: sim_batch.BatchConfig) -> None:
    """Refuse unless every member that lists a job was sent to ``config``.

    Each member resolved its own destination, so one member's record does not
    speak for another. Neither its record nor its request file may contradict
    ``config``: a corner receipt omits the bucket, which only the request then
    shows. One of the two has to establish the region. A region the request
    leaves to the environment is the resolved one only if a member whose
    request leaves it there too recorded it.

    The other fields need not be established. A job sent to another store has
    no spec in this one, which the provisioner refuses, and the profile only
    selects credentials.
    """
    if config.region is None:
        # Each send would let the provisioner pick its region again.
        raise ValueError(
            "needs one region for all its cancels. Set request.batch.region, "
            "KLT_BATCH_REGION or a literal BATCH_REGION in batch-fleet.env to "
            "the region the set was launched in"
        )
    resolved = job_location(config)
    unplaced = []
    # The provision scripts (None: the environment's) whose default region a
    # member's record shows to be the resolved one.
    default_region_of = set()
    for member in document["requests"]:
        if not member["job_ids"]:
            continue
        recorded = "region" in _check_records(member, resolved)
        try:
            declared = _declared(member)
        except ValueError:
            if not recorded:
                raise
            continue  # placed by its record alone
        script = declared.pop("provision_script_path", None)
        _refuse_difference(
            member,
            f"its request {member['request']} selects",
            [key for key in declared if declared[key] != resolved[key]],
        )
        if "region" in declared:
            continue
        if recorded:
            default_region_of.add(script)
        else:
            unplaced.append((member, script))
    for member, script in unplaced:
        if script not in default_region_of:
            raise ValueError(
                "does not establish which fleet its jobs were sent to: member "
                f"{member['index']} has no {' or '.join(_DESTINATION_RECORDS)} "
                "that records the region of its jobs (a launch refused for "
                "capacity leaves none), its request declares no batch.region, "
                "and no other member recorded the region such a request was "
                "sent to. Cancel each job with --cancel JOB_ID and the region "
                "the set was launched in"
            )


def _refuse_difference(member: dict[str, Any], source: str, differ: list[str]) -> None:
    if differ:
        raise ValueError(
            f"is for another fleet: for member {member['index']}, {source} a "
            f"different batch {', '.join(sorted(differ))} from the one this "
            "command resolves to. Pass a request file the set was submitted "
            "with, or restore its KLT_BATCH_* settings. Members sent to "
            "different fleets need --cancel JOB_ID for each job"
        )


def _check_records(member: dict[str, Any], resolved: dict[str, Any]) -> set[str]:
    """The destination fields the member's receipt and shard map record, all
    equal to ``resolved``. A file that names none of the member's jobs is an
    earlier run's, put back when a launch was refused, and places no job here."""
    recorded: set[str] = set()
    # A manifest written before klt 0.8.0 records no member directory.
    directory = member.get("dir")
    for name in _DESTINATION_RECORDS if directory else ():
        record = os.path.join(str(directory), name)
        if not os.path.lexists(record):
            continue
        parts, jobs = _parts(record)
        if not jobs.intersection(member["job_ids"]):
            continue
        found = {key for part in parts for key in resolved if key in part}
        _refuse_difference(
            member,
            f"{record} records",
            [
                key
                for key in found
                if any(key in part and part[key] != resolved[key] for part in parts)
            ],
        )
        recorded |= found
    return recorded


def _declared(member: dict[str, Any]) -> dict[str, str]:
    """The destination fields the member's request file selects in ``batch``,
    named as :func:`job_location` names them, and its provision script. A
    script it names selects the job store in the ``batch-fleet.env`` beside it,
    the only store that script launches from."""
    path = member["request"]
    try:
        request = load_request_json(path, SimError)
        batch = request.get("batch") or {} if isinstance(request, dict) else None
        if not isinstance(batch, dict):
            raise ValueError("not a request with a batch object")
        # An empty value is left to the environment, as at submission.
        declared = {key: batch[key] for key in _DECLARED_FIELDS if batch.get(key)}
        if not all(isinstance(value, str) for value in declared.values()):
            raise ValueError("a batch destination field is not a string")
    except (SimError, ValueError) as exc:
        raise ValueError(
            f"does not establish which fleet its jobs were sent to: member "
            f"{member['index']} has no record of it, and its request {path} "
            f"cannot be read ({exc}). Run this command from the directory the "
            "set was run from, or cancel each job with --cancel JOB_ID"
        ) from exc
    if script := declared.get("provision_script_path"):
        script = os.path.abspath(os.path.expanduser(script))
        fleet = sim_batch._read_fleet_config(script)
        for key, name in _STORE_SETTINGS:
            if fleet.get(name):
                declared.setdefault(key, fleet[name])
    if "bucket" in declared:
        declared["bucket_sha256"] = _canonical_sha256(declared.pop("bucket"))
    return declared


def _parts(record: str) -> tuple[list[dict[str, Any]], set[str]]:
    """The objects of a receipt or shard map that can record a destination (the
    document, its own ``location`` as a deck receipt has it, and each shard
    row's), and the jobs it names."""
    try:
        with open(record, encoding="utf-8") as handle:
            document = json.load(handle)
        if not isinstance(document, dict):
            raise ValueError("not a JSON object")
        rows = document.get("shards", [])
        if not isinstance(rows, list):
            raise ValueError("shards is not a list")
        jobs = [document, *(row for row in rows if isinstance(row, dict))]
        locations = [job["location"] for job in jobs if "location" in job]
        if not all(isinstance(item, dict) for item in locations):
            raise ValueError("a job location is not an object")
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"cannot be checked against {record}, which is unreadable ({exc})"
        ) from exc
    return [document, *locations], {str(job.get("job_id")) for job in jobs}


def _plan(
    document: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Each distinct job under the first member listing it, in manifest order,
    and the later listings of a job, which are not sent again."""
    plan: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    for member in document["requests"]:
        for job_id in member["job_ids"]:
            item = {
                "index": member["index"],
                "request": member["request"],
                "job_id": job_id,
                "member_status": member.get("status"),
            }
            first = plan.setdefault(job_id, item)
            if first is not item:
                reason = f"listed by member {first['index']}"
                skipped.append({**item, "reason": reason})
    return list(plan.values()), skipped


def _member(document: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """Only the member that listed the job can receive its cancel record."""
    members = document["requests"]
    member = members[item["index"]] if item["index"] < len(members) else None
    if (
        member is None
        or member["request"] != item["request"]
        or item["job_id"] not in member["job_ids"]
    ):
        raise ValueError("the set manifest no longer lists this job under its member")
    return member


def _cancel_job(
    config: sim_batch.BatchConfig, path: str, item: dict[str, Any], progress: str
) -> dict[str, Any]:
    """Cancel one job unless an earlier run settled it, and record it."""
    job_id = item["job_id"]
    report: dict[str, Any] = {**item, "job_uri": sim_batch.job_uri(config, job_id)}
    try:
        document = _read(path)
        member = _member(document, item)
    except ValueError as exc:
        return {
            **report,
            "outcome": "failed",
            "attempted": False,
            "resolved": False,
            "recorded": False,
            "record_error": str(exc),
        }
    records = member.get(CANCEL_FIELD, [])
    previous = next((r for r in records if r["job_id"] == job_id), None)
    if previous is not None:
        if settled(previous):
            kept = {key: previous[key] for key in RECORD_KEYS if key in previous}
            return {
                **report,
                **kept,
                "attempted": False,
                "resolved": True,
                "recorded": True,
            }
        report["previous_outcome"] = previous["outcome"]
    # One cancel can take minutes (the provisioner waits out an in-flight launch).
    print_diagnostic(
        f"klt sim: --cancel: member {item['index']} job {job_id} ({progress})"
    )
    record: dict[str, Any] = {
        "job_id": job_id,
        "attempted_at": datetime.now(UTC).isoformat(),
    }
    # Written first: a client stopped mid-command leaves the outcome unknown.
    # A failure here is reported by the write of the result below.
    sent = {**record, "outcome": "unknown", "detail": "sent; no result was recorded"}
    try:
        _publish(path, _with_record(document, item, sent))
    except OSError:
        # The member was verified. Still try the cancel and the final write.
        pass
    result = sim_batch_cancel_map._attempt(config, job_id)
    attempted = result.pop("attempted", True)
    error = _persist(path, item, {**record, **result})
    report.update(
        result,
        attempted_at=record["attempted_at"],
        attempted=attempted,
        resolved=settled(result),
        recorded=error is None,
    )
    if error is not None:
        report["record_error"] = error
    return report


def _with_record(
    document: dict[str, Any], item: dict[str, Any], record: dict[str, Any]
) -> dict[str, Any]:
    """``document`` with ``record`` as its job's one entry of the member's
    ``cancel``."""
    member = _member(document, item)
    others = [
        kept
        for kept in member.get(CANCEL_FIELD, [])
        if kept["job_id"] != item["job_id"]
    ]
    member[CANCEL_FIELD] = [*others, record]
    return document


def _persist(path: str, item: dict[str, Any], record: dict[str, Any]) -> str | None:
    """Merge the result into the latest manifest. One that no longer lists the
    job under its member is left as it is."""
    try:
        _publish(path, _with_record(_read(path), item, record))
    except (OSError, ValueError) as exc:
        return f"could not write the set manifest: {exc}"
    return None


def _publish(path: str, document: dict[str, Any]) -> None:
    """Replace the manifest through a new temp file and a rename, in the layout
    the set writes and with the permissions it has, so a reader sees no
    half-written file. An error propagates after cleanup."""
    mode = stat.S_IMODE(os.stat(path).st_mode)
    directory, name = os.path.split(path)
    fd, tmp_path = tempfile.mkstemp(prefix=f"{name}.tmp.", dir=directory)
    try:
        with open(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), mode)
            json.dump(document, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise
