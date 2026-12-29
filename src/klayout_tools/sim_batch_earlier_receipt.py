"""The submit receipt a new launch record replaces (issue #10591).

The receipt at ``batch-receipt.json`` may be all that names an earlier paid
job, and a launch record takes its place before the new launch is known to
happen. So the earlier one is copied to ``batch-receipt.json.previous`` first,
and a launch that never happened renames the copy back, which needs no free
space. An earlier receipt that cannot be read is not replaced at all.
"""

from __future__ import annotations

import contextlib
import os
from typing import Any

from . import sim_batch_receipt
from .sim_batch_contract import BatchError
from .sim_errors import SimError

#: Appended to the receipt's path to name the copy of the one it replaced.
PREVIOUS_SUFFIX = ".previous"

#: ``error.code`` of a launch refused because it would replace a receipt that
#: cannot be read; ``--resume`` stops with the same code.
RECEIPT_UNREADABLE_CODE = "batch_receipt_unreadable"


class EarlierReceipt:
    """What was at ``path`` when a launch record was about to take its place."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.copy_path = path + PREVIOUS_SUFFIX
        self._document: dict[str, Any] | None = None
        self._unreadable: BaseException | None = None
        #: A record is at ``path`` in place of what was there.
        self._displaced = False
        try:
            self._document = sim_batch_receipt._read_receipt_file(path, for_resume=True)
        except SimError as exc:
            # A directory there names no job, and the write onto it fails.
            if not os.path.isdir(path):
                self._unreadable = exc.__cause__

    @property
    def found(self) -> bool:
        return self._document is not None

    def replace_with(self, record: dict[str, Any]) -> None:
        """Put ``record`` at ``path``, keeping a copy of what it replaces. An
        :class:`OSError` leaves ``path`` as it was; a receipt there that cannot
        be read raises :class:`BatchError` instead."""
        from .sim_batch_shard_map import _publish_batch_json

        if self._unreadable is not None:
            raise BatchError(
                f"batch job {record['job_id']} was not launched: the earlier "
                f"receipt {self.path} cannot be read ({self._unreadable}), and "
                "replacing it could lose a job that was paid for. Restore it, or "
                "move it away once its job is accounted for, and run again",
                code=RECEIPT_UNREADABLE_CODE,
            )
        # Once displaced, the copy already holds the earlier receipt.
        if self._document is not None and not self._displaced:
            _publish_batch_json(self.copy_path, self._document)
        try:
            _publish_batch_json(self.path, record)
        except OSError:
            if not self._displaced:
                self.discard()
            raise
        self._displaced = True

    def put_back(self) -> None:
        """Leave ``path`` as it was before the record. On :class:`OSError` the
        record stays there and the copy is kept."""
        if self._document is None:
            os.unlink(self.path)
        else:
            os.replace(self.copy_path, self.path)
        self._displaced = False

    def discard(self) -> None:
        """Drop the copy: the earlier receipt no longer needs restoring."""
        if self._document is not None:
            with contextlib.suppress(OSError):
                os.unlink(self.copy_path)
