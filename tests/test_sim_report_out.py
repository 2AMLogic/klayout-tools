"""``klt sim --report-out`` (issue #2975): file copy of the report envelope."""

from __future__ import annotations

import gzip
import json
import os

import pytest

from klayout_tools.cli import main, output
from klayout_tools.sim_batch import BatchJobInterrupted
from klayout_tools.sim_errors import SimError
from klayout_tools.yield_analysis import _read_samples
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    write_request,
    write_stub_engine,
)


def _report(n=4):
    return {
        "schema_version": 1,
        "netlist": "tb.spice",
        "status": "pass",
        "environment": {"monte_carlo": {"n": n, "seed": 1000}},
        "measurements": [
            {"name": "vref", "unit": "V", "limits": {"min": 0.5, "max": 3.5}}
        ],
        "corners": [
            {
                "corner_id": f"tt/1.800V/27C/mc{i}",
                "status": "pass",
                "measurements": [{"name": "vref", "value": 1.0 + i, "unit": "V"}],
                "monte_carlo": {"sample_index": i, "seed": 1000 + i},
            }
            for i in range(n)
        ],
    }


@pytest.fixture
def fake_sim(monkeypatch):
    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", lambda *a, **k: _report())


def _run(tmp_path, capsys, *extra):
    request = tmp_path / "req.json"
    request.write_text("{}")
    code = main(["sim", str(request), "--format", "json", *extra])
    return code, capsys.readouterr()


def test_gz_report_is_byte_identical_to_stdout_and_deterministic(
    tmp_path, capsys, fake_sim
):
    a, b = tmp_path / "a.json.gz", tmp_path / "b.json.gz"
    code, out = _run(tmp_path, capsys, "--report-out", str(a))
    assert code == 0
    assert gzip.decompress(a.read_bytes()).decode() == out.out
    _run(tmp_path, capsys, "--report-out", str(b))
    assert a.read_bytes() == b.read_bytes()


def test_plain_and_suffixless_paths_write_uncompressed_json(tmp_path, capsys, fake_sim):
    for name in ("r.json", "r"):
        path = tmp_path / name
        code, out = _run(tmp_path, capsys, "--report-out", str(path))
        assert code == 0
        assert path.read_text() == out.out


def test_unwritable_path_is_an_error_envelope(tmp_path, capsys, fake_sim):
    bad = tmp_path / "missing-dir" / "r.json.gz"
    code, out = _run(tmp_path, capsys, "--report-out", str(bad))
    assert code == 1
    assert out.out == ""
    assert json.loads(out.err)["error"]["command"] == "sim"


@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
@pytest.mark.parametrize("existing", [False, True])
def test_report_serialization_failure_preserves_destination(
    tmp_path, monkeypatch, suffix, existing
):
    path = tmp_path / ("report" + suffix)
    previous = b"previous report"
    if existing:
        path.write_bytes(previous)

    def fail_partway(payload, stream, **kwargs):
        stream.write('{"partial":')
        stream.flush()
        assert (path.read_bytes() if path.exists() else None) == (
            previous if existing else None
        )
        raise OSError("interrupted write")

    monkeypatch.setattr(output.json, "dump", fail_partway)
    with pytest.raises(OSError, match="interrupted write"):
        output.write_json_file(_report(), str(path))
    assert (path.read_bytes() if path.exists() else None) == (
        previous if existing else None
    )
    assert not list(tmp_path.glob(".klt-*.tmp"))


def test_atomic_write_follows_report_symlink_and_preserves_permissions(tmp_path):
    target, link = tmp_path / "actual", tmp_path / "linked.json.gz"
    target.touch(mode=0o600)
    link.symlink_to(target.name)
    output.write_json_file(_report(), str(link))
    assert link.is_symlink()
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(gzip.decompress(target.read_bytes())) == _report()


def test_atomic_write_respects_read_only_report(tmp_path):
    path = tmp_path / "protected.json"
    path.write_bytes(b"protected")
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this account can write a read-only file")
        with pytest.raises(PermissionError):
            output.write_json_file(_report(), str(path))
        assert path.read_bytes() == b"protected"
    finally:
        path.chmod(0o600)


def test_yield_reads_gz_report_identically(tmp_path):
    from klayout_tools.cli.output import write_json_file

    plain, gz = tmp_path / "r.json", tmp_path / "r.json.gz"
    write_json_file(_report(), str(plain))
    write_json_file(_report(), str(gz))
    assert _read_samples(str(gz)) == _read_samples(str(plain))


def test_batch_report_with_remote_environment_is_written_verbatim(
    tmp_path, capsys, monkeypatch
):
    """Issue #3057: a batch report (``environment.remote``) lands in the file."""
    report = _report()
    report["environment"]["remote"] = {"backend": "batch", "job_id": "job-123"}
    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", lambda *a, **k: report)
    path = tmp_path / "nested" / "r.json"
    path.parent.mkdir()
    code, out = _run(tmp_path, capsys, "--backend", "batch", "--report-out", str(path))
    assert code == 0
    assert path.read_text() == out.out
    assert json.loads(path.read_text())["environment"]["remote"]["job_id"] == "job-123"


# --- Issue #5776: an explicit `-o` without `--report-out` also receives
# `<dir>/report.json`, the same filename `--batch-set` members get, so a
# completed run can no longer exit 0 leaving its evidence only on stdout.


def _completed_report():
    """``_report()`` plus the summary fields the text renderer prints."""
    report = _report()
    report["corner_count"] = 4
    report["passed"] = 4
    report["failed"] = 0
    report["errored"] = 0
    report["inconclusive"] = 0
    report["environment"]["engine"] = "ngspice"
    report["environment"]["engine_version"] = "44"
    report["environment"]["models_lib"] = {"path": "sky130.lib.spice", "scope": "repo"}
    report["netlist"] = {"path": "tb.spice", "scope": "repo"}
    for corner in report["corners"]:
        corner["runtime_s"] = 0.1
        corner["diagnostics"] = []
    for m in report["measurements"]:
        m["status"] = "pass"
        m["worst_case"] = None
    return report


def test_outdir_writes_implicit_report_json(tmp_path, capsys, fake_sim):
    outdir = tmp_path / "o"
    outdir.mkdir()
    code, _ = _run(tmp_path, capsys, "-o", str(outdir))
    assert code == 0
    assert json.loads((outdir / "report.json").read_text())["status"] == "pass"


def test_implicit_report_is_created_with_a_missing_outdir(tmp_path, capsys, fake_sim):
    outdir = tmp_path / "deep" / "nested"
    code, _ = _run(tmp_path, capsys, "-o", str(outdir))
    assert code == 0
    assert (outdir / "report.json").exists()


def test_implicit_report_matches_json_stdout(tmp_path, capsys, fake_sim):
    outdir = tmp_path / "o"
    code, out = _run(tmp_path, capsys, "-o", str(outdir))
    assert code == 0
    assert (outdir / "report.json").read_text() == out.out


def test_implicit_report_written_with_text_format(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(
        "klayout_tools.cli.sim_cmd.run_sim", lambda *a, **k: _completed_report()
    )
    outdir = tmp_path / "o"
    code, out = _run(tmp_path, capsys, "-o", str(outdir), "--format", "text")
    assert code == 0
    assert json.loads((outdir / "report.json").read_text())["status"] == "pass"
    with pytest.raises(json.JSONDecodeError):
        json.loads(out.out)


def test_explicit_report_out_wins_no_implicit_copy(tmp_path, capsys, fake_sim):
    outdir = tmp_path / "o"
    outdir.mkdir()
    rep = tmp_path / "elsewhere.json"
    code, out = _run(tmp_path, capsys, "-o", str(outdir), "--report-out", str(rep))
    assert code == 0
    assert rep.read_text() == out.out
    assert not (outdir / "report.json").exists()


def test_no_outdir_no_report_out_writes_nothing(tmp_path, capsys, fake_sim):
    code, out = _run(tmp_path, capsys)
    assert code == 0
    assert out.out
    assert not (tmp_path / "report.json").exists()


def test_unwritable_outdir_is_an_error_envelope(tmp_path, capsys, fake_sim):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    code, out = _run(tmp_path, capsys, "-o", str(blocker))
    assert code == 1
    assert out.out == ""
    assert json.loads(out.err)["error"]["command"] == "sim"
    assert not (blocker / "report.json").exists()


def test_dry_run_writes_no_implicit_report(tmp_path, capsys, monkeypatch):
    report = _completed_report()
    report["dry_run"] = True
    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", lambda *a, **k: report)
    outdir = tmp_path / "o"
    code, _ = _run(tmp_path, capsys, "--dry-run", "-o", str(outdir))
    assert code == 0
    assert not outdir.exists()


def test_submit_only_writes_no_implicit_report(tmp_path, capsys, monkeypatch):
    report = _report()
    report["status"] = "submitted"
    report["job_id"] = "job-1"
    report["job_uri"] = "s3://bucket/jobs/job-1"
    report["launched_at"] = "2026-11-17T00:00:00Z"
    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", lambda *a, **k: report)
    outdir = tmp_path / "o"
    code, _ = _run(tmp_path, capsys, "--submit-only", "-o", str(outdir))
    assert code == 0
    assert not outdir.exists()


def test_attach_collect_partial_writes_implicit_report(tmp_path, capsys, fake_sim):
    """The `--attach --collect-partial` path shares `_run_sweep`'s write site."""
    outdir = tmp_path / "o"
    code, out = _run(
        tmp_path,
        capsys,
        "--attach",
        "shards.json",
        "--collect-partial",
        "-o",
        str(outdir),
    )
    assert code == 0
    assert (outdir / "report.json").read_text() == out.out


# --- Issue #8908: an explicit `--report-out` directly inside a new `-o`
# directory gets the same directory creation the implicit `<dir>/report.json`
# does, so a completed (failed) run's envelope is saved where the caller asked
# instead of being lost behind a write error.


def _interrupted_cli_run(tmp_path, monkeypatch, capsys, report_out):
    """The issue #8908 command against a fake fleet: one unsharded four-deck
    job whose worker stays interrupted, with both output options given."""
    write_stub_engine(tmp_path)
    write_request(
        tmp_path,
        batch_deck_request(
            tmp_path,
            decks=[
                {"id": f"u{i}", "deck": "deck.spice", "timeout_s": 30} for i in range(4)
            ],
        ),
    )
    fleet = install_fake_batch(monkeypatch, _FakeFleet({}))

    def interrupted(config, job_id, **kwargs):
        raise BatchJobInterrupted("job stayed interrupted", interrupted_s=1.0)

    monkeypatch.setattr("klayout_tools.sim_batch.poll_status", interrupted)
    monkeypatch.chdir(tmp_path)
    code = main(
        [
            "sim",
            "request.json",
            "--backend",
            "batch",
            "--wait-for-capacity",
            "600",
            "--max-units-per-job",
            "4",
            "--format",
            "json",
            "-o",
            "run",
            "--report-out",
            report_out,
        ]
    )
    return code, capsys.readouterr(), fleet


def test_interrupted_job_report_is_saved_into_a_new_outdir(
    tmp_path, monkeypatch, capsys
):
    outdir = tmp_path / "run"
    code, out, fleet = _interrupted_cli_run(
        tmp_path, monkeypatch, capsys, "run/report.json"
    )
    assert code == 4
    (job_id,) = fleet.specs
    worker = next(
        json.loads(item.content) for item in fleet.spec.inputs if item.content
    )
    assert [deck["id"] for deck in worker["decks"]] == [f"u{i}" for i in range(4)]
    saved = (outdir / "report.json").read_text()
    assert saved == out.out
    report = json.loads(saved)
    assert report["status"] == "error"
    remote = report["environment"]["remote"]
    assert remote["job_id"] == job_id
    assert remote["state"] == "interrupted"
    assert [(u["id"], u["diagnostics"][0]["code"]) for u in report["units"]] == [
        (f"u{i}", "batch_job_interrupted") for i in range(4)
    ]


@pytest.mark.parametrize(
    ("outdir_form", "report_form"),
    [
        ("./run", "run/summary.json"),
        ("run", "{abs}/summary.json"),
        ("{abs}", "{abs}/summary.json"),
    ],
    ids=["relative", "mixed", "absolute"],
)
def test_explicit_report_in_new_outdir_wins_no_implicit_copy(
    tmp_path, capsys, fake_sim, monkeypatch, outdir_form, report_form
):
    """``-o`` and ``--report-out`` may spell the same directory differently."""
    monkeypatch.chdir(tmp_path)
    outdir = tmp_path / "run"
    code, out = _run(
        tmp_path,
        capsys,
        "-o",
        outdir_form.format(abs=outdir),
        "--report-out",
        report_form.format(abs=outdir),
    )
    assert code == 0
    assert (outdir / "summary.json").read_text() == out.out
    assert not (outdir / "report.json").exists()


@pytest.mark.parametrize(
    "report_out", ["elsewhere/r.json", "run-other/r.json", "run/sub/r.json"]
)
def test_explicit_report_with_unrelated_missing_parent_is_still_an_error(
    tmp_path, capsys, fake_sim, monkeypatch, report_out
):
    monkeypatch.chdir(tmp_path)
    outdir = tmp_path / "run"
    code, out = _run(tmp_path, capsys, "-o", "run", "--report-out", report_out)
    assert code == 1
    assert out.out == ""
    assert "could not write report" in json.loads(out.err)["error"]["message"]
    assert not (tmp_path / report_out).parent.exists()
    assert not outdir.exists()


# --- Issue #11288: a launch the fleet refused saves its error envelope where
# a completed run's report goes, byte-identical to the JSON document on stderr;
# exit 1 and both streams are unchanged. Any other error refused the run
# before it started and creates nothing, as before.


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
    _refuse(monkeypatch, SimError("no capacity", **_NO_CAPACITY))
    path = tmp_path / "r.json"
    code, out = _run(tmp_path, capsys, "--report-out", str(path), "--format", "text")
    assert code == 1
    assert out.out == ""
    assert out.err == "klt sim: no capacity\n"
    assert json.loads(path.read_text())["error"]["code"] == "batch_no_capacity"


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
