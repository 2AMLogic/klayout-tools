"""A failed initial or fresh put presign identifies the input (#12576)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from klayout_tools import artifact_test_store as ts
from klayout_tools import artifact_verify as av
from test_artifact_store import _sha
from test_artifact_store import report as report
from test_artifact_store import sleeps as sleeps
from test_artifact_test_store import NOTICE, REPO, _faults
from test_artifact_test_store import no_url_leak as no_url_leak
from test_artifact_test_store import run as run
from test_artifact_test_store import server as server


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_broker_refusal_stops_at_the_named_input(
    server, run, tmp_path, monkeypatch, fmt
):
    monkeypatch.chdir(tmp_path)
    Path("in").mkdir()
    files = [f"./in/f{i}.txt" for i in range(1, 4)]
    for path in files:
        Path(path).write_text(path)
    first, second, _ = [_sha(Path(path).read_bytes()) for path in files]
    # A directory at the second key makes only that presign fail.
    Path(server.object_path(ts.object_key(REPO, second))).mkdir(parents=True)
    manifest = tmp_path / "m.json"
    original = b'{"schema_version":1,"entries":[]}\n'
    manifest.write_bytes(original)

    with patch.object(server, "answer", wraps=server.answer) as requests:
        code, out, err = run(
            "put",
            *files,
            "--repo",
            REPO,
            "--manifest",
            str(manifest),
            "--name-prefix",
            "p",
            "--name-root",
            "in",
            "--format",
            fmt,
        )

    assert (code, out) == (1, "")
    assert [call.args[1]["sha256"] for call in requests.call_args_list] == [
        first,
        second,
    ]
    assert (
        Path(server.object_path(ts.object_key(REPO, first))).read_bytes()
        == Path(files[0]).read_bytes()
    )
    assert manifest.read_bytes() == original
    reason = "expected a regular file in the test store"
    message = (
        f"p/f2.txt (sha256 {second}): artifact broker refused put (HTTP 500): "
        f"test_store_bad_object: {reason}"
    )
    if fmt == "text":
        assert err == f"klt artifact put: {message}\n{NOTICE}\n"
    else:
        document = json.loads(err)
        assert document["schema_version"] == 1
        assert document["error"] == {
            "command": "artifact put",
            "code": "broker_refused",
            "message": message,
            "name": "p/f2.txt",
            "path": files[1],
            "sha256": second,
            "broker_status": 500,
            "broker_error": "test_store_bad_object",
            "broker_message": reason,
            "test_store": True,
        }


@pytest.mark.parametrize("fresh", [False, True], ids=["initial", "after-403"])
@pytest.mark.parametrize(
    ("status", "error_code", "name"),
    [
        (403, "broker_refused", "custom/name"),
        (429, "broker_rate_limited", None),
        (None, "broker_unreachable", ""),
    ],
)
def test_put_presign_failure_keeps_broker_details(
    server, run, report, tmp_path, monkeypatch, sleeps, fresh, status, error_code, name
):
    digest = _sha(report.read_bytes())
    manifest = tmp_path / "m.json"
    presigns = []
    original = server.answer
    _faults(server, upload_status=403)

    def answer(op, body):
        presigns.append(body["sha256"])
        if fresh and len(presigns) == 1:
            return original(op, body)
        if status is None:
            raise ConnectionResetError  # drop the connection without a response
        _faults(server, refuse={"status": status, "error": "busy", "message": "wait"})
        return original(op, body)

    monkeypatch.setattr(server, "answer", answer)
    args = [] if name is None else ["--name", name]
    code, document = run.json(
        "put", str(report), "--repo", REPO, "--manifest", str(manifest), *args
    )

    assert code == 1 and not manifest.exists()
    attempts = av.RATE_LIMIT_ATTEMPTS if status == 429 else 1
    assert presigns == [digest] * (attempts + int(fresh))
    assert sleeps == [0.0] * (attempts - 1)
    error = document["error"]
    expected = report.name if name is None else name
    assert error["code"] == error_code
    assert error["name"] == expected and error["path"] == str(report)
    assert error["sha256"] == digest and error["test_store"] is True
    assert error["message"].startswith(f"{expected or report} (sha256 {digest}): ")
    assert "key" not in error and "headers" not in error
    assert "x-amz-checksum-sha256" not in json.dumps(error)
    if status is None:
        assert "cannot reach the artifact broker" in error["message"]
    else:
        assert error["broker_status"] == status
        assert (error["broker_error"], error["broker_message"]) == ("busy", "wait")
        assert (
            f"artifact broker refused put (HTTP {status}): busy: wait"
            in error["message"]
        )
    if status == 429:
        assert error["attempts"] == attempts and error["retry_after_s"] == 0
        assert f"gave up after {attempts} attempts" in error["message"]
