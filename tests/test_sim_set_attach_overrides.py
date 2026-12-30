"""Issue #11816: a `--batch-set` member's job attaches in its own directory,
with the unchanged request file, whatever set flags shaped the submission.

Drives the CLI, the real receipt writer and the real attach reader over the
fake Batch transport.
"""

import json

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_receipt import check_attach_receipt
from klayout_tools.sim_errors import SimError
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    fake_completed,
)

#: Each set flag that writes into a member's effective request.
OVERRIDES = [
    ["--capacity-retries", "0"],
    ["--max-units-per-job", "5"],
    ["--max-workers", "2"],
    ["--budget-s", "100"],
]


def _request(tmp_path, **overrides):
    request = _batch_request(tmp_path, **overrides)
    request["batch"]["poll_timeout_s"] = 0.0
    return request


def _interrupted_member(tmp_path, monkeypatch, capsys, flags):
    """Submit a two-member set, then stop collecting the first member after it
    recorded its receipt and job id (the client's poll times out)."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("running"))
    runner.outputs = {"report.json": _sim_report(["default/novdd/27C"])}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    paths = [tmp_path / f"req{i}.json" for i in range(2)]
    for path in paths:
        path.write_text(json.dumps(_request(tmp_path)))
    outdir = tmp_path / "out"

    main(
        ["sim", "--batch-set", *map(str, paths), "--max-in-flight", "1"]
        + [*flags, "-o", str(outdir), "--format", "json"]
    )

    capsys.readouterr()
    member = outdir / "req0"
    receipt = json.loads((member / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["state"] is None
    runner.default = fake_completed(_status("done"))
    runner.calls.clear()
    return runner, paths[0], member, receipt["job_id"]


def _attach(capsys, path, member, job_id, flags=()):
    code = main(
        ["sim", str(path), "--backend", "batch", "--attach", job_id]
        + [*flags, "-o", str(member), "--format", "json"]
    )
    captured = capsys.readouterr()
    if captured.out:
        return code, json.loads(captured.out)
    # The error envelope is the last thing written to stderr.
    return code, json.loads(captured.err[captured.err.index("{") :])


def _assert_collected(runner, code, report, job_id):
    # No measurements in the request, so a collected report grades
    # `not_checked` (exit 4).
    assert (code, report.get("status")) == (4, "not_checked"), report
    assert [c["status"] for c in report["corners"]] == ["pass"], report
    assert report["environment"]["remote"]["job_id"] == job_id
    assert runner.argvs_matching(job_id, "outputs/")
    assert runner.argvs_matching("launch", "--apply") == []
    # No replacement job was created: nothing uploaded a `job.json`.
    assert not [
        argv
        for argv in runner.calls
        if "cp" in argv and argv[argv.index("cp") + 2].endswith("/job.json")
    ]


@pytest.mark.parametrize("flags", [[], *OVERRIDES])
def test_member_attaches_with_the_unchanged_request_file(
    tmp_path, monkeypatch, capsys, flags
):
    runner, path, member, job_id = _interrupted_member(
        tmp_path, monkeypatch, capsys, flags
    )

    code, report = _attach(capsys, path, member, job_id)

    _assert_collected(runner, code, report, job_id)


@pytest.mark.parametrize("flags", [[], *OVERRIDES])
def test_member_attach_refuses_a_changed_analysis_before_polling(
    tmp_path, monkeypatch, capsys, flags
):
    runner, path, member, job_id = _interrupted_member(
        tmp_path, monkeypatch, capsys, flags
    )
    path.write_text(
        json.dumps(_request(tmp_path, analysis={"kind": "tran", "args": "2n 2u"}))
    )

    for repeated in ([], flags):
        code, report = _attach(capsys, path, member, job_id, repeated)

        assert code == 1, report
        assert report["error"]["code"] == "resume_fingerprint_mismatch"
    assert runner.argvs_matching(job_id, "status.json") == []
    assert runner.argvs_matching("outputs/") == []
    assert runner.argvs_matching("launch", "--apply") == []


@pytest.mark.parametrize("flags", OVERRIDES)
def test_receipt_without_the_attach_digest_needs_the_original_flags(
    tmp_path, monkeypatch, capsys, flags
):
    """A receipt an older client wrote records the effective request only."""
    runner, path, member, job_id = _interrupted_member(
        tmp_path, monkeypatch, capsys, flags
    )
    receipt_path = member / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(receipt_path.read_text())
    del receipt["attach_request_sha256"]
    receipt_path.write_text(json.dumps(receipt))

    code, report = _attach(capsys, path, member, job_id)
    assert code == 1, report
    assert report["error"]["code"] == "resume_fingerprint_mismatch"

    code, report = _attach(capsys, path, member, job_id, flags)
    _assert_collected(runner, code, report, job_id)


@pytest.mark.parametrize(
    "request_changes",
    [
        {"analysis": {"kind": "op"}},
        {"options": {"timeout_s": 5}},
        {"batch": {"instance_type": "c7i.large"}},
    ],
)
def test_attach_digest_keeps_every_field_the_set_flags_do_not_write(
    tmp_path, request_changes
):
    from klayout_tools.sim_batch_receipt import new_receipt

    original = {"netlist": "a", "batch": {"capacity_retries": 1}}
    receipt = new_receipt(None, "j1", original, [])
    (tmp_path / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))

    check_attach_receipt(str(tmp_path), "j1", {"netlist": "a"})
    with pytest.raises(SimError) as exc:
        check_attach_receipt(str(tmp_path), "j1", {"netlist": "a", **request_changes})
    assert exc.value.code == "resume_fingerprint_mismatch"
