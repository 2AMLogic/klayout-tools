"""Issue #10199: a deck unit cut off from outside the runner keeps its
transcript.

``run_deck_unit`` used to hold the engine's streams in memory and write
``stdout.bin`` / ``stderr.bin`` only once the engine exited, so a runner
killed from outside -- a Spot reclaim, a job-ceiling kill, an instance loss
-- left the unit without a transcript. The worker now redirects the streams
into the unit's files as they arrive, and the client recovers whatever the
harness uploaded of a unit that wrote no completion record, flagged on the
unit as a cut transcript (``stdout_partial`` / ``stderr_partial``), never as
a result.

No test here invokes the real ``aws`` CLI, touches S3, or makes a network
call: the fleet is ``test_sim_decks_batch_timeout_recovery._KilledFleet``,
whose ``collect`` runs the real worker and then damages each unit tree the
way a kill would. One test kills a real ``klt sim`` process group;
everything else is in-process.
"""

from __future__ import annotations

import builtins
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_sim_decks
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools import sim_decks_recovery as rec
from klayout_tools.sim import SimError
from test_sim_decks import deck_request, run_local, write_request
from test_sim_decks_attach_mismatch import _collected_trees, _tree
from test_sim_decks_batch_split import _install, _MultiFleet, _run, _staged_ids
from test_sim_decks_batch_timeout_recovery import (
    _BANNER,
    _FAILED,
    _FALLBACK,
    _TIMED_OUT,
    _KilledFleet,
    _request,
)

_RECOVERY = rec.UNIT_RECOVERY_KEY
_STDOUT_NAME, _STDERR_NAME = sd.DECK_STDOUT_FILENAME, sd.DECK_STDERR_FILENAME

#: What the stand-in engine prints before it blocks: carriage returns, bytes
#: that are not UTF-8, and the ``Reference value`` trace a transient leaves.
_STDOUT = (
    b"\rTranscript start \xff\xfe not-utf8\n"
    b"Reference value : 1.000000e-06\n"
    b"Reference value : 5.400000e-06\n"
)
_STDERR = b"warn: \x80\x81\n"

_STREAM_ENGINE = r"""#!/usr/bin/env python3
# Deterministic engine stand-in: requires the runner to have opened both
# stream files before spawning it, prints a known binary transcript, then
# blocks when the deck says `block` (a unit a Spot reclaim caught mid-run).
# Marks an orderly exit with `exited`. Never touches a network.
import os
import sys
import time

if not all(os.path.isfile(name) for name in ("stdout.bin", "stderr.bin")):
    sys.stdout.buffer.write(b"MISSING\n")
    sys.stdout.buffer.flush()
    sys.exit(99)
sys.stdout.buffer.write(
    b"\rTranscript start \xff\xfe not-utf8\n"
    b"Reference value : 1.000000e-06\n"
    b"Reference value : 5.400000e-06\n"
)
sys.stdout.buffer.flush()
sys.stderr.buffer.write(b"warn: \x80\x81\n")
sys.stderr.buffer.flush()
with open(sys.argv[2], encoding="utf-8") as deck:
    if "block" in deck.read():
        time.sleep(600)
open("exited", "wb").close()
"""

# --------------------------------------------------------------------------- #
# The worker: streams on disk as they arrive
# --------------------------------------------------------------------------- #


def _one_deck(tmp_path: Path, deck: str, **fields) -> dict:
    """A one-unit local request driven by the stream stand-in, on ``deck``."""
    engine = tmp_path / "stream-ngspice"
    engine.write_text(_STREAM_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    request = deck_request(
        tmp_path,
        decks=[{"id": "u0", "deck": "deck.spice", **fields}],
        options={"ngspice_binary": str(engine)},
    )
    (tmp_path / "deck.spice").write_text(deck, encoding="utf-8")
    return request


def _record_stream_opens(monkeypatch, unit_dir: Path) -> list[tuple[str, bool]]:
    """Every open of the unit's stream files by the runner, with the mode
    and whether the engine had already exited (its ``exited`` mark is
    there)."""
    opens: list[tuple[str, bool]] = []
    real_open = builtins.open

    def spy(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and Path(file).parent == unit_dir:
            if Path(file).name in (_STDOUT_NAME, _STDERR_NAME):
                opens.append((mode, (unit_dir / "exited").exists()))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    return opens


def test_streams_are_open_before_the_engine_runs_and_only_read_afterwards(
    tmp_path, monkeypatch
):
    """Both files exist when the engine starts (the stand-in refuses to run
    otherwise) and hold what it printed; once it has exited the runner reads
    them back and never reopens them for writing, so no window exists in
    which a kill finds them truncated. A unit that ran to its verdict
    carries no partial marker."""
    request = _one_deck(tmp_path, "* caller deck\n", timeout_s=30)
    opens = _record_stream_opens(monkeypatch, tmp_path / "out" / "u0")

    report = run_local(tmp_path, request)

    unit, unit_dir = report["units"][0], tmp_path / "out" / "u0"
    assert (report["status"], unit["status"]) == ("pass", "pass")
    assert (unit_dir / _STDOUT_NAME).read_bytes() == _STDOUT
    assert (unit_dir / _STDERR_NAME).read_bytes() == _STDERR
    assert (unit_dir / "exited").is_file() and (unit_dir / "unit.json").is_file()
    assert [entry for entry in opens if entry[0] == "wb"] == [("wb", False)] * 2
    assert [entry for entry in opens if entry[0] == "rb"] == [("rb", True)] * 2
    assert "stdout_partial" not in unit and "stderr_partial" not in unit


def test_a_unit_timeout_keeps_the_bytes_printed_before_the_kill(tmp_path):
    """The runner-side timeout is unchanged: the bytes emitted before the
    kill are on disk, the verdict is ``timeout``, and no partial marker is
    added -- the unit reached a verdict of its own."""
    request = _one_deck(tmp_path, "* block\n", timeout_s=0.5)

    report = run_local(tmp_path, request)

    unit, unit_dir = report["units"][0], tmp_path / "out" / "u0"
    assert (unit["status"], unit["timed_out"], unit["exit_code"]) == (
        "timeout",
        True,
        None,
    )
    assert [d["code"] for d in unit["diagnostics"]] == ["timeout"]
    assert (unit_dir / _STDOUT_NAME).read_bytes() == _STDOUT
    assert (unit_dir / _STDERR_NAME).read_bytes() == _STDERR
    assert "stdout_partial" not in unit
    assert not (unit_dir / "exited").exists()


def test_a_runner_killed_from_outside_leaves_the_transcript_and_no_record(tmp_path):
    """The issue: a real ``klt sim`` whose engine is still running is
    killed -- runner and engine, the way a Spot reclaim takes the instance.
    What the engine had flushed is in the unit tree; the completion record
    and the report are not, so nothing mistakes the unit for a finished one."""
    request = _one_deck(tmp_path, "* block\n", timeout_s=600)
    path = write_request(tmp_path, request)
    outdir = tmp_path / "out"
    runner = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "sim",
            str(path),
            "--backend",
            "local",
            "--format",
            "json",
            "--outdir",
            str(outdir),
        ],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    unit_dir = outdir / "u0"
    try:
        deadline = time.monotonic() + 60
        while not (flushed := _CUT.items() <= _tree(unit_dir).items()):
            assert runner.poll() is None, runner.communicate()
            assert time.monotonic() < deadline, _tree(unit_dir)
            time.sleep(0.05)
        # Both observed on disk while the engine is still running.
        assert flushed and runner.poll() is None
        os.killpg(runner.pid, signal.SIGKILL)
        runner.wait(timeout=30)
    finally:
        if runner.poll() is None:
            os.killpg(runner.pid, signal.SIGKILL)

    assert (unit_dir / _STDOUT_NAME).read_bytes() == _STDOUT
    assert (unit_dir / _STDERR_NAME).read_bytes() == _STDERR
    assert not (unit_dir / "unit.json").exists()
    assert not (unit_dir / "exited").exists()


# --------------------------------------------------------------------------- #
# The client: what an upload of a cut-off unit is worth
# --------------------------------------------------------------------------- #


def _unlink(*names: str):
    def damage(unit_dir: Path):
        for name in names:
            (unit_dir / name).unlink()

    return damage


def _rewrite(name: str, payload: bytes):
    def damage(unit_dir: Path):
        (unit_dir / name).write_bytes(payload)

    return damage


_RECORD_AND_OUTPUT = ("unit.json", "out/measure.raw")

#: The worker's own whole streams, unverified by any record.
_WHOLE = {_STDOUT_NAME: _BANNER, _STDERR_NAME: b""}
#: A transcript cut mid-run, on both streams.
_CUT = {_STDOUT_NAME: _STDOUT, _STDERR_NAME: _STDERR}
#: The same transcript, the upload having lost one stream.
_ONE = {_STDOUT_NAME: _STDOUT}

#: What a kill leaves per deck: ``cut`` mid-transcript on both streams,
#: ``one`` with a single stream, ``gone`` never started (no directory),
#: ``bad`` with its record truncated by the kill and its streams whole.
_MIXED = {
    "cut": [
        _unlink(*_RECORD_AND_OUTPUT),
        *[_rewrite(name, payload) for name, payload in _CUT.items()],
    ],
    "one": [
        _unlink(*_RECORD_AND_OUTPUT, _STDERR_NAME),
        _rewrite(_STDOUT_NAME, _STDOUT),
    ],
    "gone": [shutil.rmtree],
    "bad": [_rewrite("unit.json", b"{")],
}
_IDS = ["done", "cut", "one", "gone", "bad"]


class _ReclaimedFleet(_KilledFleet):
    """A job the harness saw Spot-reclaimed: the client gives up on it while
    it is still ``interrupted`` (issue #2992), and its upload holds whatever
    the worker had written by then."""

    def poll(self, config, job_id, **kwargs):
        raise sb.BatchJobInterrupted(
            f"job {job_id} stayed 'interrupted' (Spot reclaimed) for 1811s",
            interrupted_s=1811.0,
        )


class _LostUploadFleet(_ReclaimedFleet):
    def collect(self, config, job_id, local_dir, **kwargs):
        raise sb.BatchError("s3 collect failed")


def _assert_fallback(unit: dict, outdir: Path, code: str, streams: dict[str, bytes]):
    """The unit is the job's failure over a cut transcript: the unrun shape
    -- no verdict, duration or exit code of its own, no declared output --
    with exactly ``streams`` (name -> bytes) installed under ``outdir``,
    byte-exact, each flagged partial and named in the diagnostic."""
    assert (unit["status"], unit["duration_s"], unit["exit_code"]) == (
        "error",
        None,
        None,
    )
    assert (unit["outputs"], unit["missing_outputs"]) == ([], ["out/measure.raw"])
    message = unit["diagnostics"][0]["message"]
    assert unit["diagnostics"][0]["code"] == code
    assert (unit.get("stdout_partial"), unit.get("stderr_partial")) == (
        True if _STDOUT_NAME in streams else None,
        True if _STDERR_NAME in streams else None,
    )
    assert _tree(outdir / unit["id"]) == streams
    note = (
        f"partial streams recovered from the job's uploaded output: "
        f"{', '.join(streams)} -- completion was not verified for this "
        "collection, so a stream may be incomplete; not a completed result"
    )
    if streams:
        assert message.endswith(f"({note})")
    else:
        assert "partial streams recovered" not in message


@pytest.mark.parametrize(
    ("status", "code", "recorded"),
    [(_TIMED_OUT, _FALLBACK, ["done"]), (_FAILED, "batch_job_failed", [])],
    ids=["ceiling-kill", "failed"],
)
def test_each_cut_transcript_comes_back_flagged_partial(
    tmp_path, monkeypatch, status, code, recorded
):
    """A job with no usable report: the decks whose record verifies (a
    ceiling kill only) are reported from it; every other deck keeps the
    job's failure over whatever streams the upload holds of it, each
    flagged partial and byte-exact, and nothing else of its tree is
    installed."""
    _install(monkeypatch, _KilledFleet(_MIXED, status=status))
    outdir = tmp_path / "out"
    _collected_trees(outdir, _IDS)  # an earlier run's trees

    report = _run(tmp_path, _request(tmp_path, _IDS))

    units = {unit["id"]: unit for unit in report["units"]}
    assert list(units) == _IDS
    assert (report["status"], report["passed"], report["errored"]) == (
        "error",
        len(recorded),
        5 - len(recorded),
    )
    if recorded:
        assert (units["done"]["status"], "stdout_partial" in units["done"]) == (
            "pass",
            False,
        )
        assert (outdir / units["done"]["stdout"]).read_bytes() == _BANNER
    else:
        _assert_fallback(units["done"], outdir, code, _WHOLE)
    _assert_fallback(units["cut"], outdir, code, _CUT)
    _assert_fallback(units["one"], outdir, code, _ONE)
    _assert_fallback(units["gone"], outdir, code, {})
    _assert_fallback(units["bad"], outdir, code, _WHOLE)
    recovery = report["environment"]["remote"][_RECOVERY]
    assert recovery["recovered_ids"] == recorded
    assert recovery["unrecovered_ids"] == [i for i in _IDS if i not in recorded]
    assert recovery["partial_streams"] == {
        **({} if recorded else {"done": [_STDOUT_NAME, _STDERR_NAME]}),
        "cut": [_STDOUT_NAME, _STDERR_NAME],
        "one": [_STDOUT_NAME],
        "bad": [_STDOUT_NAME, _STDERR_NAME],
    }
    assert "cut (stdout.bin, stderr.bin), one (stdout.bin)" in recovery["message"]
    assert not (outdir / "stray").exists()


def test_a_spot_reclaim_brings_back_each_transcript_as_partial_evidence(
    tmp_path, monkeypatch
):
    """``--attach`` to a job that stayed ``interrupted`` past its grace -- and
    a blocking run, the same way: one best-effort download, whose streams
    are installed and flagged partial on every unit that left some. No
    completion record is consulted -- the finished deck is not reported as
    passed, because the fleet may relaunch the job -- and the report keeps
    its code, state and grace measurement."""
    fleet = _ReclaimedFleet(_MIXED)
    calls = test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    request = _request(tmp_path, _IDS)
    outdir = tmp_path / "out"
    _collected_trees(outdir, _IDS)
    _assert_reclaim(_run(tmp_path, request), outdir)  # a blocking run, the same
    submitted = _run(tmp_path, request, submit_only=True)
    calls.clear()

    attached = _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    _assert_reclaim(attached, outdir)
    assert not (outdir / "stray").exists()


def _assert_reclaim(report: dict, outdir: Path) -> None:
    """The report of a reclaimed job, blocking or attached: every unit the
    ``batch_job_interrupted`` fallback over the streams it left."""
    units = {unit["id"]: unit for unit in report["units"]}
    assert (report["status"], report["passed"], report["errored"]) == ("error", 0, 5)
    expected = {"done": _WHOLE, "cut": _CUT, "one": _ONE, "bad": _WHOLE}
    for unit_id, streams in expected.items():
        _assert_fallback(units[unit_id], outdir, "batch_job_interrupted", streams)
        assert (
            "stayed 'interrupted' (Spot reclaimed)"
            in (units[unit_id]["diagnostics"][0]["message"])
        )
    _assert_fallback(units["gone"], outdir, "batch_job_interrupted", {})
    remote = report["environment"]["remote"]
    assert (remote["state"], remote["interrupted_s"]) == ("interrupted", 1811.0)
    recovery = remote[_RECOVERY]
    assert (recovery["code"], recovery["recovered_ids"]) == (
        "batch_job_interrupted",
        [],
    )
    assert sorted(recovery["partial_streams"]) == ["bad", "cut", "done", "one"]
    assert (
        "stayed 'interrupted': completion records are read only for a job "
        "killed at its ceiling" in recovery["message"]
    )
    assert "valid completion record" not in recovery["message"]


def test_an_interrupted_job_whose_upload_cannot_be_read_keeps_the_fallback(
    tmp_path, monkeypatch
):
    """No upload, no evidence: the fallback report exactly as before, every
    unit directory cleared, the download failure noted, no partial marker."""
    _install(monkeypatch, _LostUploadFleet(_MIXED))
    outdir = tmp_path / "out"
    _collected_trees(outdir, _IDS)

    report = _run(tmp_path, _request(tmp_path, _IDS))

    assert not any((outdir / unit_id).exists() for unit_id in _IDS)
    assert _RECOVERY not in report["environment"]["remote"]
    for unit in report["units"]:
        assert unit["diagnostics"][0]["code"] == "batch_job_interrupted"
        assert unit["diagnostics"][0]["message"].endswith(
            "[output recovery: s3 collect failed]"
        )
        assert "stdout_partial" not in unit and "stderr_partial" not in unit


class _InterruptedDownloadFleet(_ReclaimedFleet):
    def collect(self, config, job_id, local_dir, **kwargs):
        raise sb.BatchClientInterrupted("interrupted", job_id=job_id, signum=2)


def test_a_client_interrupt_during_the_snapshot_download_propagates(
    tmp_path, monkeypatch
):
    """Ctrl-C while the reclaimed job's outputs download is the client's own
    interrupt, not a failed recovery: it propagates, and -- the download's
    report never having been checked -- the unit trees are left as they
    were, as on a ``done`` job's download."""
    _install(monkeypatch, _InterruptedDownloadFleet(_MIXED))
    outdir = tmp_path / "out"
    _collected_trees(outdir, _IDS)
    before = _tree(outdir)

    with pytest.raises(SimError) as err:
        _run(tmp_path, _request(tmp_path, _IDS))

    assert err.value.code == sb.BATCH_INTERRUPTED_CODE
    assert _tree(outdir) == before


def test_a_running_job_past_the_poll_budget_collects_nothing(tmp_path, monkeypatch):
    """Only the interrupted job is downloaded: a poll budget that expires on
    a job still ``running`` keeps today's report -- nothing collected, no
    stream recovered, the stale trees cleared."""
    calls = test_sim_decks.TestBatchAsync.install(monkeypatch, _KilledFleet(_MIXED))
    outdir = tmp_path / "out"
    _collected_trees(outdir, _IDS)

    def expired(config, job_id, **kwargs):
        raise sb.BatchPollTimeout("no terminal state", last_state="running")

    monkeypatch.setattr(sb, "poll_status", expired)
    report = _run(tmp_path, _request(tmp_path, _IDS))

    assert "collect" not in calls  # only submit and launch; no download
    assert not any((outdir / unit_id).exists() for unit_id in _IDS)
    assert {u["diagnostics"][0]["code"] for u in report["units"]} == {
        "batch_poll_timeout"
    }
    assert all(
        "stdout_partial" not in u and "stderr_partial" not in u for u in report["units"]
    )


def test_resume_reruns_a_unit_whose_streams_alone_came_back(tmp_path, monkeypatch):
    """A partial transcript is not a resume key: the next ``--resume`` runs
    the cut-off deck again (and only it, the other having passed)."""
    _install(monkeypatch, _KilledFleet({"cut": _MIXED["cut"]}))
    request = _request(tmp_path, ["done", "cut"])
    _run(tmp_path, request)
    assert (tmp_path / "out" / "cut" / _STDOUT_NAME).read_bytes() == _STDOUT
    finished = _MultiFleet({"state": "done", "exit_code": "0"})
    _install(monkeypatch, finished)

    report = _run(tmp_path, request, resume=True)

    assert [_staged_ids(spec) for spec in finished.specs.values()] == [["cut"]]
    assert [u["resumed"] for u in report["units"]] == [True, False]
    assert (tmp_path / "out" / "cut" / _STDOUT_NAME).read_bytes() == _BANNER
    assert "stdout_partial" not in report["units"][1]
