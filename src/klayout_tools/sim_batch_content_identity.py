"""The content identity of a ``klt sim`` batch request (issue #12097): what a
client that lost its job ids can compute again to find the jobs that already
ran it.

``request-sha256`` (:mod:`sim_batch_job_identity`) does not cover the
netlist's contents, so two runs of one request file over an edited netlist
share it. The identity here does: it hashes the run's resume fingerprint
(netlist, include closure, data files, model libraries, expanded units), the
request fields that change a result or what a job returns, and the staged
model files. Submission settings are left out.

A request whose include closure holds a file only the worker reads has no
identity: this host cannot say whether that file changed. What no identity
establishes is in :data:`NOT_ESTABLISHED`.

A submit stores the identity twice, with no extra request:

* ``input-sha256`` in the metadata of ``job.json``, beside ``units-sha256``,
  the digest of the unit ids the job runs;
* an empty ``inputs/klt-input-identity-v1-<sha256>`` object, sent by the same
  copy that sends the inputs, so one listing of the jobs prefix finds the
  jobs without reading any of them.

``units-sha256`` also lets ``--attach <job id>`` hold one shard of a split
request to its own units when no shard map or receipt is at hand
(:func:`narrow_to_job_units`).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import sim_batch_job_identity, sim_staging
from ._provenance import sha256_file
from .sim_batch_contract import (
    BATCH_NETLIST_FILENAME,
    BATCH_REQUEST_FILENAME,
    BatchError,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim import _ResolvedSimRequest
    from .sim_batch_corner_jobs import AttachEvidence
    from .sim_batch_netlist import BatchNetlist
    from .sim_corner_point import CornerPoint

#: Raise when the hashed document changes meaning, so old jobs stop matching.
SCHEME = 1
MARKER_PREFIX = f"klt-input-identity-v{SCHEME}-"

#: Said with every lookup: what a match does not show.
NOT_ESTABLISHED = (
    "the worker's PDK revision and model files that are not staged with the job",
    "the worker's simulator build and runner klt release",
)

#: Request keys and ``options`` left out: the blocks and options that say where
#: and how a job is dispatched, and ``netlist``, a path that differs per
#: checkout and whose contents the fingerprint hashes. Everything else is
#: identity, ``timeout_s``, ``wall_clock_budget_s`` and ``keep_artifacts``
#: included: they change which units finish and what is kept.
_UNHASHED_KEYS = ("backend", "batch", "netlist", "remote")
_DISPATCH_OPTIONS = (
    "fail_fast_probe",
    "max_workers",
    "mem_per_worker_mb",
    "progress_interval_s",
    "resume",
)


def _identity_request(request: dict[str, Any]) -> dict[str, Any]:
    kept = {k: v for k, v in request.items() if k not in _UNHASHED_KEYS}
    options = kept.pop("options", None)
    if isinstance(options, dict):
        options = {k: v for k, v in options.items() if k not in _DISPATCH_OPTIONS}
    if options:
        kept["options"] = options
    return kept


def unestablished_reason(netlist: BatchNetlist) -> str | None:
    """Why ``netlist``'s closure cannot be compared from this host, else
    ``None``."""
    staged = netlist.staged
    if staged is None:
        return (
            "the netlist include closure cannot be resolved on this host: "
            f"{netlist.closure['netlist_closure_error']}"
        )
    worker_only = [target for target, _ in staged.host_resolved_includes]
    worker_only += staged.worker_libraries
    if not worker_only:
        return None
    return (
        "the netlist include closure holds files only the worker reads, so their "
        f"contents cannot be compared: {', '.join(dict.fromkeys(worker_only))}"
    )


def _staged_model_digests(resolved: _ResolvedSimRequest) -> list[list[str]]:
    """The model files ``options.stage_model_inputs`` ships with the job."""
    if not sim_staging.stage_model_inputs_requested(resolved.request):
        return []
    staged = sim_staging.stage_sim_job(
        resolved.request,
        resolved.dispatch_netlist_path,
        request_dir=resolved.request_dir,
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        reserved_names=(BATCH_REQUEST_FILENAME,),
        backend="batch",
    )
    return sorted(
        [asset.field, asset.kind, asset.source_sha256 or asset.sha256]
        for asset in staged.model_assets
    )


def content_identity(
    resolved: _ResolvedSimRequest,
    fingerprint: Callable[[], str],
    netlist: BatchNetlist,
) -> tuple[str | None, str | None]:
    """``(identity, None)``, or ``(None, why it cannot be established)``.

    A submit and a lookup both come through here, from the same prepared
    request and the same fingerprint, so the two cannot disagree."""
    if (reason := unestablished_reason(netlist)) is not None:
        return None, reason
    param_file = resolved.param_file
    document = {
        "scheme": SCHEME,
        "fingerprint": fingerprint(),
        "request": _identity_request(resolved.request),
        "keep_artifacts": resolved.keep_artifacts,
        "waveforms": resolved.want_waveforms,
        "param_file_sha256": sha256_file(param_file) if param_file else None,
        "staged_model_inputs": _staged_model_digests(resolved),
    }
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest(), None


def note_submission(
    resolved: _ResolvedSimRequest,
    backend: str,
    submits_nothing: bool,
    fingerprint: Callable[[], str],
    netlist: Any,
) -> None:
    """Give the jobs this run is about to stage their content identity."""
    if backend != "batch" or submits_nothing:
        return
    identity, _ = content_identity(resolved, fingerprint, netlist)
    sim_batch_job_identity.note_input_identity(identity)


def write_marker(inputs_root: str, identity: str | None) -> None:
    """Add the identity's marker object to a job's staged inputs."""
    if identity is None:
        return
    path = os.path.join(inputs_root, MARKER_PREFIX + identity)
    try:
        with open(path, "w", encoding="utf-8"):
            pass
    except OSError as exc:
        raise BatchError(
            f"could not stage the content identity marker for upload: {exc}"
        ) from exc


def unit_slice(
    points: list[CornerPoint], count: int, digest: str
) -> tuple[int, list[CornerPoint]] | None:
    """``(start, units)`` of the run of ``count`` points whose ids hash to
    ``digest``; a job's units are one such run of its request's."""
    from .sim_batch import _units_digest

    for start in range(len(points) - count + 1):
        sent = points[start : start + count]
        if _units_digest(sent) == digest:
            return start, sent
    return None


def narrow_to_job_units(
    resolved: _ResolvedSimRequest,
    job_id: str | None,
    hosts: int,
    points: list[CornerPoint],
    evidence: AttachEvidence,
) -> tuple[list[CornerPoint], AttachEvidence, int]:
    """:func:`sim_batch_shards.shard_attach_scope`'s answer, narrowed to the
    job's own units when neither a shard map nor a receipt said which they are
    and the job's metadata shows it ran only some of them. Without this a
    single shard's report would read as the whole request's.

    The third item is ``hosts`` as ``--attach <job id>`` is gated on it: 1 once
    the metadata accounts for the job's units, so one shard of a request that
    asks for ``remote.hosts`` is collectable by its id.

    One ``job.json`` head read, none for a one-unit request: it has nothing to
    narrow, and its attach may yet be refused as ``local``. A job staged without
    ``units-sha256``, or one that is not there, leaves all three as they are."""
    from ._batch_common import is_job_id

    unchanged = points, evidence, hosts
    if evidence.units or job_id is None or not is_job_id(job_id) or len(points) < 2:
        return unchanged
    recorded = _recorded_units(resolved.request, job_id)
    if recorded is None or recorded[0] > len(points):
        return unchanged
    found = unit_slice(points, *recorded)
    if found is None:
        if recorded[0] == len(points):
            return unchanged
        from .sim_batch import BATCH_SHARD_MANIFEST_CODE

        raise SimError(
            f"--attach {job_id}: cannot recover the job's units: its metadata "
            "records units this request does not reproduce",
            code=BATCH_SHARD_MANIFEST_CODE,
        )
    start, sent = found
    if len(sent) == len(points):
        return points, evidence, 1
    message = (
        f"batch job {job_id} ran units {start} to {start + len(sent) - 1} of the "
        f"request's {len(points)}; this report covers only those"
    )
    resolved.report_warnings.append(
        {"severity": "warning", "code": "attach_partial_request", "message": message}
    )
    return sent, evidence._replace(units=True), 1


def _recorded_units(request: dict[str, Any], job_id: str) -> tuple[int, str] | None:
    """``(unit count, units digest)`` from ``job_id``'s metadata, if any."""
    from . import sim_batch
    from .sim_batch_async import _job_head  # imports sim_batch at load time

    config = sim_batch.resolve_batch_config(
        request,
        corner_count=0,
        timeout_s=0.0,
        check_runner=False,
        check_budget_ceiling=False,
    )
    try:
        head = _job_head(config, job_id, sim_batch._run_subprocess)
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    fields = sim_batch_job_identity.content_fields((head or {}).get("Metadata"))
    if "units_sha256" not in fields or "unit_count" not in fields:
        return None
    return fields["unit_count"], fields["units_sha256"]
