"""Test store markers for Python callers and early CLI failures (#12467).
The fixtures and other CLI cases are in ``test_artifact_test_store.py``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_verify as av
from klayout_tools.artifact_preflight import preflight_put
from klayout_tools.artifact_restore import restore_manifest
from klayout_tools.cli import main
from test_artifact_test_store import (  # noqa: F401  (fixtures)
    NOTICE,
    REPO,
    TAMPERED,
    _faults,
    no_url_leak,
    run,
    server,
    stored,
)


@pytest.mark.parametrize(
    "outcome", ["accepted", "broker_refused", "broker_unreachable"]
)
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_preflight_marks_the_test_store_even_when_it_cannot_answer(
    server,  # noqa: F811
    run,  # noqa: F811
    outcome,
    fmt,
):
    if outcome == "broker_refused":
        _faults(server, refuse={"status": 403, "ops": ["put"]})
    elif outcome == "broker_unreachable":
        server.close()

    code, out, err = run("preflight", "--repo", REPO, "--format", fmt)

    assert code == (0 if outcome == "accepted" else 1)
    assert (err if code == 0 else out) == ""
    if fmt == "json":
        document = json.loads(out or err)
        report = document["error"] if code else document
        assert report["code" if code else "status"] == outcome
        assert report["repo"] == REPO
        assert report["test_store"] is True
    else:
        first, last = (out or err).splitlines()
        assert REPO in first
        assert last == NOTICE


def test_a_python_callers_preflight_report_is_marked_too(server):  # noqa: F811
    report = preflight_put(av.BrokerClient(server.broker_url), REPO)
    assert report["status"] == "accepted"
    assert report["test_store"] is True


def test_a_python_callers_verify_report_is_marked_too(
    server,  # noqa: F811
    stored,  # noqa: F811
):
    """The library functions, with no CLI around them to add the marker."""
    client = av.BrokerClient(server.broker_url)
    path = str(stored.manifest)

    for status in ("ok", "failed"):
        for report in (
            av.verify_manifest(client, path),
            store.verify_selected(client, path, "report.json"),
        ):
            assert report["status"] == status
            assert (report["test_store"], report["mode"]) == (True, "test_store")
        stored.object.write_bytes(TAMPERED)


def test_a_python_callers_restore_report_is_marked_too(
    server,  # noqa: F811
    stored,  # noqa: F811
    tmp_path,
):
    client = av.BrokerClient(server.broker_url)
    path = str(stored.manifest)
    restored = restore_manifest(client, path, str(tmp_path / "out"))
    assert restored["status"] == "ok"
    assert restored["test_store"] is True

    stored.object.unlink()
    missing = restore_manifest(client, path, str(tmp_path / "again"))
    assert missing["status"] == "failed"
    assert missing["test_store"] is True


def test_a_get_refused_over_an_existing_file_is_marked(
    server,  # noqa: F811
    run,  # noqa: F811
    stored,  # noqa: F811
    tmp_path,
    monkeypatch,
    capsys,
):
    """``output_exists`` is met before anything is sent. It names the test store
    all the same, however the broker was given and whether or not it is up."""
    output = tmp_path / "fetched.json"
    output.write_text("already here")
    argv = ["get", str(stored.manifest), "-o", str(output)]
    message = f"{output} exists; pass --force to replace it"
    plain = {
        "command": "artifact get",
        "message": message,
        "code": "output_exists",
    }
    server.close()

    code, document = run.json(*argv)
    assert (code, document["error"]) == (1, {**plain, "test_store": True})
    _, _, err = run(*argv)
    assert err == f"klt artifact get: {message}\n{NOTICE}\n"

    def refused() -> dict[str, Any]:
        assert main(["artifact", *argv, "--format", "json"]) == 1
        return json.loads(capsys.readouterr().err)["error"]

    monkeypatch.setenv(store.ENV_BROKER, server.broker_url)
    assert refused() == {**plain, "test_store": True}
    # Any other broker, none, or a URL that does not parse: as it always was.
    for other in ("http://127.0.0.1:1", "", "http://[not-a-host"):
        monkeypatch.setenv(store.ENV_BROKER, other)
        assert refused() == plain
    assert output.read_text() == "already here"
