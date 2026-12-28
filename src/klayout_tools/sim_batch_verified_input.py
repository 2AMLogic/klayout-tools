"""A batch job input whose staged copy must match a digest taken earlier.

A capacity retry reuses the results of an earlier attempt, so the replacement
job must run the bytes that attempt did. Digesting a source path and copying it
later leaves a window in which the file can change. :class:`VerifiedBatchInput`
closes it where the upload tree is built: the copy in the private staging
directory is what ``aws s3 cp`` sends, so hashing that copy verifies the bytes
that actually ship, and nothing has been uploaded when a mismatch is raised.
"""

from __future__ import annotations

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
                "it was staged for upload, so results gathered across capacity "
                "retries would not all come from the same bytes. Submit a fresh "
                "run in a new output directory.",
                code=INPUT_CHANGED_CODE,
            )
