"""One client's snapshot of the source and staged bytes of a batch netlist."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from . import sim_checkpoint, sim_staging
from ._provenance import sha256_file
from .sim_batch_contract import BATCH_NETLIST_FILENAME, BATCH_REQUEST_FILENAME
from .sim_environment_report import NetlistDigests
from .sim_errors import SimError
from .sim_provenance import closure_entries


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
