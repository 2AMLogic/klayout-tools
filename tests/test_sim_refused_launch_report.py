"""Report destinations and error envelopes for single-request simulations the
batch backend ends in an error."""

from __future__ import annotations

import gzip
import json
import threading

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import output_lock, sim_batch
from klayout_tools.cli import main, sim_report_out
from klayout_tools.sim_batch_contract import BatchError
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_report_destination import enable_error_report
from test_output_lock import _assert_locked_envelope, _sim_request, _snapshot
from test_output_lock import _lock_registry as _lock_registry
from test_output_lock import holder_factory as holder_factory
from test_output_lock import stub_ngspice as stub_ngspice
from test_sim_batch import (
    _SET_MEASUREMENT,
    _VCPU_REFUSAL,
    _batch_request,
    _FakeRunner,
    _image,
    _install_fake_batch_transport,
    _launches,
    _write_body,
    _write_request,
)
from test_sim_batch_attach_recovery_gate import _interrupted_submit, _never_launched
from test_sim_batch_attach_runner_gate import SKEWED, _publish
from test_sim_batch_launch_retry import _RESERVATION_REFUSAL
from test_sim_batch_launch_timeout import timed_out
from test_sim_batch_resume_attach_map import HOSTS
from test_sim_decks import TestBatchAsync as DeckBatchFixture
from test_sim_decks import write_request
from test_sim_decks_batch_split import _MultiFleet, _request
from test_sim_report_out import _run


def _refuse(monkeypatch, exc, *, ready=True):
    """A sweep that takes its output directory, then raises before producing
    a report."""

    def run(*args, _ownership, **kwargs):
        root = kwargs["artifacts_dir"] or "owned"
        _ownership.enter_context(output_lock.hold_output_dir(root))
        if ready:
            enable_error_report()
        raise exc

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", run)


def _no_capacity(message):
    """The batch backend's refusal, wrapped as ``run_sim`` raises it."""
    exc = SimError(message, code="batch_no_capacity")
    exc.__cause__ = BatchError(message, code="batch_no_capacity")
    return exc


def test_refused_launch_saves_error_envelope_byte_identical_to_stderr(
    tmp_path, capsys, monkeypatch
):
    _refuse(monkeypatch, _no_capacity("batch backend failed: no capacity"))
    code, out = _run(tmp_path, capsys, "--report-out", str(tmp_path / "r.json"))
    assert code == 1
    assert out.out == ""
    assert (tmp_path / "r.json").read_bytes() == out.err.encode()
    assert out.err.endswith("}\n")
    error = json.loads(out.err)["error"]
    assert error["command"] == "sim"
    assert error["message"] == "batch backend failed: no capacity"
    assert error["code"] == "batch_no_capacity"


def test_refused_launch_saves_gzip_error_envelope(tmp_path, capsys, monkeypatch):
    _refuse(monkeypatch, _no_capacity("no capacity"))
    code, out = _run(tmp_path, capsys, "--report-out", str(tmp_path / "r.json.gz"))
    assert code == 1
    assert gzip.decompress((tmp_path / "r.json.gz").read_bytes()) == out.err.encode()


@pytest.mark.parametrize(
    ("options", "written"),
    [
        (["-o", "deep/nested"], "deep/nested/report.json"),
        (["-o", "run", "--report-out", "run/report.json"], "run/report.json"),
        (["-o", "run", "--report-out", "elsewhere.json"], "elsewhere.json"),
        (["--report-out", "r.json"], "r.json"),
        ([], None),
    ],
    ids=[
        "outdir",
        "explicit-in-outdir",
        "explicit-outside-outdir",
        "explicit-alone",
        "neither",
    ],
)
def test_refused_launch_saves_to_the_completed_run_destinations(
    tmp_path, capsys, monkeypatch, options, written
):
    """``-o`` alone writes ``<outdir>/report.json`` into a created directory;
    ``--report-out`` writes only its own file, creating a missing ``-o`` it
    sits directly inside; neither writes nothing."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "req.json").write_text("{}")
    _refuse(monkeypatch, _no_capacity("no capacity"))
    code = main(["sim", "req.json", "--format", "json", *options])
    document = capsys.readouterr().err
    assert code == 1
    files = {
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
    }
    assert files == {"req.json"} | ({written} if written else set())
    if written:
        assert (tmp_path / written).read_text() == document


def test_refused_launch_saves_json_envelope_under_text_format(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    request = "deck\tlist.json"
    (tmp_path / request).write_text("{}")
    message = f"no capacity for {request}"
    _refuse(monkeypatch, _no_capacity(message))
    path = tmp_path / "r.json"
    assert main(["sim", request, "--report-out", str(path), "--format", "text"]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == "klt sim: no capacity for deck\\tlist.json\n"
    error = json.loads(path.read_text())["error"]
    assert error["code"] == "batch_no_capacity"
    assert error["message"] == message


def test_refused_launch_keeps_its_error_when_the_save_fails(
    tmp_path, capsys, monkeypatch
):
    """The refusal keeps its code and message, and the destination that could
    not be written is named after it with the reason."""
    bad = tmp_path / "missing-dir" / "r.json"
    _refuse(monkeypatch, _no_capacity("no capacity"))
    code, out = _run(tmp_path, capsys, "--report-out", str(bad))
    assert code == 1
    assert out.out == ""
    error = json.loads(out.err)["error"]
    assert error["code"] == "batch_no_capacity"
    assert error["message"].startswith(
        f"no capacity; could not write report to '{bad}': "
    )
    assert "No such file or directory" in error["message"]
    assert not bad.parent.exists()


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_failed_save_leaves_the_previous_report_and_says_so(
    tmp_path, capsys, monkeypatch, fmt
):
    previous = tmp_path / "out" / "report.json"
    previous.parent.mkdir()
    previous.write_text('{"status": "pass"}')

    def deny(report, path, **kwargs):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(sim_report_out, "write_json_file", deny)
    _refuse(monkeypatch, _no_capacity("no capacity"))
    code, out = _run(tmp_path, capsys, "-o", str(previous.parent), "--format", fmt)
    assert code == 1
    assert out.out == ""
    assert f"no capacity; could not write report to '{previous}': " in out.err
    assert "Permission denied" in out.err
    assert previous.read_text() == '{"status": "pass"}'


@pytest.mark.parametrize("report_out", ["evidence.json/", "evidence.json/."])
def test_a_refusal_keeps_a_file_the_report_path_cannot_name(
    tmp_path, capsys, monkeypatch, report_out
):
    evidence = tmp_path / "evidence.json"
    evidence.write_bytes(b"evidence")
    _refuse(monkeypatch, _no_capacity("no capacity"))
    path = f"{tmp_path}/{report_out}"
    code, out = _run(tmp_path, capsys, "--report-out", path)
    assert code == 1
    error = json.loads(out.err)["error"]
    assert error["code"] == "batch_no_capacity"
    assert f"no capacity; could not write report to '{path}': " in error["message"]
    assert evidence.read_bytes() == b"evidence"


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_a_preflight_error_writes_no_report(tmp_path, capsys, monkeypatch, fmt):
    """Owning the directory does not make a preflight error eligible."""
    outdir = tmp_path / "run"
    outdir.mkdir()
    (outdir / "report.json").write_text("previous report")
    (outdir / "summary.json").write_text("previous summary")
    _refuse(monkeypatch, SimError("netlist 'tb.spice' not found"), ready=False)
    code, out = _run(
        tmp_path,
        capsys,
        "-o",
        str(outdir),
        "--report-out",
        str(outdir / "summary.json"),
        "--format",
        fmt,
    )
    assert code == 1
    assert out.out == ""
    assert "netlist 'tb.spice' not found" in out.err
    assert (outdir / "report.json").read_text() == "previous report"
    assert (outdir / "summary.json").read_text() == "previous summary"


def test_an_error_before_preflight_writes_no_report(tmp_path, capsys, monkeypatch):
    def run(*args, **kwargs):
        raise _no_capacity("no capacity")

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", run)
    outdir = tmp_path / "run"
    code, _out = _run(tmp_path, capsys, "-o", str(outdir))
    assert code == 1
    assert not outdir.exists()


_TERMINAL_LAUNCHES = {
    "batch_no_capacity": fake_completed(stderr=_VCPU_REFUSAL, returncode=1),
    "batch_reservation_unconfirmed": fake_completed(
        stderr=_RESERVATION_REFUSAL, returncode=1
    ),
    "batch_launch_attempts_exhausted": fake_completed(
        stderr="job has used its launch ceiling", returncode=76
    ),
}


def _locked_to_others(directory):
    """True when another thread is refused ``directory``'s output lock."""
    refused = []

    def contend():
        try:
            with output_lock.hold_output_dir(directory):
                pass
        except output_lock.OutputDirLockedError:
            refused.append(True)

    thread = threading.Thread(target=contend)
    thread.start()
    thread.join()
    return bool(refused)


@pytest.mark.skipif(
    output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
)
@pytest.mark.parametrize(
    "mode",
    [(), ("--submit-only",), ("--submit-only", "--max-units-per-job", "1")],
    ids=["blocking", "unsplit-submit", "split-submit"],
)
@pytest.mark.parametrize("error_code", _TERMINAL_LAUNCHES)
def test_a_launch_that_ends_the_run_is_saved_under_the_output_lock(
    tmp_path, monkeypatch, capsys, error_code, mode
):
    """Every launch failure leaves the CLI's document at the destination, and
    another run cannot take the directory until it is written."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    for _ in range(3 if "--max-units-per-job" in mode else 1):
        runner.queue("launch", _TERMINAL_LAUNCHES[error_code])
    request = write_request(tmp_path, _request(tmp_path, count=3))
    outdir = tmp_path / "out"
    write = sim_report_out.write_json_file
    locked = []

    def write_and_probe(report, path, **kwargs):
        locked.append(_locked_to_others(outdir))
        write(report, path, **kwargs)

    monkeypatch.setattr(sim_report_out, "write_json_file", write_and_probe)

    argv = ["sim", str(request), "-o", str(outdir), "--wait-for-capacity", "0"]
    assert main([*argv, "--format", "json", *mode]) == 1
    document = capsys.readouterr().err
    saved = (outdir / "report.json").read_text()
    assert saved == document[document.index("{\n") :]
    assert json.loads(saved)["error"]["code"] == error_code
    assert locked == [True]
    assert not _locked_to_others(outdir)


@pytest.mark.skipif(
    output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
)
def test_a_completed_report_is_written_under_the_output_lock(
    tmp_path, monkeypatch, capsys
):
    outdir = tmp_path / "out"
    locked = []

    def run(*args, _ownership, **kwargs):
        _ownership.enter_context(output_lock.hold_output_dir(outdir))
        return {"dry_run": True, "units": [], "staged_files": [], "warnings": []}

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", run)
    monkeypatch.setattr(
        sim_report_out,
        "write_json_file",
        lambda report, path, **kwargs: locked.append(_locked_to_others(outdir)),
    )
    code, _out = _run(tmp_path, capsys, "--report-out", str(tmp_path / "r.json"))
    assert code == 0
    assert locked == [True]


@pytest.mark.skipif(
    output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
)
@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("report_out", ["out/report.json", "elsewhere.json"])
def test_cli_sim_lock_refusal_saves_no_report_and_leaves_owner_files(
    tmp_path, holder_factory, stub_ngspice, capsys, report_out
):
    """Issue #11288: a run refused the lock owns no directory there, so its
    error envelope is not saved -- the owner's ``report.json`` stands."""
    request = _sim_request(tmp_path, keep_artifacts=True)
    outdir = tmp_path / "out"
    outdir.mkdir()
    owner_report = '{"owner": "another run"}\n'
    (outdir / "report.json").write_text(owner_report)
    before = _snapshot(outdir)
    holder = holder_factory(outdir)

    assert (
        main(
            [
                "sim",
                str(request),
                "-o",
                str(outdir),
                "--report-out",
                str(tmp_path / report_out),
                "--format",
                "json",
            ]
        )
        == 1
    )
    _assert_locked_envelope(capsys, "sim", "json", holder.proc.pid)
    assert stub_ngspice == []
    assert _snapshot(outdir) == before
    assert (outdir / "report.json").read_text() == owner_report
    assert not (tmp_path / "elsewhere.json").exists()


@pytest.mark.skipif(
    output_lock.fcntl is None, reason="output-directory locking needs fcntl.flock"
)
def test_locked_deck_resubmit_preserves_saved_evidence(
    tmp_path, monkeypatch, capsys, holder_factory
):
    calls = DeckBatchFixture.install(monkeypatch, _MultiFleet())
    request = write_request(tmp_path, _request(tmp_path, count=3))
    report = tmp_path / "submission.json"
    args = [
        "sim",
        str(request),
        "--submit-only",
        "--format",
        "json",
        "--max-units-per-job",
        "2",
        "--max-workers",
        "1",
        "--report-out",
        str(report),
    ]
    assert main(args) == 0
    capsys.readouterr()

    shared = tmp_path / ".klt" / "sim"
    shard_map = shared / sim_batch.BATCH_SHARDS_FILENAME
    original_map = shard_map.read_bytes()
    original_report = report.read_bytes()
    call_count = len(calls)
    holder_factory(shared)

    assert main(args) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "outdir_locked"
    assert error["message"].endswith("; wait for it to finish and retry")
    assert shard_map.read_bytes() == original_map
    assert report.read_bytes() == original_report
    assert len(calls) == call_count


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_refused_recovery_launch_on_map_attach_saves_error_envelope(
    tmp_path, capsys, monkeypatch
):
    """The recovery runner gate (#11251) refuses after the run has followed
    recorded jobs, so the refusal replaces the report destination."""
    world, job_id = _interrupted_submit(tmp_path, monkeypatch)
    _never_launched(world, job_id)
    _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))
    launches = _launches(world.runner)
    saved = world.map_path.with_name("report.json")
    saved.write_text("stale")
    argv = ["sim", str(tmp_path / "request.json"), "--backend", "batch"]
    argv += ["--hosts", str(HOSTS), "-o", str(saved.parent)]
    capsys.readouterr()

    assert main([*argv, "--attach", str(world.map_path), "--format", "json"]) == 1

    err = capsys.readouterr().err
    document = err[err.index("{\n") :]
    assert json.loads(document)["error"]["code"] == "batch_runner_version_mismatch"
    assert saved.read_bytes() == document.encode()
    assert _launches(world.runner) == launches


@pytest.mark.parametrize("decks", [False, True], ids=["corner", "deck"])
def test_unconfirmed_launch_saves_job_id_and_recovery_commands(
    tmp_path, capsys, monkeypatch, decks
):
    """The saved report is the only record a caller without stderr has of a
    job that may still start (#10665)."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    for command in ("--apply", "status.json", "status --json"):
        runner.queue(command, timed_out())
    if decks:
        request = _request(tmp_path, count=1)
    else:
        _write_body(tmp_path)
        request = _batch_request(tmp_path, measurements=[_SET_MEASUREMENT])
    path = _write_request(tmp_path, request)
    saved = tmp_path / "out" / "report.json"

    assert main(["sim", str(path), "-o", str(saved.parent), "--format", "json"]) == 1

    err = capsys.readouterr().err
    document = err[err.index("{\n") :]
    error = json.loads(document)["error"]
    (apply,) = runner.argvs_matching("--apply")
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == apply[3]
    assert f"--attach {apply[3]}" in error["message"]
    assert saved.read_bytes() == document.encode()
