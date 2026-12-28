"""Issue #10199: what partial-stream recovery does when something goes wrong
around it -- a stream that fails to copy, a unit directory that cannot be
cleared, a foreign report on an interrupted attach, a runner interrupted
while its engine runs -- and how it words what it did not verify.

The fleets and stand-ins are those of ``test_sim_decks_partial_streams``;
nothing here touches ``aws``, S3 or the network.
"""

from __future__ import annotations

import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import test_sim_decks
from klayout_tools import sim_decks as sd
from klayout_tools.sim import SimError
from test_sim_decks_attach_mismatch import _collected_trees, _tree
from test_sim_decks_batch_split import _install, _run
from test_sim_decks_batch_timeout_recovery import (
    _FAILED,
    _FALLBACK,
    _TIMED_OUT,
    _KilledFleet,
    _request,
)
from test_sim_decks_partial_streams import (
    _CUT,
    _IDS,
    _MIXED,
    _ONE,
    _RECOVERY,
    _STDERR_NAME,
    _STDOUT,
    _STDOUT_NAME,
    _WHOLE,
    _assert_fallback,
    _ReclaimedFleet,
)


def _fail_copies(monkeypatch, unit_id: str, *names: str) -> None:
    """An I/O error part-way through copying ``names`` into ``unit_id``'s
    directory: some bytes land, then the copy raises."""
    real_copy = shutil.copyfile

    def copyfile(source, destination, **kwargs):
        target = Path(destination)
        if target.parent.name == unit_id and target.name.startswith(names):
            target.write_bytes(b"torn")
            raise OSError(5, "Input/output error")
        return real_copy(source, destination, **kwargs)

    monkeypatch.setattr(shutil, "copyfile", copyfile)


def _keep_stale(monkeypatch, path: Path) -> None:
    """A cleanup of ``path`` that fails silently, as ``ignore_errors`` lets a
    read-only subdirectory left by an earlier run do."""
    real_rmtree = shutil.rmtree

    def rmtree(target, *args, **kwargs):
        if Path(target) != path:
            real_rmtree(target, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", rmtree)


def _units(report: dict) -> dict[str, dict]:
    return {unit["id"]: unit for unit in report["units"]}


def test_a_stream_that_fails_to_copy_leaves_the_verified_units_recovered(
    tmp_path, monkeypatch
):
    """The failure costs its own stream only: the verified unit keeps its
    tree and record, the other stream of the same unit is installed and
    flagged, no torn or staged file is left, and the diagnostic names what
    was not installed."""
    _install(monkeypatch, _KilledFleet(_MIXED))
    _fail_copies(monkeypatch, "cut", _STDERR_NAME)
    outdir = tmp_path / "out"

    report = _run(tmp_path, _request(tmp_path, _IDS))

    units = _units(report)
    assert (units["done"]["status"], report["passed"]) == ("pass", 1)
    assert (outdir / "done" / "unit.json").is_file()
    _assert_fallback(units["cut"], outdir, _FALLBACK, {_STDOUT_NAME: _STDOUT})
    _assert_fallback(units["one"], outdir, _FALLBACK, _ONE)
    _assert_fallback(units["bad"], outdir, _FALLBACK, _WHOLE)
    assert (
        f"cut/{_STDERR_NAME} was not installed"
        in units["cut"]["diagnostics"][0]["message"]
    )
    recovery = report["environment"]["remote"][_RECOVERY]
    assert recovery["recovered_ids"] == ["done"]
    assert recovery["partial_streams"]["cut"] == [_STDOUT_NAME]


@pytest.mark.parametrize(
    ("failing", "survived"),
    [
        ((_STDERR_NAME,), {_STDOUT_NAME: _STDOUT}),
        ((_STDOUT_NAME, _STDERR_NAME), {}),
    ],
    ids=["second-copy", "every-copy"],
)
def test_an_interrupted_job_marks_exactly_the_streams_that_were_installed(
    tmp_path, monkeypatch, failing, survived
):
    """A copy that fails on a reclaimed job's snapshot: every installed
    stream is marked, nothing unmarked is left behind, and a unit with no
    surviving stream has no directory."""
    _install(monkeypatch, _ReclaimedFleet(_MIXED))
    _fail_copies(monkeypatch, "cut", *failing)
    outdir = tmp_path / "out"

    units = _units(_run(tmp_path, _request(tmp_path, _IDS)))

    _assert_marked(units["cut"], outdir, survived)
    assert (outdir / "cut").exists() == bool(survived)
    _assert_marked(units["done"], outdir, _WHOLE)
    for name in failing:
        assert (
            f"cut/{name} was not installed" in units["cut"]["diagnostics"][0]["message"]
        )


def _assert_marked(unit: dict, outdir: Path, streams: dict[str, bytes]) -> None:
    assert (unit.get("stdout_partial"), unit.get("stderr_partial")) == (
        True if _STDOUT_NAME in streams else None,
        True if _STDERR_NAME in streams else None,
    )
    assert _tree(outdir / unit["id"]) == streams


@pytest.mark.parametrize(
    "fleet", [_KilledFleet, _ReclaimedFleet], ids=["ceiling-kill", "reclaim"]
)
def test_nothing_is_installed_into_a_directory_cleanup_left_behind(
    tmp_path, monkeypatch, fleet
):
    """A unit directory that survives cleanup gets no stream beside the
    earlier run's files; the diagnostic says so, and the other units keep
    theirs."""
    _install(monkeypatch, fleet(_MIXED))
    outdir = tmp_path / "out"
    _collected_trees(outdir, ["cut"])
    before = _tree(outdir / "cut")
    _keep_stale(monkeypatch, outdir / "cut")

    units = _units(_run(tmp_path, _request(tmp_path, _IDS)))

    assert _tree(outdir / "cut") == before
    assert "stdout_partial" not in units["cut"]
    assert "stderr_partial" not in units["cut"]
    message = units["cut"]["diagnostics"][0]["message"]
    assert "no stream of cut was installed" in message
    assert "could not be cleared" in message
    _assert_marked(units["one"], outdir, _ONE)


def test_an_interrupted_attach_refuses_a_foreign_report_and_touches_nothing(
    tmp_path, monkeypatch
):
    """The job was submitted from this request, but the report in its upload
    names other decks: the attach ID check runs before the output directory
    is cleared or written."""
    fleet = _ReclaimedFleet(_MIXED, report="foreign")
    test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    request = _request(tmp_path, _IDS)
    submitted = _run(tmp_path, request, submit_only=True)
    outdir = tmp_path / "out"
    _collected_trees(outdir, _IDS)
    before = _tree(outdir)

    with pytest.raises(SimError) as err:
        _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert err.value.code == "attach_request_mismatch"
    assert _tree(outdir) == before


def test_an_interrupted_attach_with_a_matching_report_is_still_a_snapshot(
    tmp_path, monkeypatch
):
    """A readable report that passes the ID check changes nothing else: every
    unit stays interrupted over its streams, none reported from the report."""
    fleet = _ReclaimedFleet(_MIXED, report="deck")
    test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    request = _request(tmp_path, _IDS)
    submitted = _run(tmp_path, request, submit_only=True)

    report = _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert (report["passed"], report["errored"]) == (0, 5)
    units = _units(report)
    _assert_fallback(units["cut"], tmp_path / "out", "batch_job_interrupted", _CUT)


@pytest.mark.parametrize(
    ("status", "records_read"),
    [(_TIMED_OUT, True), (_FAILED, False)],
    ids=["ceiling-kill", "failed"],
)
def test_the_run_message_claims_no_more_than_was_checked(
    tmp_path, monkeypatch, status, records_read
):
    """With records present but not read (a ``failed`` job), nothing says a
    unit had none: completion is reported as unverified."""
    fleet = _KilledFleet(
        {unit: [lambda d: (d / "unit.json").unlink()] for unit in ("done", "cut")}
        if records_read
        else {},
        status=status,
    )
    _install(monkeypatch, fleet)

    report = _run(tmp_path, _request(tmp_path, ["done", "cut"]))

    message = report["environment"]["remote"][_RECOVERY]["message"]
    assert ("no unit has a valid completion record" in message) == records_read
    assert ("no unit's completion was verified" in message) != records_read
    for unit in report["units"]:
        text = unit["diagnostics"][0]["message"]
        assert "completion was not verified for this collection" in text
        assert "left no valid completion record" not in text


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, RuntimeError])
def test_an_interrupted_runner_kills_and_reaps_its_engine(
    tmp_path, monkeypatch, interrupt
):
    """Whatever unwinds the wait, the engine is not left running to spend CPU
    and write into the transcript after the caller has gone."""
    real_wait = subprocess.Popen.wait
    engines: list[subprocess.Popen] = []

    def wait(process, timeout=None):
        if timeout is not None and not engines:
            engines.append(process)
            raise interrupt
        return real_wait(process, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)

    with pytest.raises(interrupt):
        sd._spawn_engine(
            [sys.executable, "-c", "import time; time.sleep(600)"],
            unit_dir=str(tmp_path),
            timeout_s=600,
            diagnostics=[],
            binary="engine",
        )

    assert engines[0].returncode == -signal.SIGKILL
