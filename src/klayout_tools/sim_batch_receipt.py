"""``--attach`` request verification against the local submit receipt
(issue #4971). Split out of ``sim_batch`` (a file-size-ratchet monolith)."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from . import sim_staging
from ._broken_pipe import print_diagnostic
from ._digest import normalize_sha256
from .sim_batch_contract import BATCH_NETLIST_FILENAME, BATCH_RECEIPT_FILENAME
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_errored_retry import SUPERSEDED_FIELD
from .sim_batch_netlist import check_recorded_closure, resume_blockers
from .sim_errors import SimError
from .sim_include_digest import lifted_target
from .sim_netlist_scope import CLOSURE_VERIFIED_BY, RUNNER_CLOSURE

if TYPE_CHECKING:
    from .sim_batch import BatchConfig, _ShardManifest
    from .sim_batch_netlist import BatchNetlist

COLLECTED_NETLIST_MISMATCH = "batch_netlist_digest_mismatch"

#: How a job spec labels its staged include inputs (:func:`sim_staging.
#: _stage_netlist_with`); the deck is ``"netlist"``, model files ``"model ..."``.
_INCLUDE_LABEL_PREFIX = "include "


def staged_include_sources(staged: sim_staging.StagedNetlist | None) -> dict[str, str]:
    """Map upload names to original files, including sources rewritten for upload."""
    if staged is None:
        # A legacy attach can collect artifacts without a local staging manifest.
        return {}
    return {
        item.staged_name: os.path.abspath(item.source_path)
        for item in staged.includes
        if item.source_path is not None
    }


def submitted_digests(spec: BatchJobSpec) -> tuple[str, list[str]]:
    """Staged deck and include digests in worker resolution order."""
    deck, *includes = [
        sim_staging.staged_input_sha256(item.content, item.local_path)
        for item in spec.inputs
        if item.name == BATCH_NETLIST_FILENAME
        or item.label.startswith(_INCLUDE_LABEL_PREFIX)
    ]
    return deck, includes


def runner_netlist_closure(
    report: dict[str, Any] | None,
) -> list[dict[str, Any]] | None:
    """The include closure the runner's own ``klt sim`` reported (issue
    #8400): the collected report's ``environment.netlist_closure``, bounded
    (the report is untrusted input) and with the worker's ``path``/``scope``
    dropped -- those name the *staged* files on the worker and carry no
    comparable identity; the digests do. A directive the runner resolved keeps
    ``sha256: None`` and carries the runner's own digest of that file as
    ``runner_sha256`` (issue #10544, :func:`sim_include_digest.lifted_target`).
    ``None`` when the runner reported
    none (a runner predating #2799, an error envelope, ``netlist_closure_error``,
    a malformed value), so "unreported" stays distinguishable from a value."""
    env = report.get("environment") if isinstance(report, dict) else None
    entries = env.get("netlist_closure") if isinstance(env, dict) else None
    if not isinstance(entries, list):
        return None
    lifted: list[dict[str, Any]] = []
    for entry in entries[: sim_staging.MAX_STAGED_INCLUDES + 1]:
        if not isinstance(entry, dict):
            continue
        if "target" in entry:
            lifted.append(lifted_target(entry))
        else:
            lifted.append({"sha256": normalize_sha256(entry.get("sha256"))})
    return lifted


def check_collected_netlist(
    job_id: str,
    report: dict[str, Any],
    expected_inputs: Callable[[], tuple[str, list[str]]],
) -> dict[str, Any]:
    """Refuse a collected report whose runner-hashed inputs are not the ones
    this job staged: the top deck (issue #4971) and, since issue #8400, the
    include closure -- compared as the *staged* bytes the runner hashed, never
    the source files on this host. A runner that reported no digest, or no
    closure, is checked only as far as its evidence goes.

    Returns the ``environment.remote`` fragment carrying the runner's closure
    evidence (:data:`~klayout_tools.sim_netlist_scope.RUNNER_CLOSURE`), with
    :data:`~klayout_tools.sim_netlist_scope.CLOSURE_VERIFIED_BY` set once the
    reported include digests matched the staged inputs."""
    env = report.get("environment") or {}
    closure = runner_netlist_closure(report)
    reported = env.get("netlist_sha256")
    hashed = [entry["sha256"] for entry in closure or () if entry["sha256"]]
    if reported is None and not hashed:
        return {RUNNER_CLOSURE: closure}
    expected_deck, expected_includes = expected_inputs()
    if reported is not None and (
        not isinstance(reported, str) or reported.lower() != expected_deck.lower()
    ):
        raise SimError(
            f"batch job {job_id}: expected staged netlist sha256 {expected_deck}, "
            f"runner reported {reported!r}",
            code=COLLECTED_NETLIST_MISMATCH,
        )
    if not hashed:
        return {RUNNER_CLOSURE: closure}
    expected = [
        expected_deck.lower(),
        *(digest.lower() for digest in expected_includes),
    ]
    if hashed != expected:
        raise SimError(
            f"batch job {job_id}: the runner's include closure differs from the "
            f"staged inputs (expected sha256 {expected}, runner reported {hashed}); "
            "an include file changed since the job was submitted",
            code=COLLECTED_NETLIST_MISMATCH,
        )
    return {RUNNER_CLOSURE: closure, CLOSURE_VERIFIED_BY: "worker"}


def request_sha256(request: dict[str, Any]) -> str:
    """Digest of the whole request (what receipts written before #5194 recorded)."""
    return hashlib.sha256(
        json.dumps(request, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def receipt_request_sha256(request: dict[str, Any]) -> str:
    """Digest used by single-job corner receipts: submission-only batch
    fields (``capacity_wait_s``, ...) are excluded so a flag-less ``--attach``
    of the original request verifies (issue #5194)."""
    from . import sim_batch_shards

    return sim_batch_shards.receipt_request_sha256(request)


def corner_receipt_identity(
    request: dict[str, Any],
    netlist_sha256: str | None,
    netlist_closure: Sequence[dict[str, Any]] | None = None,
    *,
    corner_points: list[Any] | None = None,
) -> dict[str, Any]:
    from .sim_batch_resume_receipt import request_digests

    identity: dict[str, Any] = request_digests(request)
    if netlist_sha256 is not None:
        identity["netlist_sha256"] = netlist_sha256
    if netlist_closure is not None:
        identity["netlist_closure"] = list(netlist_closure)
    if corner_points is not None:
        identity["unit_count"] = len(corner_points)
        if (digest := units_digest(corner_points)) is not None:
            identity["units_sha256"] = digest
            identity["corner_ids"] = [point.corner_id for point in corner_points]
    return identity


def _read_receipt(artifacts_dir: str) -> dict[str, Any] | None:
    return _read_receipt_file(os.path.join(artifacts_dir, BATCH_RECEIPT_FILENAME))


def _read_receipt_file(path: str, *, for_resume: bool = False) -> dict[str, Any] | None:
    """Paid resume requires a readable receipt when the file is present."""
    try:
        with open(path, encoding="utf-8") as handle:
            receipt = json.load(handle)
        if not isinstance(receipt, dict):
            raise ValueError("expected a JSON object")
    except (OSError, ValueError) as exc:
        if for_resume and not isinstance(exc, FileNotFoundError):
            raise SimError(
                f"--resume: cannot read batch receipt {path}: {exc}",
                code="batch_receipt_unreadable",
            ) from exc
        return None
    return receipt


def receipt_records_failure(path: str, job_id: str) -> bool:
    receipt = _read_receipt_file(path)
    return (
        receipt is not None
        and receipt.get("job_id") == job_id
        and receipt.get("state") == "failed"
    )


def receipt_confirms_allocation(path: str, job_id: str) -> bool:
    """Whether the receipt recorded a confirmed instance for this exact job."""
    receipt = _read_receipt_file(path)
    return (
        receipt is not None
        and receipt.get("job_id") == job_id
        and receipt.get("allocation_confirmed") is True
    )


def shard_confirms_allocation(
    shard: tuple[_ShardManifest, int] | None, job_id: str
) -> bool:
    """Read the allocation flag for this job, including a shard retried in this run."""
    if shard is None:
        return False
    manifest, index = shard
    key = str(index)
    with manifest._lock:
        entry = manifest._entries.get(key, manifest.prior.get(key, {}))
        return (
            entry.get("job_id") == job_id and entry.get("allocation_confirmed") is True
        )


def attached_allocation_confirmed(
    config: BatchConfig,
    job_id: str,
    path: str,
    shard: tuple[_ShardManifest, int] | None,
) -> bool:
    """Replay sightings received during the attachment's final status read."""
    from .sim_batch_observer import current_job_observer

    observer = current_job_observer()
    if observer and observer.was_listed and observer.was_listed(config, job_id):
        return True
    return shard_confirms_allocation(shard, job_id) or receipt_confirms_allocation(
        path, job_id
    )


def _confirm_receipt(path: str, job_id: str) -> None:
    from . import sim_batch

    receipt = _read_receipt_file(path)
    if receipt is not None and receipt.get("job_id") == job_id:
        sim_batch._write_batch_receipt(path, {**receipt, "allocation_confirmed": True})


def bind_allocation_record(
    config: BatchConfig,
    job_id: str,
    path: str,
    shard: tuple[_ShardManifest, int] | None,
) -> None:
    """Keep a writer for this job while a batch set may still probe its inventory."""
    from .sim_batch_observer import AllocationRecord, current_job_observer
    from .sim_batch_shard_map import confirm_finished_allocation

    observer = current_job_observer()
    if observer is None or observer.on_allocation_record is None:
        return
    if shard is None:
        persist = partial(_confirm_receipt, path, job_id)
        after_run = partial(confirm_finished_allocation, path, job_id, sharded=False)
    else:
        manifest, index = shard
        persist = partial(manifest.mark, index, "allocated", job_id=job_id)
        after_run = partial(manifest.confirm_finished_allocation, job_id)
    observer.on_allocation_record(config, job_id, AllocationRecord(persist, after_run))


def update_poll_receipt(
    path: str | None, original: dict[str, Any] | None, **fields: Any
) -> None:
    """Complete a submit receipt, preserving any evidence recorded during the
    poll. Its ``state`` is not evidence: a receipt whose update after the launch
    failed still reads ``launching`` (issue #10567)."""
    from . import sim_batch

    if path is None or original is None:
        return
    current = _read_receipt_file(path)
    if current is not None and current.get("job_id") != original["job_id"]:
        return
    evidence = {**(current or {}), "state": original["state"]}
    sim_batch._write_batch_receipt(path, {**original, **evidence, **fields})


def _records_closure(
    receipt: dict[str, Any], netlist_closure: Sequence[dict[str, Any]] | None
) -> bool:
    """Whether ``receipt`` records the very ``netlist_closure`` key (issue
    #8400). ``False`` for a receipt without the field or when no key was
    supplied: neither is evidence, and each caller decides what that means."""
    recorded = receipt.get("netlist_closure")
    return netlist_closure is not None and recorded == list(netlist_closure)


class AttachCheck(NamedTuple):
    """What :func:`check_attach_receipt` made of the local submit receipt."""

    #: Whether the receipt recorded the very include-closure key this run
    #: supplied, so it can vouch for the closure (issue #8400).
    closure_verified: bool
    #: ``{target, unhashed_reason}`` per include the worker reads for itself,
    #: as the receipt recorded it under a nonce no later run re-matches (issue
    #: #11346): the job was collected because everything else matched, and
    #: these entries stay unverified.
    unverified: tuple[dict[str, str], ...] = ()
    #: This job's receipt recorded a ``request_sha256``, and it matched. One
    #: recording no digest does not tie the job to this request (#11633).
    receipt_matched: bool = False


def check_attach_receipt(
    artifacts_dir: str,
    job_id: str,
    request: dict[str, Any],
    netlist_sha256: str | None = None,
    netlist_closure: Sequence[dict[str, Any]] | None = None,
) -> AttachCheck:
    """Refuse ``--attach`` with a request other than the one the job was
    submitted from, when the local submit receipt says so. No receipt, an
    unreadable one, or one for a different job id -> proceed, nothing verified.
    Settings a ``--batch-set`` flag writes may differ (issue #11816).

    Returns what the receipt vouched for; ``closure_verified`` is ``False``
    whenever it records nothing this run can vouch for. A recorded closure
    that differs in anything this host can read refuses as an edit, since
    restoring files is the remedy. One that differs only in the nonces of the
    includes the worker reads for itself (issue #11346; #8697 had refused
    those) is collected, with them returned as ``unverified``. A receipt that
    recorded an ``unresolved`` closure still refuses: that nonce can never be
    satisfied."""
    from . import sim_batch
    from .sim_batch_resume_receipt import _accepted_digests, attach_request_sha256

    receipt = _read_receipt(artifacts_dir)
    if receipt is None or receipt.get("job_id") != job_id:
        return AttachCheck(False)
    path = os.path.join(artifacts_dir, sim_batch.BATCH_RECEIPT_FILENAME)
    recorded = receipt.get("request_sha256")
    supplied = receipt_request_sha256(request)
    if (
        isinstance(recorded, str)
        and recorded not in _accepted_digests(receipt, request)
        and receipt.get("attach_request_sha256") != attach_request_sha256(request)
    ):
        raise SimError(
            f"--attach {job_id}: the supplied request (sha256 {supplied}) is not "
            f"the request this job was submitted from (receipt {path} records "
            f"request_sha256 {recorded}); pass the original request file",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    recorded_netlist = receipt.get("netlist_sha256")
    if recorded_netlist is not None and recorded_netlist != netlist_sha256:
        raise SimError(
            f"--attach {job_id}: the top-level netlist (sha256 {netlist_sha256}) "
            f"differs from the submitted deck (receipt {path} records "
            f"netlist_sha256 {recorded_netlist}); supply the original netlist",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    if "netlist_closure" in receipt and not _records_closure(receipt, netlist_closure):
        unverified = check_recorded_closure(
            receipt["netlist_closure"], netlist_closure, job_id=job_id, path=path
        )
        return AttachCheck(False, unverified, isinstance(recorded, str))
    verified = _records_closure(receipt, netlist_closure)
    return AttachCheck(verified, (), isinstance(recorded, str))


def units_digest(corner_points: list[Any]) -> str | None:
    """Use the same ordered corner identity as the fleet shard manifest."""
    from .sim_batch import _units_digest

    if all(hasattr(point, "corner_id") for point in corner_points):
        return _units_digest(corner_points)
    return None


def new_receipt(
    config: Any,
    job_id: str,
    request: dict[str, Any],
    corner_points: list[Any],
    netlist_sha256: str | None = None,
    netlist_closure: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The submit receipt of a fresh job, before its launch: how that went is
    :class:`~klayout_tools.sim_batch_launch_record.LaunchRecord`'s to add. No
    bucket (its name carries the cloud account id, issue #4079).
    ``unit_count`` (issue #5350) lets ``--resume`` re-attach only to a job that
    covered exactly the units it is about to dispatch. The digest
    distinguishes equal-sized subsets.
    ``netlist_closure`` (issue #8400) is the include-closure key the job was
    submitted with, so a later ``--attach``/``--resume`` can tell whether an
    included file changed since."""
    return {
        "job_id": job_id,
        "jobs_prefix": getattr(config, "jobs_prefix", None),
        "region": getattr(config, "region", None),
        "profile": getattr(config, "profile", None),
        **corner_receipt_identity(
            request, netlist_sha256, netlist_closure, corner_points=corner_points
        ),
        "state": None,
    }


class ResumableJob(NamedTuple):
    job_id: str
    closure_verified: bool
    receipt: dict[str, Any]
    #: Why this job may overlap the request but its results cannot be reused.
    reuse_blocker: str | None = None


def resumable_job(
    artifacts_dir: str,
    request: dict[str, Any],
    unit_count: int,
    resume: bool,
    netlist_sha256: str | None = None,
    *,
    units_sha256: str | None = None,
    require_units_digest: bool = False,
    sharded_resume: bool = False,
    netlist_closure: Sequence[dict[str, Any]] | None = None,
    batch_netlist: BatchNetlist | None = None,
) -> ResumableJob | None:
    """Select a prior job by its request, ordered units and deck identity.

    A worker-read include or an ambiguous legacy receipt can leave a job that
    may cover these units but whose results cannot be verified. Return it with
    the reason so dispatch can check its status before paying for replacement.
    Dispatch supplies its staged netlist so we can require a readable receipt
    and refuse reuse from an unverifiable dependency scan."""
    from .sim_batch_observer import capacity_retry_report, is_retired_job
    from .sim_batch_resume_receipt import overlapping_legacy_job, runs_units_of
    from .sim_batch_worker_library import refuse_unverified_receipt

    if not resume or capacity_retry_report() is not None:
        return None
    receipt = _read_receipt_file(
        os.path.join(artifacts_dir, BATCH_RECEIPT_FILENAME),
        for_resume=batch_netlist is not None,
    )
    # Skip a receipt a retry replaced (#11689) or whose job orphaned every unit.
    if receipt is None or any(map(receipt.get, (SUPERSEDED_FIELD, "units_orphaned"))):
        return None
    job_id = receipt.get("job_id")
    if not isinstance(job_id, str) or not job_id or is_retired_job(job_id):
        return None
    refuse_unverified_receipt(batch_netlist, receipt, job_id)
    if receipt.get("netlist_sha256", netlist_sha256) != netlist_sha256:
        return None
    if receipt.get("unit_count") != unit_count:
        return None
    # Count alone cannot tell two slices apart. A sharded resume still looks at a
    # job with no unit digest, only so as not to launch beside it.
    legacy_units = None if require_units_digest and not sharded_resume else units_sha256
    if receipt.get("units_sha256", legacy_units) != units_sha256:
        return None
    unverifiable = resume_blockers(receipt, netlist_closure)
    if unverifiable is None:
        return None
    runs = runs_units_of(receipt, request)
    if not runs or (sharded_resume and "units_sha256" not in receipt):
        return overlapping_legacy_job(job_id, receipt, runs) if sharded_resume else None
    if unverifiable:
        reason = "the worker reads an include this host cannot verify: " + "; ".join(
            unverifiable
        )
        return ResumableJob(job_id, False, receipt, reason)
    print_diagnostic(
        f"klt sim: --resume re-attaching to batch job {job_id} instead of resubmitting"
    )
    return ResumableJob(job_id, _records_closure(receipt, netlist_closure), receipt)


def resumable_job_id(
    artifacts_dir: str,
    request: dict[str, Any],
    unit_count: int,
    resume: bool,
    netlist_sha256: str | None = None,
    **criteria: Any,
) -> str | None:
    """The eligible job ID for callers that only need the identifier."""
    job = resumable_job(
        artifacts_dir, request, unit_count, resume, netlist_sha256, **criteria
    )
    return job.job_id if job and not job.reuse_blocker else None


def note_closure_verification(environment: dict[str, Any] | None, basis: str) -> None:
    """Record on a collected job's environment what bound its include closure
    to the submitted inputs (issue #8400). An earlier basis stays: the
    runner's own digests outrank a receipt."""
    if environment is not None:
        environment.setdefault(CLOSURE_VERIFIED_BY, basis)
