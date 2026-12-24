"""A launched batch job is recorded before its "launched" line is printed
(issue #10562).

``klt sim --backend batch`` announces a launched job on stderr. That write can
fail for reasons other than a closed reader -- stderr redirected to a file on
a disk that fills up raises ``ENOSPC`` -- and the client then stops with the
paid job running. The submit receipt is what lets ``--resume`` re-attach to
that job instead of launching a second one, so it has to be on disk before the
line is attempted. Offline throughout: the fake batch transport stands in for
the fleet, on the unsharded single-job path.
"""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import sys

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

#: Matched on the message text, not on a line count, so the progress lines
#: printed before the launch are free to change.
LAUNCHED_LINE = "launched; re-attach"
#: The one unit `_batch_request` expands to; a resumed run reassembles the
#: collected report by this id.
CORNER_ID = "default/novdd/27C"


class _FullDiskStderr(io.StringIO):
    """A stderr whose disk is full for every write carrying ``needle``."""

    def __init__(self, needle: str) -> None:
        super().__init__()
        self.needle = needle
        self.refused: list[str] = []

    def write(self, text: str) -> int:
        if self.needle in text:
            self.refused.append(text)
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return super().write(text)


def test_enospc_on_the_launched_line_keeps_the_receipt_and_resume_reattaches(
    tmp_path, monkeypatch
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=(CORNER_ID,))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, _batch_request(tmp_path)))
    artifacts = tmp_path / "artifacts"
    receipt_path = artifacts / sb.BATCH_RECEIPT_FILENAME
    stderr = _FullDiskStderr(LAUNCHED_LINE)

    # Whether the failed line also fails the run is not this test's to pin:
    # what must hold is that the launched job is on record either way.
    with monkeypatch.context() as patched, contextlib.suppress(OSError):
        patched.setattr(sys, "stderr", stderr)
        sim.run_sim(path, artifacts_dir=str(artifacts))

    assert len(stderr.refused) == 1  # the write did fail, once
    launched = [argv[argv.index("--job") + 1] for argv in _launches(runner)]
    assert len(launched) == 1
    assert receipt_path.exists(), "the launched job was never recorded"
    assert json.loads(receipt_path.read_text())["job_id"] == launched[0]

    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    assert len(_launches(runner)) == 1  # re-attached: no second paid job
    assert resumed["environment"]["remote"]["job_id"] == launched[0]
    assert json.loads(receipt_path.read_text())["job_id"] == launched[0]
