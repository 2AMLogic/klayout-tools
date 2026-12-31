"""What ties a staged ``klt sim`` batch job to the request that staged it
(issue #11675; the submit token is #10745).

A client that is stopped or moved can no longer read its scratch directory,
so the shard map with the job ids is gone and the fleet is the only place
the campaign still exists. ``--list-jobs`` shows every tenant's jobs alike.
To let such a client tell its own, every ``klt sim`` job is staged with its
identity as object metadata on ``job.json``:

* ``request-sha256`` -- the digest of the request file as loaded
  (:func:`listing_sha256`). It is taken once, by ``run_sim``, before any
  command-line flag or preparation step rewrites the document, and
  ``--list-jobs`` takes it the same way, so the two cannot differ. It is not
  the digest a shard map or submit payload records, which hashes the request
  as dispatched;
* ``unit-count`` -- the units the job runs, so the live jobs can be counted
  against the whole request;
* ``shard-index`` and ``shard-count`` -- which part of the request it is;
* ``units-sha256`` -- the digest of the ids of those units, and
  ``input-sha256`` -- the content identity of the whole request, which does
  cover the netlist (:mod:`sim_batch_content_identity`, issue #12097).

A job with a content identity also carries its start in the job id
(:func:`identity_job_prefix`), so the jobs of an identity are found by one
listing of that prefix, however many jobs the store holds.

The metadata is written by the upload that stages the job, needs no S3
permission beyond that upload's, and leaves the ``job.json`` body, which is
2am's contract, as it is. A job staged before this carries none of it: the
status surface lists it with every identity field null. ``request-sha256``
does not cover the netlist's contents, and the paths written in the request count, so
a request recomposed elsewhere hashes the same only when its document is the
same.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from . import sim_osdi_manifest
from ._jsonnum import is_int
from ._provenance import sha256_file
from .sim_batch_contract import BatchClientInterrupted, BatchError
from .sim_batch_request_identity import corner_request_sha256

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig

_T = TypeVar("_T")

#: S3 stores metadata keys in lower case.
REQUEST_KEY = "request-sha256"
UNIT_KEY = "unit-count"
INDEX_KEY = "shard-index"
COUNT_KEY = "shard-count"
SUBMIT_TOKEN_KEY = "submit-token"
UNITS_KEY = "units-sha256"
INPUT_KEY = "input-sha256"

#: The identity fields of a job, in the order the status surfaces report them.
IDENTITY_FIELDS = ("request_sha256", "unit_count", "shard_index", "shard_count")
_KEYS = dict(
    zip(IDENTITY_FIELDS, (REQUEST_KEY, UNIT_KEY, INDEX_KEY, COUNT_KEY), strict=True)
)

#: ``--list-jobs`` reads one ``job.json`` per live job, this many at a time.
_READ_WIDTH = 8


#: The digest of the request the current run is submitting.
_SUBMITTING: ContextVar[str | None] = ContextVar("klt_sim_submitting", default=None)


class InputIdentity(NamedTuple):
    """A request's content identity, and what it read of the staged models."""

    sha256: str
    #: ``(staged name, digest)`` of each model file the identity hashed.
    staged: tuple[tuple[str, str], ...] = ()


#: That of the run's request, once a batch dispatch computes it.
_INPUT: ContextVar[InputIdentity | None] = ContextVar(
    "klt_sim_input_identity", default=None
)


def listing_sha256(request: dict[str, Any]) -> str:
    """The identity of a request file: ``request`` exactly as loaded."""
    return corner_request_sha256(request)


@contextlib.contextmanager
def submission_scope() -> Iterator[None]:
    """Bound :func:`submitting` to one run; a nested run restores its parent's."""
    token = _SUBMITTING.set(None)
    content = _INPUT.set(None)
    try:
        with sim_osdi_manifest.reading_from({}):
            yield
    finally:
        _INPUT.reset(content)
        _SUBMITTING.reset(token)


def submitting(request: dict[str, Any]) -> dict[str, Any]:
    """Note the freshly loaded ``request`` as what this run submits."""
    _SUBMITTING.set(listing_sha256(request))
    return request


def submitting_sha256() -> str | None:
    """The run's digest; ``BatchConfig`` carries it to the upload, which may
    run on a shard thread that does not see this context."""
    return _SUBMITTING.get()


def note_input_identity(
    identity: str | None, staged: Mapping[str, str] | None = None
) -> None:
    """Note the content identity of what this run is about to dispatch, and the
    digests of the staged model files it was computed from."""
    pinned = tuple((staged or {}).items())
    _INPUT.set(None if identity is None else InputIdentity(identity, pinned))


def input_identity() -> InputIdentity | None:
    """The run's content identity, carried by ``BatchConfig`` like the digest."""
    return _INPUT.get()


def identity_job_prefix(identity: str) -> str:
    """The start of the id of every job staged for ``identity`` (#12097). No
    separator follows, so an id keeps the ``klt-sim-<hex>`` shape that callers
    match on."""
    return f"klt-sim-{identity[:16]}"


def identified_job_id(fresh: str) -> str:
    """The new job id ``fresh``, with the run's content identity in it when the
    run has one."""
    identity = _INPUT.get()
    if identity is None or not fresh.startswith("klt-sim-"):
        return fresh
    return identity_job_prefix(identity.sha256) + fresh.removeprefix("klt-sim-")


@dataclass(frozen=True)
class JobIdentityFields:
    """What :class:`sim_batch.BatchConfig` carries of the run that built it,
    for the upload of each of its jobs, which may run on a shard thread."""

    #: The run's request digest, for each job's ``job.json`` metadata (#11675).
    request_listing_sha256: str | None = field(
        default_factory=submitting_sha256, compare=False, kw_only=True
    )
    #: The run's content identity, for the same upload (#12097).
    run_input_identity: InputIdentity | None = field(
        default_factory=input_identity, compare=False, kw_only=True
    )
    #: The build manifests the run has read (#12279), so each job's upload
    #: stages what the identity hashed.
    run_manifests: sim_osdi_manifest.Snapshot | None = field(
        default_factory=sim_osdi_manifest.current_snapshot,
        compare=False,
        kw_only=True,
        repr=False,
    )

    def reading_run_manifests(self, build: Callable[..., _T]) -> Callable[..., _T]:
        """``build``, seeing the run's manifests on whichever thread calls it."""

        def call(*args: Any, **kwargs: Any) -> _T:
            with sim_osdi_manifest.reading_from(self.run_manifests):
                return build(*args, **kwargs)

        return call

    def identity_of_upload(self, inputs_root: str) -> str | None:
        """The run's content identity, if the files about to be uploaded from
        ``inputs_root`` are the ones it hashed, else ``None``. Model files are
        read again to stage a job, and may have been edited in between."""
        identity = self.run_input_identity
        if identity is None:
            return None
        for name, digest in identity.staged:
            if sha256_file(os.path.join(inputs_root, name)) != digest:
                return None
        return identity.sha256

    @contextlib.contextmanager
    def noting_identity(self) -> Iterator[None]:
        """See the run's content identity again, on a shard thread that names
        a job."""
        token = _INPUT.set(self.run_input_identity)
        try:
            yield
        finally:
            _INPUT.reset(token)


def metadata_args(metadata: Mapping[str, str]) -> tuple[str, ...]:
    """``aws s3 cp`` arguments that store ``metadata`` with ``job.json``.

    One ``--metadata`` with comma-separated pairs: a repeated map option is
    not merged by the CLI. No value may hold a comma; the token's alphabet
    excludes it, and the rest are hex and integers."""
    if not metadata:
        return ()
    return ("--metadata", ",".join(f"{key}={value}" for key, value in metadata.items()))


def job_metadata(
    request_sha256: str | None,
    unit_count: int | None,
    shard: tuple[int, int],
    token: str | None,
    units_sha256: str | None = None,
    input_sha256: str | None = None,
) -> dict[str, str]:
    """The object metadata a staged ``job.json`` carries: the identity, when
    the job is a ``klt sim`` request's, then the submit token (#10745) when
    the caller named one. ``shard`` is ``(index, count)``."""
    metadata: dict[str, str] = {}
    if request_sha256 is not None and unit_count is not None:
        metadata.update(
            {
                REQUEST_KEY: request_sha256,
                UNIT_KEY: str(unit_count),
                INDEX_KEY: str(shard[0]),
                COUNT_KEY: str(shard[1]),
            }
        )
        if units_sha256 is not None:
            metadata[UNITS_KEY] = units_sha256
            if input_sha256 is not None:
                metadata[INPUT_KEY] = input_sha256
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


def content_fields(metadata: Any) -> dict[str, Any]:
    """:func:`fields_from_metadata` plus ``units_sha256`` and ``input_sha256``,
    which only the content lookup and ``--attach`` read."""
    fields = fields_from_metadata(metadata)
    if isinstance(metadata, dict):
        for name, key in (("units_sha256", UNITS_KEY), ("input_sha256", INPUT_KEY)):
            if isinstance(value := metadata.get(key), str) and value:
                fields[name] = value
    return fields


def _metadata_of(head: dict[str, Any] | None) -> dict[str, Any]:
    """``job.json``'s ``Metadata`` as a dict; ``{}`` when the object is gone.

    ``_job_head`` gives ``{}`` for output it cannot parse, and a real head is
    never empty, so that is a failed read and not a job without identity."""
    if head is None:
        return {}
    if not head:
        raise BatchError("aws s3api head-object (job.json) gave unreadable output")
    metadata = head.get("Metadata")
    return metadata if isinstance(metadata, dict) else {}


def _read_head(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> dict[str, Any]:
    from .sim_batch_async import _job_head  # imports sim_batch at load time

    return _metadata_of(_job_head(config, job_id, run))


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
            _read_head(config, job_id, run) if head is None else _metadata_of(head)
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
    untagged group has nothing to read and gets null fields. A job whose read
    fails keeps its place with null fields and an ``identity_error``; only an
    interrupt ends the listing. Nothing is uploaded or launched."""
    keyed = []
    for job in jobs:
        if job["job_id"] is None:
            job.update(listed_identity({}))
        else:
            keyed.append(job)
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
