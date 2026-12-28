"""Input identity and user-facing errors when stats snapshots a layout."""

import errno
import json
import os

import pytest

from klayout_tools import stats
from klayout_tools.cli import main
from test_stats import _make_layout


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_fifo_stamp_ignores_timestamp_changes_but_detects_replacement(tmp_path):
    fifo = tmp_path / "layout.fifo"
    os.mkfifo(fifo)
    original = stats._input_stamp(fifo)

    os.utime(fifo, (1, 1))
    assert stats._input_stamp(fifo) == original

    replacement = tmp_path / "new.fifo"
    os.mkfifo(replacement)
    replacement.replace(fifo)
    assert stats._input_stamp(fifo) != original


def _stats_error(path, capsys):
    assert main(["stats", str(path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "stats"
    return error["message"]


def test_stats_rejects_directory(tmp_path, capsys):
    assert _stats_error(tmp_path, capsys) == f"not a file: {tmp_path}"


def test_stats_decode_error_names_original_file(tmp_path, capsys):
    path = tmp_path / "invalid.gds"
    path.write_bytes(b"invalid layout")
    assert _stats_error(path, capsys).startswith(f"could not read layout '{path}':")


@pytest.mark.parametrize("operation", ["read", "write"])
def test_stats_snapshot_copy_error_names_original_file(
    tmp_path, capsys, monkeypatch, operation
):
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))

    def fail_copy(source, destination):
        if operation == "read":
            raise OSError(errno.EIO, "read failed", source.name)
        raise OSError(errno.ENOSPC, "write failed", destination.name)

    monkeypatch.setattr(stats.shutil, "copyfileobj", fail_copy)
    assert (
        _stats_error(path, capsys)
        == f"could not read layout '{path}': {operation} failed"
    )


def test_stats_rejects_null_content_hash(tmp_path, capsys, monkeypatch):
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    monkeypatch.setattr(
        stats, "build_provenance", lambda **kwargs: {"input": {"content_hash": None}}
    )
    assert _stats_error(path, capsys) == f"could not hash layout: {path}"
