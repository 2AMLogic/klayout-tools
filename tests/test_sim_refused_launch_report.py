"""Report destinations and error envelopes for refused single-request simulations."""

from __future__ import annotations

import gzip
import json

import pytest

from klayout_tools import output_lock
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_output_lock import _assert_locked_envelope, _sim_request, _snapshot
from test_output_lock import _lock_registry as _lock_registry
from test_output_lock import holder_factory as holder_factory
from test_output_lock import stub_ngspice as stub_ngspice
from test_sim_report_out import _run


def _refuse(monkeypatch, exc):
    """A sweep that raises before producing a report."""

    def run(*args, **kwargs):
        raise exc

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", run)


_NO_CAPACITY = dict(code="batch_no_capacity")


def test_refused_launch_saves_error_envelope_byte_identical_to_stderr(
    tmp_path, capsys, monkeypatch
):
    _refuse(monkeypatch, SimError("batch backend failed: no capacity", **_NO_CAPACITY))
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
    _refuse(monkeypatch, SimError("no capacity", **_NO_CAPACITY))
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
    _refuse(monkeypatch, SimError("no capacity", **_NO_CAPACITY))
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
    _refuse(monkeypatch, SimError(message, **_NO_CAPACITY))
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
    """As ``klt pex --envelope-out``: the refusal is what the caller must
    see, and an unwritable destination is not raised in its place."""
    bad = tmp_path / "missing-dir" / "r.json"
    _refuse(monkeypatch, SimError("no capacity", **_NO_CAPACITY))
    code, out = _run(tmp_path, capsys, "--report-out", str(bad))
    assert code == 1
    assert out.out == ""
    assert json.loads(out.err)["error"]["code"] == "batch_no_capacity"
    assert not bad.parent.exists()


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_an_error_that_is_not_a_refused_launch_writes_no_report(
    tmp_path, capsys, monkeypatch, fmt
):
    """A run refused before it started owns no destination: a bad request
    creates no ``-o`` and overwrites no ``--report-out``."""
    outdir = tmp_path / "run"
    outdir.mkdir()
    (outdir / "report.json").write_text("previous report")
    (outdir / "summary.json").write_text("previous summary")
    _refuse(monkeypatch, SimError("netlist 'tb.spice' not found"))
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
