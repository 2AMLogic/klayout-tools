"""A batch job input whose staged copy must match a digest taken earlier.

A retry that reuses earlier jobs or results needs to run on the same inputs.
Digesting a source path and copying it later leaves a window in which the file
can change. :class:`VerifiedBatchInput` checks the copy in the private staging
directory that ``aws s3 cp`` will send, before the job uploads any bytes.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass

from ._digest import sha256_file_required
from .sim_batch_contract import BatchError
from .sim_batch_contract_spec import BatchJobInput

#: Same code as the identity check that runs before staging: both mean the
#: partial result being carried forward no longer matches the inputs.
INPUT_CHANGED_CODE = "resume_fingerprint_mismatch"


@dataclass(frozen=True)
class VerifiedBatchInput(BatchJobInput):
    """A :class:`BatchJobInput` copied from ``local_path`` whose staged copy
    must hash to ``sha256`` (``None`` verifies nothing)."""

    sha256: str | None = None

    def materialize(self, inputs_root: str) -> None:
        super().materialize(inputs_root)
        if self.sha256 is None or self.local_path is None:
            return
        if sha256_file_required(os.path.join(inputs_root, self.name)) != self.sha256:
            raise BatchError(
                f"the {self.label} input changed after it was checked and before "
                "it was staged for upload. Restore the original input or submit "
                "a fresh run in a new output directory.",
                code=INPUT_CHANGED_CODE,
            )


def share_identical_files(root: str, seen: dict[str, str]) -> None:
    """Replace each staged file under ``root`` whose bytes an earlier tree in
    ``seen`` (digest to path) already holds with a hard link to that copy, so
    eight shards of one deck do not keep eight of it. Where the link cannot be
    made the second copy stays."""
    for directory, _, names in os.walk(root):
        for name in names:
            path = os.path.join(directory, name)
            first = seen.setdefault(sha256_file_required(path), path)
            if first != path:
                with contextlib.suppress(OSError):
                    os.link(first, f"{path}.shared")
                    os.replace(f"{path}.shared", path)
