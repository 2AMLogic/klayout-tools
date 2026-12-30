"""Run the CLI recovery commands against a fake fleet that tracks paid launches."""

import json
import re
import shlex

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    _SET_MEASUREMENT,
    _batch_request,
    _FakeRunner,
    _graded_report_document,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_launch_timeout import timed_out
from test_sim_decks import _FakeFleet, batch_deck_request, install_fake_batch


def _collect_command(error):
    command = shlex.split(re.search(r"collect with `([^`]+)`", error["message"])[1])
    assert command[:2] == ["klt", "sim"]
    return [*command[1:], "--format", "json"]


def _corner_request(tmp_path, monkeypatch, *, two_hosts=False):
    _write_body(tmp_path)
    points = [sim.CornerPoint(None, {"vdd": 1.8}, temp) for temp in (27, 125)]
    report = _graded_report_document(json.loads(_sim_report(points=points)))
    fleet = _install_fake_batch_transport(
        monkeypatch, runner=PaidFleet(json.dumps(report))
    )
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [27, 125]},
        measurements=[_SET_MEASUREMENT],
    )
    if two_hosts:
        request["remote"] = {"hosts": 2}
    return _write_request(tmp_path, request), fleet


@pytest.mark.parametrize("visible_after_s", [45, None], ids=["late", "still-unknown"])
@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "submit-only"])
def test_matching_receipt_never_repeats_timed_out_paid_launch(
    tmp_path, monkeypatch, capsys, visible_after_s, submit_only
):
    path, fleet = _corner_request(tmp_path, monkeypatch)
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]
    fleet.launch_outcomes = [timed_out()]
    pending = []
    fleet.on_launch = pending.append

    submit = [*args, "--submit-only"] if submit_only else args
    assert main(submit) == 1
    error = _stderr_json(capsys)["error"]
    (job_id,) = pending
    assert error["code"] == "batch_launch_unknown" and error["job_id"] == job_id
    receipt_path = outdir / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(receipt_path.read_text())
    assert receipt["job_id"] == job_id

    def sleep(seconds):
        fleet.sleep(seconds)
        if (
            visible_after_s is not None
            and fleet.waited_s >= visible_after_s
            and pending
        ):
            fleet.paid.append(pending.pop(0))

    monkeypatch.setattr(sb.time, "sleep", sleep)
    if visible_after_s is None:
        assert main([*args, "--resume"]) == 1
        error = _stderr_json(capsys)["error"]
        assert error["code"] == "batch_launch_unknown" and error["job_id"] == job_id
        assert fleet.paid == []
        assert json.loads(receipt_path.read_text()) == receipt
        assert len(fleet.argvs_matching("--apply")) == 1
        fleet.paid.append(pending.pop())

    assert main([*args, "--resume"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] == 2 and report["environment"]["remote"]["job_id"] == job_id
    assert fleet.paid == [job_id]
    assert [argv[3] for argv in fleet.argvs_matching("--apply")] == [job_id]
    assert receipt["launch_outcome_unknown"] is True


@pytest.mark.parametrize("hosts_in_request", [False, True], ids=["flag", "request"])
def test_followed_single_job_recovery_uses_one_host(
    tmp_path, monkeypatch, capsys, hosts_in_request
):
    path, fleet = _corner_request(tmp_path, monkeypatch, two_hosts=hosts_in_request)
    args = ["sim", str(path), "-o", str(tmp_path / "out"), "--format", "json"]
    fleet.launch_outcomes = [
        fake_completed(returncode=1, stderr="create-fleet failed"),
        timed_out(),
    ]
    assert main([*args, "--hosts", "1"]) == 1
    capsys.readouterr()
    hosts = [] if hosts_in_request else ["--hosts", "2"]
    assert main([*args, "--resume", *hosts]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    job_id = error["job_id"]
    assert [argv[3] for argv in fleet.argvs_matching("--apply")] == [job_id, job_id]

    fleet.paid.append(job_id)
    assert main(_collect_command(error)) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 2
    assert len(fleet.argvs_matching("--apply")) == 2


def test_batch_set_bare_job_recovery_uses_one_host(tmp_path, monkeypatch, capsys):
    path, fleet = _corner_request(tmp_path, monkeypatch, two_hosts=True)
    fleet.launch_outcomes = [timed_out()]
    assert (
        main(
            [
                "sim",
                "--batch-set",
                str(path),
                "--hosts",
                "1",
                "-o",
                str(tmp_path / "set"),
                "--format",
                "json",
            ]
        )
        == 1
    )
    (member,) = json.loads(capsys.readouterr().out)["requests"]
    error = member["error"]
    assert error["code"] == "batch_launch_unknown"
    fleet.paid.append(error["job_id"])

    assert main(_collect_command(error)) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 2
    assert len(fleet.argvs_matching("--apply")) == 1


@pytest.mark.parametrize("reuses_unit", [False, True], ids=["file-resume", "subset"])
def test_deck_recovery_attaches_only_the_submitted_decks(
    tmp_path, monkeypatch, capsys, reuses_unit
):
    request = batch_deck_request(tmp_path)
    path = _write_request(tmp_path, request)
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]
    sibling = outdir / "ss_125c" / "unit.json"
    if reuses_unit:
        with monkeypatch.context() as initial:
            install_fake_batch(initial, _FakeFleet({"state": "done", "exit_code": "0"}))
            assert main(args) == 0
        capsys.readouterr()
        completed = sibling.read_bytes()
        request["decks"][0]["timeout_s"] += 1
    else:
        request["decks"] = request["decks"][:1]
        request["options"]["resume"] = True
    _write_request(tmp_path, request)

    fleet = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    fleet.queue("--apply", timed_out())
    fleet.queue("status.json", fake_completed(returncode=1))
    submit = sb.submit_job

    def remember_request(config, job_id, spec, **kwargs):
        body = next(item.content for item in spec.inputs if item.name == "request.json")
        for _ in range(3 if reuses_unit else 1):
            fleet.queue(f"{job_id}/inputs/request.json -", fake_completed(body))
        assert [deck["id"] for deck in json.loads(body)["decks"]] == ["tt_27c"]
        return submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", remember_request)
    assert main([*args, "--resume"] if reuses_unit else args) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    job_id = error["job_id"]
    command = _collect_command(error)
    selectors = [arg for arg in command if arg.startswith("--attach-deck")]
    assert selectors == (["--attach-deck=tt_27c"] if reuses_unit else [])
    if reuses_unit:
        # The original full request still cannot collect this job by bare ID.
        assert main([*args, "--attach", job_id]) == 1
        assert _stderr_json(capsys)["error"]["code"] == "attach_request_mismatch"
        assert main([*args, "--attach", job_id, "--attach-deck", "ss_125c"]) == 1
        assert _stderr_json(capsys)["error"]["code"] == "attach_request_mismatch"
        assert sibling.read_bytes() == completed

    fleet.queue("status.json", fake_completed(_status("done", job_id=job_id)))
    fleet.outputs = {
        "report.json": json.dumps(
            {
                "mode": "decks",
                "status": "pass",
                "units": [{"id": "tt_27c", "status": "pass"}],
            }
        )
    }
    assert main(command) == 0
    report = json.loads(capsys.readouterr().out)
    assert [unit["id"] for unit in report["units"]] == ["tt_27c"]
    assert [argv[3] for argv in fleet.argvs_matching("--apply")] == [job_id]
    if reuses_unit:
        assert sibling.read_bytes() == completed


@pytest.mark.parametrize(
    "selector",
    [
        ["--attach-deck", "tt_27c"],
        ["--attach", "batch-shards.json", "--attach-deck", "tt_27c"],
        ["--attach", "job-a", "--attach-deck", "unknown"],
        ["--attach", "job-a", "--attach-deck", "tt_27c", "--attach-deck", "tt_27c"],
    ],
)
def test_invalid_attach_deck_selection_does_not_contact_fleet(
    tmp_path, monkeypatch, capsys, selector
):
    path = _write_request(tmp_path, batch_deck_request(tmp_path))
    fleet = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    assert main(["sim", str(path), "--format", "json", *selector]) == 1
    assert "--attach-deck" in _stderr_json(capsys)["error"]["message"]
    assert not fleet.calls
