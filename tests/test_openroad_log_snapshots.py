"""First publication of retained OpenROAD invocation records."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from klayout_tools import _openroad_logs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def live_logs(tmp_path):
    logs = _openroad_logs._LiveLogs(
        str(tmp_path / "stage.tcl"),
        str(tmp_path / "metrics.json"),
        invocation_id="snapshot-test",
        script_hash=None,
    )
    yield logs
    for handle in logs.handles.values():
        handle.close()


def test_first_snapshot_is_absent_or_complete_while_published(live_logs, monkeypatch):
    """A reader racing the first publication of ``invocation.json`` never sees
    a partial file (issue #8565). Events pause the writer between "temp file
    written" and "published" and again right after publication, without any
    sleep. An exclusive open of the destination itself is paused too, since
    that is what exposed it empty."""
    directory = Path(live_logs.directory)
    target = directory / "invocation.json"
    tmp = directory / "invocation.json.tmp"
    real_open, real_link = Path.open, os.link
    paused, go_on, published, go_back = (threading.Event() for _ in range(4))

    def pausing_open(path, *args, **kwargs):
        handle = real_open(path, *args, **kwargs)
        if path.name == target.name and args == ("xb",):
            paused.set()
            go_on.wait(10)
        return handle

    def pausing_link(src, dst, *args, **kwargs):
        paused.set()
        go_on.wait(10)
        real_link(src, dst, *args, **kwargs)
        published.set()
        go_back.wait(10)

    monkeypatch.setattr(Path, "open", pausing_open)
    monkeypatch.setattr(os, "link", pausing_link)
    writer = threading.Thread(target=live_logs.write_launch_snapshot)
    writer.start()
    try:
        assert paused.wait(10), "the first publication never reached its pause"
        if target.exists():
            assert json.loads(target.read_text())["outcome"] == "running"
        assert json.loads(tmp.read_text())["outcome"] == "running"
        go_on.set()
        assert published.wait(10), "the snapshot was not published by os.link"
        assert json.loads(target.read_text())["outcome"] == "running"
    finally:
        go_on.set()
        go_back.set()
        writer.join(10)
    assert not writer.is_alive()
    assert not tmp.exists()
    assert live_logs.record["retention_errors"] == []
    _, record = live_logs.finish("exited", 0, {})
    assert json.loads(target.read_text()) == record


def test_first_snapshot_preserves_an_existing_invocation_record(live_logs):
    directory = Path(live_logs.directory)
    target = directory / "invocation.json"
    target.write_text('{"keep": true}\n')
    live_logs.write_launch_snapshot()
    assert target.read_text() == '{"keep": true}\n'
    (diagnostic,) = live_logs.record["retention_errors"]
    assert diagnostic["artifact"] == "invocation.json"
    assert diagnostic["error"].startswith("FileExistsError")
    assert not (directory / "invocation.json.tmp").exists()
    _, record = live_logs.finish("exited", 0, {})
    assert record["retention_errors"] == [diagnostic]
    assert json.loads(target.read_text()) == record


@pytest.mark.parametrize("failed_step", ["temp_file", "link"])
def test_failed_first_snapshot_leaves_no_trace_but_the_diagnostic(
    live_logs, monkeypatch, failed_step
):
    directory = Path(live_logs.directory)
    if failed_step == "temp_file":
        real_open = Path.open

        def fail_tmp(path, *args, **kwargs):
            if path.name == "invocation.json.tmp":
                raise PermissionError(13, "Permission denied")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", fail_tmp)
    else:

        def fail_link(src, dst, *args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(os, "link", fail_link)

    live_logs.write_launch_snapshot()
    assert not (directory / "invocation.json").exists()
    assert not (directory / "invocation.json.tmp").exists()
    assert live_logs.record["retention_errors"] == [
        {"artifact": "invocation.json", "error": "PermissionError: Permission denied"}
    ]
