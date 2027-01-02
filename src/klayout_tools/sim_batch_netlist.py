"""One client's snapshot of the source and staged bytes of a batch netlist.

A fleet stages its whole job closure once (:func:`fleet_netlist`) and builds
every fresh shard from the snapshot that call returns (issue #8947).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import sim_batch_observer, sim_checkpoint, sim_staging
from ._provenance import sha256_file
from .sim_batch_contract import BATCH_NETLIST_FILENAME, BATCH_REQUEST_FILENAME
from .sim_environment_report import NetlistDigests
from .sim_errors import SimError
from .sim_provenance import closure_entries
from .sim_spiceinit import validate_ngspice_init


@dataclass(frozen=True)
class BatchNetlist(NetlistDigests):
    staged: sim_staging.StagedNetlist | None

    @classmethod
    def capture(
        cls, request: dict[str, Any], netlist_path: str, *, repo_root: str | None = None
    ) -> BatchNetlist:
        try:
            staged = sim_staging.stage_netlist(
                netlist_path,
                netlist_staged_name=BATCH_NETLIST_FILENAME,
                reserved_names=(BATCH_REQUEST_FILENAME,),
                roots=sim_staging.host_resolved_roots(request),
                capture_bytes=True,
                ngspice_init=validate_ngspice_init(
                    (request.get("options") or {}).get("ngspice_init")
                ),
            )
        except sim_staging.IncludeStagingError as exc:
            # A legacy report with no comparable evidence can still be collected.
            return cls(
                sha256_file(netlist_path), {"netlist_closure_error": str(exc)}, None
            )
        entries = closure_entries(staged, repo_root)
        return cls(entries[0]["sha256"], {"netlist_closure": entries}, staged)

    def require_staged(self) -> sim_staging.StagedNetlist:
        if self.staged is None:
            reason = self.closure["netlist_closure_error"]
            raise SimError(f"cannot verify staged batch netlist: {reason}")
        return self.staged

    def staged_digests(self) -> tuple[str, list[str]]:
        staged = self.require_staged()
        digests = [
            hashlib.sha256(item.content.encode("utf-8")).hexdigest()
            if item.content is not None
            else entry["sha256"]
            for item, entry in zip(
                staged.files, self.closure["netlist_closure"], strict=False
            )
        ]
        return digests[0], digests[1:]

    def closure_key(self) -> list[dict[str, Any]]:
        if self.staged is None:
            return sim_checkpoint.unresolved_closure_key(
                self.closure["netlist_closure_error"]
            )
        entries = self.closure["netlist_closure"]
        return sim_checkpoint.offhost_closure_key(
            (entry["sha256"] for entry in entries[1 : 1 + len(self.staged.includes)]),
            self.staged.host_resolved_includes,
        )


def unverifiable_closure_details(recorded: Any) -> list[str]:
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


def nonce_blind(closure: Sequence[Any]) -> list[Any]:
    """``closure`` with every entry's ``nonce`` ignored, so two keys of the
    same files compare equal even though each run keyed its worker-read
    entries afresh (:func:`sim_checkpoint.offhost_closure_key`)."""
    return [
        {**entry, "nonce": None} if isinstance(entry, dict) else entry
        for entry in closure
    ]


def nonce_only_entries(
    recorded: Any, supplied: Sequence[Any] | None
) -> list[Any] | None:
    """The entries of a receipt's ``netlist_closure`` that carry a nonce, when
    only those nonces keep it from this run's key ``supplied`` (issue
    #11346); ``None`` when the keys differ in something this host can read, or
    ``supplied`` is no key."""
    if supplied is None or not isinstance(recorded, list):
        return None
    if nonce_blind(recorded) != nonce_blind(supplied):
        return None
    return [entry for entry in recorded if isinstance(entry, dict) and "nonce" in entry]


def check_recorded_closure(
    recorded: Any,
    supplied: Sequence[dict[str, Any]] | None,
    *,
    job_id: str,
    path: str,
) -> tuple[dict[str, str], ...]:
    """What an ``--attach`` may collect of a receipt's ``netlist_closure``
    that is not this run's key ``supplied`` (issues #8400, #8697, #11346).

    Raises ``resume_fingerprint_mismatch`` when the keys differ in anything
    this host can read -- an edited include, another set of worker-read
    targets; restoring the files is the remedy -- or when the receipt recorded
    an ``unresolved`` closure, whose nonce no restored file satisfies. When
    only the nonces of the directives the worker reads for itself keep the
    keys apart, the job is collectable, and those entries are returned as
    ``{target, unhashed_reason}``: to be reported as unverified, never
    vouched for. ``job_id`` and ``path`` name the job and the receipt.
    """
    from . import sim_batch

    nonced = nonce_only_entries(recorded, supplied)
    if nonced and all("host_resolved" in entry for entry in nonced):
        return tuple(
            {"target": e["host_resolved"], "unhashed_reason": e.get("reason")}
            for e in nonced
        )
    if nonced is None:
        detail = (
            "the netlist's include closure differs from the submitted one "
            f"(receipt {path} records netlist_closure {recorded}); supply the "
            "original include files"
        )
    else:
        detail = (
            "cannot verify the submitted include closure on this host (receipt "
            f"{path} recorded an unresolved include closure, keyed to never "
            f"match a later run): {'; '.join(unverifiable_closure_details(recorded))}"
        )
    raise SimError(
        f"--attach {job_id}: {detail}", code=sim_batch.BATCH_SHARD_MANIFEST_CODE
    )


def resume_blockers(
    receipt: dict[str, Any], supplied: Sequence[dict[str, Any]] | None
) -> tuple[str, ...] | None:
    """What keeps ``--resume`` from attaching to the receipt's job because of
    its ``netlist_closure``, given this run's key (issue #10652).

    Empty when the keys match or the receipt records none. ``None`` when they
    differ in something this host can see: a changed request. Otherwise only
    the entries neither run can verify differ, by their nonces, and those are
    returned. A set retrying a job it submitted itself has none of them."""

    if "netlist_closure" not in receipt:
        return ()
    if supplied is None:
        return None
    recorded = receipt["netlist_closure"]
    if recorded == list(supplied):
        return ()
    details = unverifiable_closure_details(recorded)
    if not details or nonce_blind(recorded) != nonce_blind(supplied):
        return None
    return (
        ()
        if sim_batch_observer.owns_retry_job(receipt.get("job_id"))
        else tuple(details)
    )


def capture_digests(
    request: dict[str, Any],
    netlist_path: str,
    dispatch_netlist_path: str,
    *,
    backend: str,
    repo_root: str | None = None,
) -> tuple[NetlistDigests, NetlistDigests]:
    """``(dispatch snapshot, report digests)`` captured before any dispatch.

    The batch backends ship, verify and fingerprint the closure of
    ``dispatch_netlist_path`` -- the request's own netlist, unless a rewrite
    produced a copy (the per-instance mismatch gate, issue #10175). The
    report's digests always pin the request's own files, so
    ``environment.netlist_sha256`` / ``netlist_closure``, the completion
    record's netlist identity and ``provenance.input.content_hash`` read the
    same for a gated run on any backend and stay stable across the temp
    directories a gated copy is written to. Both returns are one object when
    nothing was rewritten or the backend stages nothing.
    """
    if backend not in ("batch", "batch-service"):
        report = NetlistDigests.capture(request, netlist_path, repo_root=repo_root)
        return report, report
    snapshot = BatchNetlist.capture(request, dispatch_netlist_path, repo_root=repo_root)
    report = (
        snapshot
        if dispatch_netlist_path == netlist_path
        else NetlistDigests.capture(request, netlist_path, repo_root=repo_root)
    )
    return snapshot, report


def receipt_for(
    config: Any,
    job_id: str,
    request: dict[str, Any],
    corner_points: list[Any],
    batch_netlist: BatchNetlist | None,
) -> dict[str, Any]:
    """The submit receipt of ``job_id`` as dispatched with ``batch_netlist``:
    what a first launch and a recovery launch (#11678) both record."""
    from . import sim_batch_receipt  # imports this module

    return sim_batch_receipt.new_receipt(
        config,
        job_id,
        request,
        corner_points,
        batch_netlist.sha256 if batch_netlist else None,
        batch_netlist.closure_key() if batch_netlist else None,
    )


def job_netlist(
    request: dict[str, Any],
    path: str,
    captured: BatchNetlist | None,
    expected_sha256: str | None,
) -> BatchNetlist:
    """Reuse the report snapshot or capture one for a direct backend caller."""
    snapshot = captured or BatchNetlist.capture(request, path)
    if expected_sha256 is not None and expected_sha256 != snapshot.sha256:
        raise SimError("batch netlist changed since its source digest was captured")
    return snapshot


def fleet_netlist(
    request: dict[str, Any],
    path: str,
    request_dir: str | None,
    batch_netlist: BatchNetlist | None,
) -> sim_staging.StagedNetlist:
    """Stage the whole job closure once for a fleet, before any shard's first
    S3 write, and return the netlist snapshot every fresh shard's job is
    built from (issue #8947).

    An unstageable include or model input (issue #2668) must refuse the
    submit here, not surface as K lost shards after some uploaded, so both
    the netlist and the model closure go through
    :func:`sim_staging.stage_sim_job`. The snapshot is the caller's when
    ``batch_netlist`` is supplied, else one captured now; either way the
    netlist is walked once per request. Its files carry the bytes they were
    staged with, so a shard uploads what this call validated even when a
    source file changes before the upload.
    """
    snapshot = job_netlist(request, path, batch_netlist, None)
    if snapshot.staged is None:
        # A capture keeps the closure error for a report that can still be
        # collected with; a submit cannot ship an unresolved closure.
        raise SimError(f"backend 'batch': {snapshot.closure['netlist_closure_error']}")
    sim_staging.stage_sim_job(
        request,
        path,
        request_dir=request_dir,
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        reserved_names=(BATCH_REQUEST_FILENAME,),
        backend="batch",
        captured_netlist=snapshot.staged,
    )
    return snapshot.staged
