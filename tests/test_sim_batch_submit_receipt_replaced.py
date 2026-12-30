"""A launch that never happens leaves the earlier job's receipt behind it
(issue #10591).

A launch record takes the place of ``batch-receipt.json`` before the paid
command, and that file may be all that names an earlier paid job. An earlier
receipt that cannot be read is not replaced, and one that was replaced is kept
in ``batch-receipt.json.previous`` until the new launch succeeds. Job A is paid
for first here; a second run into the same directory then launches nothing, and
``--resume`` must still collect A without paying again. No cloud call is made.
"""

from __future__ import annotations

import os
import sys

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.batch_submit_fakes import corner_case, install, no_capacity
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch_receipt_before_launch import (
    PAID_REPORT,
    _fail_receipt_writes,
    _FullDiskStderr,
)
from test_sim_batch_submit_receipt_before_launch import (
    _collected_by,
    _read,
    _resume,
    _submit,
)


def _run_blocking(path, out) -> dict:
    return sim.run_sim(str(path), artifacts_dir=str(out))


@pytest.fixture
def fleet(monkeypatch):
    return install(monkeypatch, PaidFleet(PAID_REPORT))


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


def _receipt(out):
    return out / sb.BATCH_RECEIPT_FILENAME


def _copy(out):
    return out / f"{sb.BATCH_RECEIPT_FILENAME}.previous"


def _paid_job_a(tmp_path, out, fleet):
    path = corner_case(tmp_path)
    _submit(path, out)
    (job_a,) = fleet.paid
    return path, job_a, _receipt(out).read_text()


def _launch_commands(fleet) -> int:
    return sum(argv[1:2] == ["launch"] and "--apply" in argv for argv in fleet.calls)


@pytest.mark.parametrize("second_run", [_submit, _run_blocking])
@pytest.mark.parametrize("damage", ["mode", "content"])
def test_an_unreadable_earlier_receipt_is_not_replaced(
    tmp_path, out, fleet, second_run, damage
):
    if damage == "mode" and os.geteuid() == 0:
        pytest.skip("root reads a file whatever its mode")
    path, job_a, before = _paid_job_a(tmp_path, out, fleet)
    if damage == "mode":
        _receipt(out).chmod(0o200)
    else:
        _receipt(out).write_text(before[:20])
    fleet.launch_outcomes = [no_capacity()]

    with pytest.raises(sim.SimError) as refused:
        second_run(path, out)

    assert refused.value.code == "batch_receipt_unreadable"
    assert (fleet.paid, _launch_commands(fleet)) == ([job_a], 1)
    assert not _copy(out).exists()

    _receipt(out).chmod(0o644)  # read access, or the contents, restored
    _receipt(out).write_text(before)
    assert _collected_by(_resume(path, out)) == job_a
    assert fleet.paid == [job_a]


def test_a_refused_launch_puts_the_earlier_receipt_back(tmp_path, out, fleet):
    path, job_a, before = _paid_job_a(tmp_path, out, fleet)
    fleet.launch_outcomes = [no_capacity()]
    held: list[str] = []
    fleet.on_launch = lambda job_id: held.append(_copy(out).read_text())

    with pytest.raises(sim.SimError) as refused:
        _submit(path, out)

    assert refused.value.code == "batch_no_capacity"
    assert held == [before]  # kept while the launch is undecided
    assert _receipt(out).read_text() == before
    assert not _copy(out).exists()
    assert fleet.paid == [job_a]


def test_a_launch_that_succeeds_drops_the_copy(tmp_path, out, fleet):
    path, job_a, _ = _paid_job_a(tmp_path, out, fleet)

    job_b = _submit(path, out)["job_id"]

    assert fleet.paid == [job_a, job_b]
    assert _read(out)["job_id"] == job_b
    assert not _copy(out).exists()


@pytest.mark.parametrize("stderr_fails", [False, True], ids=["writable", "full"])
def test_the_earlier_receipt_comes_back_on_a_full_disk(
    tmp_path, out, fleet, monkeypatch, stderr_fails
):
    """Restoring it is a rename, so no receipt write has to succeed."""
    path, job_a, before = _paid_job_a(tmp_path, out, fleet)
    fleet.launch_outcomes = [no_capacity()]
    with monkeypatch.context() as patched:
        # The disk fills once the paid command for job B is under way.
        fleet.on_launch = lambda job_id: _fail_receipt_writes(patched)
        if stderr_fails:
            patched.setattr(sys, "stderr", _FullDiskStderr())
        with pytest.raises(sim.SimError) as refused:
            _submit(path, out)

    assert refused.value.code == "batch_no_capacity"
    assert _receipt(out).read_text() == before
    assert _collected_by(_resume(path, out)) == job_a
    assert fleet.paid == [job_a]


@pytest.mark.parametrize("stderr_fails", [False, True], ids=["writable", "full"])
def test_an_earlier_receipt_that_cannot_be_put_back_is_kept(
    tmp_path, out, fleet, monkeypatch, capsys, stderr_fails
):
    path, job_a, before = _paid_job_a(tmp_path, out, fleet)
    fleet.launch_outcomes = [no_capacity()]
    real_replace = os.replace

    def replace(source, destination):
        if str(source).endswith(".previous"):
            raise OSError(5, "Input/output error")
        real_replace(source, destination)

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", replace)
        if stderr_fails:
            patched.setattr(sys, "stderr", _FullDiskStderr())
        with pytest.raises(sim.SimError) as refused:
            _submit(path, out)

    assert refused.value.code == "batch_no_capacity"
    assert _copy(out).read_text() == before
    left = _read(out)
    assert left["job_id"] != job_a
    assert left["launch_outcome_unknown"] is True and "launch_ended_at" not in left
    warned = str(_copy(out)) in capsys.readouterr().err
    assert warned is (not stderr_fails)

    with pytest.raises(sim.SimError) as unknown:
        _resume(path, out)
    assert unknown.value.code == "batch_launch_unknown"
    assert fleet.paid == [job_a]  # nothing is launched while B is in doubt

    os.replace(_copy(out), _receipt(out))  # what the warning says to do
    assert _collected_by(_resume(path, out)) == job_a
    assert fleet.paid == [job_a]
