"""First publication of retained OpenROAD invocation records."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from klayout_tools import _openroad_engine as engine
from klayout_tools import _openroad_logs
from klayout_tools.env_provenance_repo import NO_REPO_ROOT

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


_FLAGS = ["openroad", "-no_init", "-exit", "-threads", "2", "-metrics"]


@pytest.fixture
def launch(tmp_path):
    """Build a recorder for the argv ``run_openroad`` would launch (issue #9763)."""
    made = []

    def make(repo_root):
        script, metrics = str(tmp_path / "stage.tcl"), str(tmp_path / "metrics.json")
        logs = _openroad_logs._LiveLogs(
            script,
            metrics,
            invocation_id="argv-test",
            script_hash=None,
            argv=[*_FLAGS, metrics, script],
            repo_root=repo_root,
        )
        made.append(logs)
        return logs

    yield make
    for logs in made:
        for handle in logs.handles.values():
            if handle is not None:
                handle.close()


def _on_disk(tmp_path):
    path = tmp_path / "openroad-logs" / "argv-test" / "invocation.json"
    return json.loads(path.read_text())


def test_snapshot_and_final_record_carry_argv_and_env_overrides(tmp_path, launch):
    logs = launch(str(tmp_path))
    logs.wrapper_environment()
    logs.write_launch_snapshot()
    expected_argv = [*_FLAGS, "metrics.json", "stage.tcl"]
    expected_env = {
        "KLT_OPENROAD_INVOCATION_ID": "argv-test",
        "KLT_OPENROAD_CIDFILE": "openroad-logs/argv-test/container.cid",
    }

    snapshot = _on_disk(tmp_path)
    assert snapshot["outcome"] == "running"
    assert snapshot["argv"] == expected_argv
    assert snapshot["env_overrides"] == expected_env

    _, final = logs.finish("exited", 2, {})
    assert final["outcome"] == "exited"
    assert final["argv"] == expected_argv
    assert final["env_overrides"] == expected_env
    assert _on_disk(tmp_path) == final


def test_argv_and_env_overrides_never_disclose_an_absolute_path(tmp_path, launch):
    """The record is committable (issue #6764): a path outside the repository
    is withheld from ``argv``/``env_overrides`` exactly as from ``*_path``,
    while the flags that identify the invocation survive."""
    logs = launch(NO_REPO_ROOT)
    logs.wrapper_environment()
    logs.write_launch_snapshot()
    snapshot_text = (tmp_path / "openroad-logs/argv-test/invocation.json").read_text()
    _, final = logs.finish("exited", 0, {})

    for text in (snapshot_text, json.dumps(final)):
        assert str(tmp_path) not in text
    assert final["argv"] == [*_FLAGS, "<external>", "<external>"]
    assert final["env_overrides"] == {
        "KLT_OPENROAD_INVOCATION_ID": "argv-test",
        "KLT_OPENROAD_CIDFILE": "<external>",
    }


def test_env_overrides_exclude_the_inherited_environment(tmp_path, launch, monkeypatch):
    monkeypatch.setenv("KLT_TEST_INHERITED_SECRET", "hunter2")
    logs = launch(str(tmp_path))
    env = logs.wrapper_environment()
    logs.write_launch_snapshot()
    assert env["KLT_TEST_INHERITED_SECRET"] == "hunter2"  # still reaches the child
    assert (
        "hunter2"
        not in (tmp_path / "openroad-logs/argv-test/invocation.json").read_text()
    )
    assert set(logs.record["env_overrides"]) == {
        "KLT_OPENROAD_INVOCATION_ID",
        "KLT_OPENROAD_CIDFILE",
    }


def test_env_overrides_omit_the_cidfile_when_no_directory_exists(
    tmp_path, launch, monkeypatch
):
    """No retained directory means no cidfile is set -- and an inherited one
    is dropped rather than recorded or passed on."""
    monkeypatch.setenv("KLT_OPENROAD_CIDFILE", "/inherited/container.cid")

    def deny(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "mkdir", deny)
    logs = launch(str(tmp_path))
    env = logs.wrapper_environment()
    assert logs.directory is None
    assert "KLT_OPENROAD_CIDFILE" not in env
    assert logs.record["env_overrides"] == {"KLT_OPENROAD_INVOCATION_ID": "argv-test"}
    assert logs.record["argv"] == [*_FLAGS, "metrics.json", "stage.tcl"]


def test_record_argv_mirrors_what_popen_was_given(tmp_path, monkeypatch):
    """Through ``run_openroad``: the recorded flags are exactly the ones handed
    to ``Popen``, the two path arguments normalized (issue #9763)."""
    seen = {}
    real_popen = subprocess.Popen

    def factory(argv, **kwargs):
        seen["argv"], seen["env"] = list(argv), kwargs["env"]
        return real_popen([sys.executable, "-c", "pass"], **kwargs)

    monkeypatch.setattr(engine, "Popen", factory)
    script = tmp_path / "pnr_top_route.tcl"
    script.write_text("# invoked script\n", encoding="utf-8")
    result = engine.run_openroad(
        str(script),
        str(tmp_path / "metrics.json"),
        error_cls=RuntimeError,
        container_id_wait_s=0.0,
        threads=3,
    )
    flags = ["openroad", "-no_init", "-exit", "-threads", "3", "-metrics"]
    assert seen["argv"] == [*flags, str(tmp_path / "metrics.json"), str(script)]
    record = result.engine_log
    assert record["argv"] == [*flags, "<external>", "<external>"]
    assert set(record["env_overrides"]) == {
        "KLT_OPENROAD_INVOCATION_ID",
        "KLT_OPENROAD_CIDFILE",
    }
    assert seen["env"]["KLT_OPENROAD_INVOCATION_ID"] == record["invocation_id"]
    directory = tmp_path / "openroad-logs" / record["invocation_id"]
    assert seen["env"]["KLT_OPENROAD_CIDFILE"] == str(directory / "container.cid")
    assert str(tmp_path) not in json.dumps(record)
    assert json.loads((directory / "invocation.json").read_text()) == record
