"""Names and saved job details stay on their own lines in set cancel text."""

from __future__ import annotations

import json

from helpers.cancel_map_fakes import install
from helpers.cancel_set_fakes import cancel, write_request, write_set
from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main

_RAW = "a\x1b[2K\nstatus: incomplete\n"
_SHOWN = r"a\x1b[2K\nstatus: incomplete\n"


def test_member_names_and_saved_outcomes_are_escaped_only_in_text(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path / _RAW, [["A"], ["A"]])
    document = json.loads(path.read_text())
    first, second = document["requests"]
    first["status"] = _RAW
    first["cancel"] = [
        {"job_id": "A", "outcome": "finished", "detail": _RAW, "warnings": [_RAW]}
    ]
    path.write_text(json.dumps(document))
    assert main(["sim", "--cancel", str(path)]) == 0

    assert capsys.readouterr().out == (
        f"set manifest: {tmp_path}/{_SHOWN}/out/set-manifest.json\n"
        f"finished: A  (member 0 {tmp_path}/{_SHOWN}/req0.request.json, "
        f"{_SHOWN}, recorded by an earlier run)\n"
        f"  detail: {_SHOWN}\n"
        f"  warning: {_SHOWN}\n"
        f"skipped: A  (member 1 {tmp_path}/{_SHOWN}/req1.request.json): "
        "listed by member 0\n"
        "status: complete -- 0 attempted, 0 unresolved, 0 not recorded, 1 skipped\n"
    )
    code, report = cancel(path, capsys)
    assert code == 0
    assert report["manifest_path"] == str(path)
    assert report["skipped"][0]["request"] == second["request"]
    (job,) = report["jobs"]
    assert job["request"] == first["request"]
    assert job["member_status"] == job["detail"] == job["warnings"][0] == _RAW
    assert runner.cancelled == []


def test_recovery_command_quotes_the_actual_request_filename(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])
    request = tmp_path / (_RAW + ".json")
    write_request(request)
    runner.cancel_answers["A"] = fake_completed(
        "", stderr="WARNING: could not terminate i-0abc"
    )

    assert main(["sim", str(request), "--cancel", str(path)]) == 4

    text = capsys.readouterr().out
    assert f"klt sim $'{tmp_path}/{_SHOWN}.json' --list-jobs" in text
    assert _RAW not in text


def test_manifest_refusal_is_one_line_and_json_keeps_the_path(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    path = tmp_path / _RAW / "set-manifest.json"
    argv = ["sim", "--cancel", str(path)]
    assert main(argv) == 1
    (message,) = capsys.readouterr().err.splitlines()
    assert _SHOWN in message
    assert main([*argv, "--format", "json"]) == 1
    assert str(path) in json.loads(capsys.readouterr().err)["error"]["message"]
    assert runner.calls == []
