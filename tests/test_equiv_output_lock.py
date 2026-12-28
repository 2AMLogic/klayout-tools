"""The CLI reports lock failures before writing proof artifacts."""

import json
import sys

import pytest

from klayout_tools import equiv_artifacts, output_lock
from klayout_tools.cli import main
from test_output_lock import Holder


@pytest.fixture(params=[False, True], ids=["run", "rerun"])
def equiv_args(request, tmp_path, monkeypatch):
    monkeypatch.setattr(equiv_artifacts, "LOCK_WAIT_S", 0)
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(tmp_path / "locks"))
    (tmp_path / "top.v").write_text("module top; endmodule\n", encoding="utf-8")
    side = {"top": "top", "sources": ["top.v"]}
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"gold": side, "gate": side, "yosys_binary": sys.executable}),
        encoding="utf-8",
    )
    args = ["equiv", str(request_path), "--format", "json"]
    if request.param:
        report = tmp_path / "report.json"
        report.write_text("{}", encoding="utf-8")
        args.extend(["--check", str(report), "--rerun"])
    return args


@pytest.mark.skipif(output_lock.fcntl is None, reason="requires fcntl.flock")
def test_contended_output_directory_reports_owner(equiv_args, tmp_path, capsys):
    directory = tmp_path / ".klt" / "equiv"
    holder = Holder(directory)
    try:
        assert main(equiv_args) == 1
    finally:
        holder.release()

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "equiv"
    assert error["code"] == "outdir_locked"
    assert error["owner_pid"] == holder.proc.pid
    assert error["owner_acquired_at"]
    assert error["locked_directory"] == output_lock.canonical_dir(directory)
    assert error["relation"] == "same"
    assert not directory.exists()


def test_unavailable_lock_reports_its_own_code(
    equiv_args, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(output_lock, "fcntl", None)
    assert main(equiv_args) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "equiv"
    assert error["code"] == "outdir_lock_unavailable"
    assert "flock" in error["message"]
    assert "owner_pid" not in error
    assert not (tmp_path / ".klt" / "equiv").exists()
