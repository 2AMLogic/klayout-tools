"""``--attach`` request verification against the local submit receipt
(issue #4971). Split out of ``sim_batch`` (a file-size-ratchet monolith)."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

from . import sim_staging
from ._broken_pipe import print_diagnostic
from ._digest import normalize_sha256
from .sim_batch_contract import BATCH_NETLIST_FILENAME, BATCH_RECEIPT_FILENAME
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_contract_worker import _bounded_str
from .sim_errors import SimError
from .sim_netlist_scope import CLOSURE_VERIFIED_BY, RUNNER_CLOSURE

if TYPE_CHECKING:
    from .sim_batch import BatchConfig, _ShardManifest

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
    comparable identity; the digests do. ``None`` when the runner reported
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
            lifted.append(
                {
                    "target": _bounded_str(entry.get("target")),
                    "sha256": None,
                    "unhashed_reason": _bounded_str(entry.get("unhashed_reason"), 40),
                }
            )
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
    identity: dict[str, Any] = {"request_sha256": receipt_request_sha256(request)}
    if netlist_sha256 is not None:
        identity["netlist_sha256"] = netlist_sha256
    if netlist_closure is not None:
        identity["netlist_closure"] = list(netlist_closure)
    if corner_points is not None:
        identity["unit_count"] = len(corner_points)
        if (digest := units_digest(corner_points)) is not None:
            identity["units_sha256"] = digest
    return identity


def _legacy_digests(request: dict[str, Any]) -> set[str]:
    """Earlier writers used whole-request JSON or kept an empty batch block."""
    from . import sim_batch_shards

    accepted = {request_sha256(request), sim_batch_shards.request_sha256(request)}
    if "batch" not in request:
        accepted.add(sim_batch_shards.request_sha256({**request, "batch": {}}))
    return accepted


def _read_receipt(artifacts_dir: str) -> dict[str, Any] | None:
    return _read_receipt_file(os.path.join(artifacts_dir, BATCH_RECEIPT_FILENAME))


def _read_receipt_file(path: str) -> dict[str, Any] | None:
    """The local submit receipt, or ``None`` when there is none, it cannot be
    read or parsed, or it is not a JSON object."""
    try:
        with open(path, encoding="utf-8") as handle:
            receipt = json.load(handle)
    except (OSError, ValueError):
        return None
    return receipt if isinstance(receipt, dict) else None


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
    else:
        manifest, index = shard
        persist = partial(manifest.mark, index, "allocated", job_id=job_id)
    record_path = shard[0].path if shard is not None else path
    after_run = partial(
        confirm_finished_allocation, record_path, job_id, sharded=shard is not None
    )
    observer.on_allocation_record(config, job_id, AllocationRecord(persist, after_run))


def update_poll_receipt(
    path: str | None, original: dict[str, Any] | None, **fields: Any
) -> None:
    """Complete a submit receipt, preserving any evidence recorded during the poll."""
    from . import sim_batch

    if path is None or original is None:
        return
    current = _read_receipt_file(path)
    if current is not None and current.get("job_id") != original["job_id"]:
        return
    sim_batch._write_batch_receipt(path, {**original, **(current or {}), **fields})


def _records_closure(
    receipt: dict[str, Any], netlist_closure: Sequence[dict[str, Any]] | None
) -> bool:
    """Whether ``receipt`` records the very ``netlist_closure`` key (issue
    #8400). ``False`` for a receipt without the field or when no key was
    supplied: neither is evidence, and each caller decides what that means."""
    recorded = receipt.get("netlist_closure")
    return netlist_closure is not None and recorded == list(netlist_closure)


def _unverifiable_closure_details(recorded: Any) -> list[str]:
    """The unverifiable entries of a receipt's recorded ``netlist_closure``
    (issue #8697): the directives left to the executing host and the
    unresolvable closures ``sim_checkpoint.netlist_closure_key`` keys under a
    fresh nonce, so they match no later run -- not even an unchanged deck.
    A malformed value has none to name."""
    if not isinstance(recorded, list):
        return []
    details: list[str] = []
    for entry in recorded:
        if not isinstance(entry, dict):
            continue
        if "host_resolved" in entry:
            details.append(f"{entry['host_resolved']!r} ({entry.get('reason')})")
        elif "unresolved" in entry:
            details.append(f"unresolved: {entry['unresolved']}")
    return details


def check_attach_receipt(
    artifacts_dir: str,
    job_id: str,
    request: dict[str, Any],
    netlist_sha256: str | None = None,
    netlist_closure: Sequence[dict[str, Any]] | None = None,
) -> bool:
    """Refuse ``--attach`` with a request other than the one the job was
    submitted from, when the local submit receipt says so. No receipt, an
    unreadable one, or one for a different job id -> proceed unchanged.

    Returns whether the receipt recorded the supplied include-closure key
    (issue #8400) -- ``False`` whenever it records nothing this run can vouch
    for. A recorded closure holding entries no later run can re-match (issue
    #8697) refuses with a diagnostic that names them rather than claiming an
    edit, since restoring files on disk can never satisfy their nonce."""
    from . import sim_batch

    receipt = _read_receipt(artifacts_dir)
    if receipt is None or receipt.get("job_id") != job_id:
        return False
    path = os.path.join(artifacts_dir, sim_batch.BATCH_RECEIPT_FILENAME)
    recorded = receipt.get("request_sha256")
    supplied = receipt_request_sha256(request)
    accepted = {supplied}
    if "netlist_sha256" not in receipt:
        accepted.update(_legacy_digests(request))
    if isinstance(recorded, str) and recorded not in accepted:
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
        unverifiable = _unverifiable_closure_details(receipt["netlist_closure"])
        if unverifiable:
            raise SimError(
                f"--attach {job_id}: cannot verify the submitted include closure "
                f"on this host (receipt {path} recorded unverifiable include "
                f"entries, keyed to never match a later run): "
                f"{'; '.join(unverifiable)}",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        raise SimError(
            f"--attach {job_id}: the netlist's include closure differs from the "
            f"submitted one (receipt {path} records netlist_closure "
            f"{receipt['netlist_closure']}); supply the original include files",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    return _records_closure(receipt, netlist_closure)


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
    allocation_confirmed: bool = False,
) -> dict[str, Any]:
    """The submit receipt a fresh launch writes. ``getattr``: it is
    best-effort and must never break a run; no bucket (its name carries the
    cloud account id, issue #4079). ``unit_count`` (issue #5350) lets
    ``--resume`` re-attach only to a job that covered exactly the units it is
    about to dispatch. The digest distinguishes equal-sized subsets.
    ``netlist_closure`` (issue #8400) is the include-closure key the job was
    submitted with, so a later ``--attach``/``--resume`` can tell whether an
    included file changed since. ``allocation_confirmed`` (issue #9993) is
    set only when the launch summary confirmed an instance, so a resumed
    batch-set member does not withdraw a job that is merely still booting."""
    return {
        "job_id": job_id,
        "jobs_prefix": getattr(config, "jobs_prefix", None),
        "region": getattr(config, "region", None),
        "profile": getattr(config, "profile", None),
        "launched_at": datetime.now(timezone.utc).isoformat(),
        **({"allocation_confirmed": True} if allocation_confirmed else {}),
        **corner_receipt_identity(
            request, netlist_sha256, netlist_closure, corner_points=corner_points
        ),
        "state": None,
    }


class ResumableJob(NamedTuple):
    job_id: str
    closure_verified: bool


def resumable_job(
    artifacts_dir: str,
    request: dict[str, Any],
    unit_count: int,
    resume: bool,
    netlist_sha256: str | None = None,
    *,
    units_sha256: str | None = None,
    require_units_digest: bool = False,
    netlist_closure: Sequence[dict[str, Any]] | None = None,
) -> ResumableJob | None:
    """The job ``--resume`` should re-attach to instead of resubmitting
    (issue #5350): the one a prior unsharded submit recorded in the local
    receipt, when that receipt's request digest and unit count match this
    run's. No receipt, an unreadable or older one (no ``unit_count``), or any
    mismatch -> ``None`` (submit afresh; never attach stale results). A
    recorded ``netlist_closure`` (issue #8400) that differs from the supplied
    key is such a mismatch; a receipt without the field is an older one."""
    from .sim_batch_observer import capacity_retry_report, is_retired_job

    if not resume or capacity_retry_report() is not None:
        return None
    receipt = _read_receipt(artifacts_dir)
    if receipt is None:
        return None
    job_id = receipt.get("job_id")
    if not isinstance(job_id, str) or not job_id or is_retired_job(job_id):
        return None
    if receipt.get("netlist_sha256", netlist_sha256) != netlist_sha256:
        return None
    if receipt.get("unit_count") != unit_count:
        return None
    # A legacy whole-grid job is identified by request and count. On a
    # partial resume its count alone cannot distinguish two different slices.
    legacy_units = None if require_units_digest else units_sha256
    if receipt.get("units_sha256", legacy_units) != units_sha256:
        return None
    if "netlist_closure" in receipt and not _records_closure(receipt, netlist_closure):
        return None
    accepted = {receipt_request_sha256(request)}
    if "netlist_sha256" not in receipt:
        accepted.update(_legacy_digests(request))
    if receipt.get("request_sha256") not in accepted:
        return None
    print_diagnostic(
        f"klt sim: --resume re-attaching to batch job {job_id} instead of resubmitting"
    )
    return ResumableJob(job_id, _records_closure(receipt, netlist_closure))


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
    return job.job_id if job else None


def note_closure_verification(environment: dict[str, Any] | None, basis: str) -> None:
    """Record on a collected job's environment what bound its include closure
    to the submitted inputs (issue #8400). An earlier basis stays: the
    runner's own digests outrank a receipt."""
    if environment is not None:
        environment.setdefault(CLOSURE_VERIFIED_BY, basis)
