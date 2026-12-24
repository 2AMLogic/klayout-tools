"""Rendering a resumed simulation as text must preserve report row boundaries."""

import json

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_checkpoint
from klayout_tools.cli import main
from test_sim_decks import deck_request, run_local
from test_sim_resume_include_closure import _local_request, _write_divider

_LONG_VERSION = "47\x1b\n" + "z" * 1000
_DISPLAY_VERSION = r"47\x1b\n".ljust(297, "z") + "..."


@pytest.fixture
def checkpoint(tmp_path, monkeypatch, bare_name_ngspice_resolution, stub_sim_build):
    _write_divider(tmp_path)
    request = _local_request(tmp_path)
    outdir = tmp_path / "out"
    with monkeypatch.context() as patch:
        _stub_subprocess_run(
            patch, log_text="  Measurements for Transient Analysis\n\nvout = 0.5\n"
        )
        patch.setattr(sim_checkpoint._Checkpoint, "clear", lambda self: None)
        report = sim.run_sim(str(request), artifacts_dir=str(outdir), resume=True)
    assert report["status"] == "pass"
    args = ["sim", str(request), "--backend", "local", "--resume", "-o", str(outdir)]
    return args, outdir / "checkpoint.json"


def test_corner_rows_and_json_on_full_resume(checkpoint, capsys):
    args, path = checkpoint
    saved = json.loads(path.read_text())
    saved["engine_version"] = _LONG_VERSION
    corner = next(iter(saved["completed"].values()))
    corner.update(corner_id="corner\rA", status="pass\tA", runtime_s="1\x7f")
    corner["diagnostics"] = [
        {"severity": "info", "code": "d\x85", "message": "one\ntwo"}
    ]

    for fmt in ("text", "json"):
        path.write_text(json.dumps(saved))
        assert main([*args, "--format", fmt]) == 0
        stdout = capsys.readouterr().out
        on_disk = json.loads((path.parent / "report.json").read_text())
        assert on_disk["environment"]["engine_version"] == _LONG_VERSION
        assert on_disk["environment"]["resume"]["resumed_corners"] == len(
            saved["completed"]
        )
        assert corner in on_disk["corners"]
        if fmt == "json":
            assert json.loads(stdout) == on_disk
            continue

        lines = stdout.split("\n")
        assert [s for s in lines if s.startswith("engine:")] == [
            f"engine: ngspice {_DISPLAY_VERSION}"
        ]
        assert r"corner\rA  [pass\tA]  runtime=1\x7fs" in lines
        assert r"    diagnostic: d\x85 - one\ntwo" in lines
        assert any(r"worst=0.5 @ corner\rA " in line for line in lines)
        assert r"    corner\rA: 0.5" in lines
        assert all(line.isprintable() or not line for line in lines)


@pytest.mark.parametrize(
    ("stored", "shown"),
    [(47, "47"), (["47", "v\t2"], r"['47', 'v\t2']"), ("é" * 300, "é" * 300)],
)
def test_version_display_preserves_short_printable_values(
    checkpoint, capsys, stored, shown
):
    args, path = checkpoint
    saved = json.loads(path.read_text())
    saved["engine_version"] = stored
    path.write_text(json.dumps(saved))

    assert main([*args, "--format", "text"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [s for s in lines if s.startswith("engine:")] == [f"engine: ngspice {shown}"]
    assert any("resume: reused 3 checkpointed corner(s)" in line for line in lines)


def test_deck_list_engine_row_on_full_resume(tmp_path, capsys):
    outdir = tmp_path / "out"
    run_local(tmp_path, deck_request(tmp_path))
    path = outdir / "tt_27c" / "unit.json"
    record = json.loads(path.read_text())
    record["result"]["engine_version"] = _LONG_VERSION
    path.write_text(json.dumps(record))

    args = ["sim", str(tmp_path / "request.json"), "--resume", "-o", str(outdir)]
    assert main([*args, "--format", "text"]) == 0
    lines = capsys.readouterr().out.split("\n")
    assert [s for s in lines if s.startswith("engine:")] == [
        f"engine: ngspice {_DISPLAY_VERSION}"
    ]
    assert "resume: skipped 2 complete unit(s)" in lines
