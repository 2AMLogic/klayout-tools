"""A batch job input whose staged copy must match a digest taken earlier.

A retry that reuses earlier jobs or results needs to run on the same inputs.
Digesting a source path and copying it later leaves a window in which the file
can change. :class:`VerifiedBatchInput` checks the copy in the private staging
directory that ``aws s3 cp`` will send, before the job uploads any bytes.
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
                "it was staged for upload. Restore the original input or submit "
                "a fresh run in a new output directory.",
                code=INPUT_CHANGED_CODE,
            )
