"""What the saved error envelope of ``klt sim`` keeps beside the message (issue
#11288): an error's own fields, and the refusal of a submit retry that only
launches."""

from __future__ import annotations

import json

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.cli.sim_error import emit_sim_error, sim_error_envelope
from test_sim_batch import (
    _SET_MEASUREMENT,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)
from test_sim_batch_fleet_status import inventory
from test_sim_refused_launch_report import _TERMINAL_LAUNCHES, _no_capacity


def test_saved_envelope_keeps_the_errors_own_details(capsys):
    """An error's ``details`` (#10314) are in the document to save as they
    are in the emitted one, with no help from the caller."""
    exc = _no_capacity("no capacity")
    exc.details = {"diagnostics": [{"code": "missing_include"}]}
    assert emit_sim_error(exc, "json") == 1
    emitted = json.loads(capsys.readouterr().err)
    assert emitted["error"]["diagnostics"] == exc.details["diagnostics"]
    assert sim_error_envelope(exc) == emitted


def test_a_refused_retry_of_a_sharded_submit_saves_its_envelope(
    tmp_path, capsys, monkeypatch
):
    """A retry whose inputs are already uploaded only launches, so it writes no
    job contract on the way to the refusal."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        measurements=[_SET_MEASUREMENT],
        corners={"temperature_c": [27, 85]},
    )
    path = _write_request(tmp_path, request)
    saved = tmp_path / "out" / "report.json"
    argv = ["sim", str(path), "-o", str(saved.parent), "--format", "json"]
    argv += ["--submit-only", "--hosts", "2", "--wait-for-capacity", "0"]
    refusal = _TERMINAL_LAUNCHES["batch_no_capacity"]

    def uploads():
        return [
            call
            for call in runner.calls
            if "cp" in call and call[call.index("cp") + 2].startswith("s3://")
        ]

    runner.queue("--apply", refusal)
    assert main(argv) == 1
    first_uploads = len(uploads())
    saved.write_text("stale")
    capsys.readouterr()

    # Neither recorded job has an instance or a status, so neither has launched.
    fleet = json.dumps(inventory())
    runner.queue("status --json", fake_completed(fleet))
    absent = "An error occurred (404) when calling the HeadObject operation: Not Found"
    for _ in range(2):
        runner.queue("status.json", fake_completed(returncode=1, stderr=absent))
    runner.queue("--apply", refusal)
    assert main(argv) == 1

    err = capsys.readouterr().err
    document = err[err.index("{\n") :]
    assert json.loads(document)["error"]["code"] == "batch_no_capacity"
    assert saved.read_bytes() == document.encode()
    assert len(uploads()) == first_uploads
