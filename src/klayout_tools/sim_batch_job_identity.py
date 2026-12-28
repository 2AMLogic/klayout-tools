"""What ties a staged ``klt sim`` batch job to the request that staged it
(issue #11675; the submit token is #10745).

A client that is stopped or moved can no longer read its scratch directory,
so the shard map with the job ids is gone and the fleet is the only place
the campaign still exists. ``--list-jobs`` shows every tenant's jobs alike.
To let such a client tell its own, every ``klt sim`` job is staged with its
identity as object metadata on ``job.json``:

* ``request-sha256`` -- the digest of the request the job was staged from,
  the one the submit's own record names ``request_sha256`` (a shard map or
  a ``--submit-only`` payload);
* ``unit-count`` -- the units the job runs, so the live jobs can be counted
  against the whole request;
* ``shard-index`` and ``shard-count`` -- which part of the request it is.

The metadata is written by the upload that stages the job, needs no S3
permission beyond that upload's, and leaves the ``job.json`` body, which is
2am's contract, as it is. A job staged before this carries none of it: the
status surface lists it with every identity field null. The metadata does
not cover the netlist's contents, and the paths written in the request
count, so a request recomposed elsewhere hashes the same only when its
document is the same.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_int
from .sim_batch_contract import BatchClientInterrupted, BatchError
from .sim_batch_request_identity import corner_request_sha256, request_sha256

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig, _ShardManifest

#: S3 stores metadata keys in lower case.
REQUEST_KEY = "request-sha256"
UNIT_KEY = "unit-count"
INDEX_KEY = "shard-index"
COUNT_KEY = "shard-count"
SUBMIT_TOKEN_KEY = "submit-token"

#: The identity fields of a job, in the order the status surfaces report them.
IDENTITY_FIELDS = ("request_sha256", "unit_count", "shard_index", "shard_count")
_KEYS = dict(
    zip(IDENTITY_FIELDS, (REQUEST_KEY, UNIT_KEY, INDEX_KEY, COUNT_KEY), strict=True)
)

#: ``--list-jobs`` reads one ``job.json`` per live job, this many at a time.
_READ_WIDTH = 8


@dataclass(frozen=True)
class JobIdentity:
    """What a staged job is: the request digest it shares with every other
    job of the same submission, and its own slice of the request."""

    request_sha256: str
    unit_count: int
    shard_index: int
    shard_count: int


def single_job(request_sha256: str, unit_count: int) -> JobIdentity:
    """The identity of a submission's one job."""
    return JobIdentity(request_sha256, unit_count, 0, 1)


def request_digest(request: dict[str, Any]) -> str:
    """Use the digest recorded by the submit receipt for this request form."""
    return (
        request_sha256(request)
        if "decks" in request
        else corner_request_sha256(request)
    )


def manifest_shard(
    manifest: _ShardManifest, index: int, unit_count: int
) -> JobIdentity:
    """A shard's identity under the shard map a deck submit wrote, whose
    fingerprint is the request digest and whose ``hosts`` its shard count."""
    return JobIdentity(manifest.fingerprint, unit_count, index, manifest.hosts)


def metadata_args(metadata: Mapping[str, str]) -> tuple[str, ...]:
    """``aws s3 cp`` arguments that store ``metadata`` with ``job.json``.

    One ``--metadata`` with comma-separated pairs: a repeated map option is
    not merged by the CLI. No value may hold a comma; the token's alphabet
    excludes it, and the rest are hex and integers."""
    if not metadata:
        return ()
    return ("--metadata", ",".join(f"{key}={value}" for key, value in metadata.items()))


def job_metadata(identity: JobIdentity | None, token: str | None) -> dict[str, str]:
    """The object metadata a staged ``job.json`` carries: the identity, then
    the submit token (#10745) when the caller named one."""
    metadata: dict[str, str] = {}
    if identity is not None:
        metadata.update(
            {
                REQUEST_KEY: identity.request_sha256,
                UNIT_KEY: str(identity.unit_count),
                INDEX_KEY: str(identity.shard_index),
                COUNT_KEY: str(identity.shard_count),
            }
        )
    if token is not None:
        metadata[SUBMIT_TOKEN_KEY] = token
    return metadata


def _count(value: Any) -> int | None:
    """A nonnegative integer as S3 returns it (text) or as written."""
    if is_int(value):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


def fields_from_metadata(metadata: Any) -> dict[str, Any]:
    """The identity fields and ``submit_token`` an object's ``Metadata``
    holds, each only when it is well formed. Anything else (no metadata, a
    job staged before this, a malformed value) gives what it can."""
    if not isinstance(metadata, dict):
        return {}
    fields: dict[str, Any] = {}
    digest = metadata.get(REQUEST_KEY)
    if isinstance(digest, str) and digest:
        fields["request_sha256"] = digest
    for name in ("unit_count", "shard_index", "shard_count"):
        count = _count(metadata.get(_KEYS[name]))
        if count is not None:
            fields[name] = count
    token = metadata.get(SUBMIT_TOKEN_KEY)
    if isinstance(token, str) and token:
        fields["submit_token"] = token
    return fields


def _read_head(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> dict[str, Any]:
    """``job.json``'s ``Metadata`` as a dict; ``{}`` when the object is gone."""
    from .sim_batch_async import _job_head  # imports sim_batch at load time

    head = _job_head(config, job_id, run)
    metadata = (head or {}).get("Metadata")
    return metadata if isinstance(metadata, dict) else {}


def status_fields(
    config: BatchConfig,
    job_id: str,
    head: dict[str, Any] | None,
    run: remote_transport.CommandRunner,
) -> dict[str, Any]:
    """The identity and token fields of a ``--job-status`` payload.

    ``head`` is the ``job.json`` head when the status read already made it.
    Absent for a job staged without them. A read that fails is a warning:
    the status stands."""
    from . import _warn

    try:
        metadata = (
            _read_head(config, job_id, run)
            if head is None
            else ((head or {}).get("Metadata") or {})
        )
    except BatchError as exc:
        detail = str(exc).replace(config.bucket, "<bucket>")
        _warn.warn(
            f"klt sim: warning: could not read metadata for batch job {job_id}: "
            f"{detail}"
        )
        return {}
    return fields_from_metadata(metadata)


def read_identity(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> dict[str, Any]:
    """The identity fields and ``submit_token`` of one staged job.

    A failed read raises :class:`BatchError`; the caller decides what a job
    whose identity cannot be read means for its listing."""
    return fields_from_metadata(_read_head(config, job_id, run))


def listed_identity(fields: dict[str, Any], error: str | None = None) -> dict[str, Any]:
    """The identity block of one ``--list-jobs`` job group: every field
    present, null for one the job does not carry, and ``identity_error`` when
    the read failed -- so a job whose identity could not be read is told apart
    from one that has none."""
    block: dict[str, Any] = {name: fields.get(name) for name in IDENTITY_FIELDS}
    if "submit_token" in fields:
        block["submit_token"] = fields["submit_token"]
    if error is not None:
        block["identity_error"] = error
    return block


def _read_listed(
    config: BatchConfig, job_id: str, run: Callable[..., Any]
) -> tuple[str, dict, str | None]:
    try:
        return job_id, read_identity(config, job_id, run), None
    except BatchClientInterrupted:
        raise  # a signal, not an unreadable identity (issue #11158)
    except BatchError as exc:
        detail = str(exc).replace(config.bucket, "<bucket>")
        return job_id, {}, detail


def annotate_jobs(
    config: BatchConfig, jobs: list[dict], run: Callable[..., Any]
) -> None:
    """Add each listed job's identity in place (issue #11675).

    One ``job.json`` head per job that has an id, read concurrently; the
    untagged group has nothing to read. A job whose read fails keeps its
    place with null fields and an ``identity_error``; only an interrupt ends
    the listing. Nothing is uploaded or launched."""
    keyed = [job for job in jobs if job["job_id"] is not None]
    if not keyed:
        return
    width = min(_READ_WIDTH, len(keyed))
    with ThreadPoolExecutor(max_workers=width) as pool:
        reads = pool.map(lambda job: _read_listed(config, job["job_id"], run), keyed)
        for job, (_, fields, error) in zip(keyed, reads, strict=True):
            job.update(listed_identity(fields, error))


def mark_own_jobs(jobs: list[dict], request_sha256: str) -> None:
    """Add ``own_request`` to every listed job: whether its staged request is
    the one the caller gave ``--list-jobs``, null when the job's identity is
    unknown or could not be read."""
    for job in jobs:
        digest = job.get("request_sha256")
        job["own_request"] = None if digest is None else digest == request_sha256
