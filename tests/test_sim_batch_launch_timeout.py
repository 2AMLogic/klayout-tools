"""Reconcile a paid launch timeout using only the recorded fleet transport."""

import json
import re
import shlex
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch
from klayout_tools.cli import main
from test_sim_batch import (
    _SET_MEASUREMENT,
    _batch_request,
    _config,
    _FakeRunner,
    _grade_shard_reports,
    _graded_report_document,
    _install_fake_batch_transport,
    _shard_resume_fixture,
    _sharded_set_request,
    _sim_report,
    _split_runner,
    _status,
    _unlaunch,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_decks_batch_split import _request


def timed_out():
    return subprocess.TimeoutExpired("provision", 900)


@pytest.mark.parametrize("decks", [False, True], ids=["corner", "deck"])
@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "submit-only"])
def test_status_confirms_launch_through_cli(
    tmp_path, monkeypatch, capsys, decks, submit_only
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    if decks:
        request = _request(tmp_path, count=1)
        report = {
            "mode": "decks",
            "status": "pass",
            "units": [{"id": "d0", "status": "pass"}],
        }
    else:
        _write_body(tmp_path)
        request = _batch_request(tmp_path, measurements=[_SET_MEASUREMENT])
        report = _graded_report_document(json.loads(_sim_report()))
    runner.outputs = {"report.json": json.dumps(report)}
    runner.queue("--apply", timed_out())
    runner.queue("status.json", fake_completed(_status("running")))
    runner.queue("status --json", timed_out())
    runner.queue("status.json", fake_completed(_status("done")))
    outdir = tmp_path / "out"
    args = [
        "sim",
        str(_write_request(tmp_path, request)),
        "-o",
        str(outdir),
        "--format",
        "json",
    ]
    if submit_only:
        args.append("--submit-only")

    assert main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    (apply,) = runner.argvs_matching("--apply")
    assert len(runner.argvs_matching("status --json")) == 1
    if submit_only:
        assert payload["status"] == "submitted" and payload["job_id"] == apply[3]
        assert not runner.argvs_matching("outputs/", "--recursive")
        assert len(runner.argvs_matching("status.json")) == 1
    else:
        assert payload["environment"]["remote"]["job_id"] == apply[3]
        assert payload["units" if decks else "corners"][0]["status"] == "pass"
        assert len(runner.argvs_matching("outputs/", "--recursive")) == 1
        assert len(runner.argvs_matching("status.json")) == 2


def test_only_the_paid_command_holds_the_launch_gate(tmp_path):
    """The gate (issue #11274) covers the launch command, not the reads that
    reconcile its timeout, so a queued launch never waits on them."""
    runner = _FakeRunner()
    runner.queue("--apply", timed_out())
    runner.queue("status.json", fake_completed(_status("running", job_id="job-a")))
    runner.queue("status --json", fake_completed(json.dumps(inventory())))
    held = []

    def fleet(argv, timeout_s):
        held.append(("--apply" in argv, sim_batch_launch._launch_gate.held))
        return runner(argv, timeout_s)

    assert sb.launch_job(_config(tmp_path), "job-a", runner=fleet).allocated
    assert held == [(True, True), (False, False), (False, False)]


def test_a_launch_failure_that_is_no_timeout_is_not_reconciled(tmp_path):
    runner = _FakeRunner()
    runner.queue("--apply", fake_completed(returncode=1, stderr="capacity floor"))
    with pytest.raises(sb.BatchError, match="capacity floor") as raised:
        sb.launch_job(_config(tmp_path), "job-a", runner=runner)
    assert raised.value.code is None
    (only,) = runner.calls
    assert "--apply" in only


def test_inventory_confirms_only_the_requested_job(tmp_path):
    runner = _FakeRunner()
    runner.queue("--apply", timed_out())
    runner.queue("status.json", fake_completed(returncode=1))
    runner.queue(
        "status --json",
        fake_completed(json.dumps(inventory(instance("i-fixture", "job-a", AT)))),
    )
    phases = []
    observed = sb.launch_job(
        _config(tmp_path), "job-a", runner=runner, on_phase=phases.append
    )
    assert observed.allocated and observed.attempts == 0
    assert phases == ["launching", "launch_unknown", "allocated"]
    assert len(runner.calls) == 3


def test_finished_job_confirms_launch_after_instance_leaves_fleet(tmp_path):
    runner = _FakeRunner()
    runner.queue("--apply", timed_out())
    runner.queue("status.json", fake_completed(_status("done", job_id="job-a")))
    runner.queue("status --json", fake_completed(json.dumps(inventory())))

    observed = sb.launch_job(_config(tmp_path), "job-a", runner=runner)

    assert observed.allocated
    assert len(runner.argvs_matching("--apply")) == 1
    assert len(runner.argvs_matching("status --json")) == 1


@pytest.mark.parametrize("wait", [0, 300])
@pytest.mark.parametrize(
    "status, fleet",
    [
        (
            fake_completed(returncode=1),
            fake_completed(json.dumps(inventory(instance("i-fixture", "other", AT)))),
        ),
        (timed_out(), timed_out()),
        (
            fake_completed(returncode=1, stderr="Unable to locate credentials"),
            fake_completed("malformed"),
        ),
    ],
)
def test_unknown_job_has_recovery_commands_and_never_relaunches(
    tmp_path, monkeypatch, capsys, wait, status, fleet
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("--apply", timed_out())
    runner.queue("status.json", status)
    runner.queue("status.json", AssertionError("an unconfirmed job must not be polled"))
    runner.queue("status --json", fleet)
    path = _write_request(tmp_path, _request(tmp_path, count=1))
    assert (
        main(["sim", str(path), "--wait-for-capacity", str(wait), "--format", "json"])
        == 1
    )
    error = _stderr_json(capsys)["error"]
    (apply,) = runner.argvs_matching("--apply")
    job = apply[3]
    assert error["code"] == "batch_launch_unknown" and error["job_id"] == job
    assert "may still start" in error["message"]
    assert "`--resume` can submit a new job" in error["message"]
    for flag in ("--job-status", "--attach", "--cancel"):
        assert f"{flag} {job}" in error["message"]
    assert (
        len(runner.argvs_matching("status.json"))
        == len(runner.argvs_matching("status --json"))
        == 1
    )


def test_batch_set_exposes_unknown_job_without_spending_a_retry(
    tmp_path, monkeypatch, capsys
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("--apply", timed_out())
    path = _write_request(tmp_path, _request(tmp_path, count=1))
    assert (
        main(
            [
                "sim",
                "--batch-set",
                str(path),
                "--capacity-retries",
                "2",
                "--format",
                "json",
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    (member,) = json.loads(captured.out)["requests"]
    (apply,) = runner.argvs_matching("--apply")
    assert "left submitted" not in captured.err
    assert member["error"]["code"] == "batch_launch_unknown"
    assert member["error"]["job_id"] == apply[3]
    assert f"--attach {apply[3]}" in member["error"]["message"]


@pytest.mark.parametrize(("unknown", "retries"), [(0, 0), (1, 1)])
def test_blocking_set_names_each_deck_launch_outcome(
    tmp_path, monkeypatch, capsys, unknown, retries
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    names = ["klt-sim-first", "klt-sim-second"]
    jobs = iter(names)
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    timed_out_job, refused = names[unknown], names[1 - unknown]
    runner.queue(f"launch --job {timed_out_job} --apply", timed_out())
    runner.queue(f"{timed_out_job}/status.json", fake_completed(returncode=1))
    runner.queue("status --json", fake_completed(json.dumps(inventory())))
    runner.queue(
        f"launch --job {refused} --apply",
        fake_completed(returncode=75, stderr="no capacity in any of the pools"),
    )
    path = _write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    out = tmp_path / "out"
    args = ["sim", "--batch-set", str(path), "-o", str(out), "--format", "json"]
    assert (
        main([*args, "--wait-for-capacity", "0", "--capacity-retries", str(retries)])
        == 4
    )
    captured = capsys.readouterr()
    (member,) = json.loads(captured.out)["requests"]
    with open(member["report"]) as report:
        units = json.load(report)["units"]
    assert units[unknown]["diagnostics"][0]["code"] == "batch_launch_unknown"
    assert units[1 - unknown]["diagnostics"][0]["code"] == "batch_no_capacity"
    shards = json.loads((out / path.stem / sb.BATCH_SHARDS_FILENAME).read_text())[
        "shards"
    ]
    assert shards[unknown]["state"] == "launching"
    assert shards[1 - unknown]["state"] == "submitted"
    notices = [
        line
        for line in captured.err.splitlines()
        if line.startswith("klt sim: notice:")
    ]
    (uncertain,) = [line for line in notices if timed_out_job in line]
    (queued,) = [line for line in notices if refused in line]
    assert f"batch job {timed_out_job} (batch_launch_unknown)" in uncertain
    assert (
        "may still start" in uncertain and f"--job-status {timed_out_job}" in uncertain
    )
    assert "not launched" not in uncertain and "--cancel" not in uncertain
    assert f"batch job {refused} (batch_no_capacity)" in queued
    assert "not launched" in queued and f"--cancel {refused}" in queued
    assert not runner.argvs_matching("cancel")
    assert len(runner.argvs_matching("--apply")) == 2


def test_shared_launch_error_has_no_sim_attach_advice(tmp_path):
    runner = _FakeRunner()
    runner.queue("--apply", timed_out())
    with pytest.raises(sb.BatchError) as raised:
        sb.launch_job(_config(tmp_path), "drc-job", runner=runner)
    assert raised.value.code == "batch_launch_unknown"
    assert "drc-job may still start" in str(raised.value)
    assert "--attach" not in str(raised.value)


def test_split_submit_retains_unknown_jobs_on_next_invocation(
    tmp_path, monkeypatch, capsys
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    path = _write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--submit-only", "--format", "json"]
    for _ in range(2):
        runner.queue("--apply", timed_out())
    for _ in range(2):
        assert main(args) == 1
        error = _stderr_json(capsys)["error"]
        shards = json.loads((outdir / "batch-shards.json").read_text())["shards"]
        assert (
            error["code"] == "batch_launch_unknown"
            and error["job_id"] == shards[0]["job_id"]
        )
        assert all(
            s["state"] == "launching" and s["job_id"] in error["message"]
            for s in shards
        )
        assert "may still start" in error["message"]
        assert f"--attach {outdir}/batch-shards.json" in error["message"]
    assert len(runner.argvs_matching("--apply")) == 2


@pytest.mark.parametrize("confirmed", [False, True])
def test_applied_launch_timeout_reconciles_the_shard(
    tmp_path, monkeypatch, capsys, confirmed
):
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    jobs = iter(["klt-sim-first", "klt-sim-second"])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    runner.queue("launch --job klt-sim-second --apply", timed_out())
    if not confirmed:
        runner.queue("klt-sim-second/status.json", fake_completed(returncode=1))
    corners, _, _ = fleet()
    states = sorted(e["state"] for e in json.loads(manifest_path.read_text())["shards"])
    assert states == ["collected", "collected" if confirmed else "launching"]
    if confirmed:
        assert all(corner["status"] == "pass" for corner in corners)
    assert len(runner.argvs_matching("--apply")) == 2
    assert len(runner.argvs_matching("status --json")) == 1
    # "launching" (outcome unknown) is not counted as never-launched.
    assert "never launched" not in capsys.readouterr().err


def test_resume_keeps_submitted_shard_after_unconfirmed_launch(tmp_path, monkeypatch):
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    fleet()
    job = _unlaunch(manifest_path, 1, "submitted")
    runner.calls.clear()
    # Missing before launch, and still missing when the timed-out launch is checked.
    for _ in range(2):
        runner.queue(f"{job}/status.json", fake_completed(returncode=1))
    runner.queue("--apply", timed_out())
    runner.queue("status --json", fake_completed(json.dumps(inventory())))

    fleet(resume=True)

    assert [argv[3] for argv in runner.argvs_matching("--apply")] == [job]
    shard = json.loads(manifest_path.read_text())["shards"][1]
    assert (shard["job_id"], shard["state"]) == (job, "launching")

    # The fixture now serves the original job's finished status and outputs.
    runner.calls.clear()
    corners, _, env = fleet(resume=True)
    assert all(corner["status"] == "pass" for corner in corners)
    assert env["fleet"][1]["job_id"] == job
    assert json.loads(manifest_path.read_text())["shards"][1]["state"] == "collected"
    assert not runner.argvs_matching("--apply")


@pytest.mark.parametrize("split", [False, True], ids=["single", "split"])
def test_recovery_commands_escape_control_characters_on_the_text_line(
    tmp_path, monkeypatch, capsys, split
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("--apply", timed_out())
    runner.queue("status.json", fake_completed(returncode=1))
    folder = tmp_path / "a\x1bb"
    folder.mkdir()
    request = _request(folder, count=2 if split else 1, max_units_per_job=1)
    path = _write_request(folder, request)
    outdir = tmp_path / "out\nfolder"
    args = ["sim", str(path), "-o", str(outdir), "--format", "text"]
    if split:
        args.append("--submit-only")
    assert main(args) == 1
    stderr = capsys.readouterr().err
    assert "--job-status" in stderr and "a\\x1bb" in stderr
    assert "out\\nfolder" in stderr and "out\nfolder" not in stderr
    assert "\x1b" not in stderr


def test_job_finishing_between_the_two_probes_is_still_confirmed(tmp_path):
    runner = _FakeRunner()
    runner.queue("--apply", timed_out())
    listed = inventory(instance("i-fixture", "job-a", AT))
    running = {
        "status.json": fake_completed(returncode=1),
        "status --json": fake_completed(json.dumps(listed)),
    }
    finished = {
        "status.json": fake_completed(_status("done", job_id="job-a")),
        "status --json": fake_completed(json.dumps(inventory())),
    }
    # The first probe sees the job running, the second sees it finished.
    snapshots = iter([running, finished])

    def fleet(argv, timeout_s):
        line = " ".join(argv)
        for probe in running:
            if probe in line:
                return next(snapshots)[probe]
        return runner(argv, timeout_s)

    assert sb.launch_job(_config(tmp_path), "job-a", runner=fleet).allocated


def test_corner_shard_retry_never_suggests_cancelling_the_job(
    tmp_path, monkeypatch, capsys
):
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    jobs = iter(["klt-sim-first", "klt-sim-second"])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    runner.queue(
        "launch --job klt-sim-first --apply",
        fake_completed(returncode=75, stderr="no capacity in any of the pools"),
    )
    # The retry checks the refused job on both sides of an empty inventory.
    runner.queue("status --json", fake_completed(json.dumps(inventory())))
    for _ in range(2):
        runner.queue(
            "klt-sim-first/status.json",
            fake_completed(returncode=1, stderr="NoSuchKey"),
        )
    monkeypatch.setattr(sb, "_abortable_sleep", lambda _: runner.sleep)
    _write_body(tmp_path)
    path = _sharded_set_request(tmp_path, "corners.json")
    args = ["sim", path, "-o", str(tmp_path / "out"), "--format", "json"]
    assert main([*args, "--wait-for-capacity", "0", "--capacity-retries", "1"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["passed"] == 4
    assert len(runner.argvs_matching("--apply", "klt-sim-first")) == 2
    assert "capacity retry pass 1 of 1" in captured.err
    assert "--cancel" not in captured.err
    assert "replace <request>" not in captured.err


def test_corner_shard_recovery_command_collects_from_the_map(
    tmp_path, monkeypatch, capsys
):
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    jobs = iter(["klt-sim-first", "klt-sim-second"])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    runner.queue("launch --job klt-sim-second --apply", timed_out())
    runner.queue("klt-sim-second/status.json", fake_completed(returncode=1))
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [-40, 27]},
        measurements=[_SET_MEASUREMENT],
    )
    path = _write_request(tmp_path, request)
    outdir = tmp_path / "out"
    args = ["sim", str(path), "--hosts", "2", "--submit-only", "-o", str(outdir)]

    assert main([*args, "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == "klt-sim-second"
    assert "--job-status klt-sim-second" in error["message"]
    assert "--cancel klt-sim-second" in error["message"]
    command = shlex.split(re.search(r"collect with `([^`]+)`", error["message"])[1])
    assert command[:2] == ["klt", "sim"]
    manifest = outdir / "batch-shards.json"
    assert command[command.index("--attach") + 1] == str(manifest)
    saved = manifest.read_bytes()
    second = json.loads(saved)["shards"][1]
    assert second["state"] == "launching" and second["launch_outcome_unknown"] is True

    capped = [*args, "--max-concurrent-jobs", "1", "--format", "json"]
    assert main(capped) == 1
    assert _stderr_json(capsys)["error"]["code"] == "submit_only_concurrency_cap"
    assert manifest.read_bytes() == saved
    assert len(runner.argvs_matching("--apply")) == 2

    assert main([*command[1:], "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 2
    assert len(runner.argvs_matching("--apply")) == 2


@pytest.mark.parametrize("unknown", [0, 1])
def test_unknown_shard_outranks_a_capacity_refusal_in_either_order(
    tmp_path, monkeypatch, capsys, unknown
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    names = ["klt-sim-first", "klt-sim-second"]
    jobs = iter(names)
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    refused = names[1 - unknown]
    runner.queue(f"launch --job {names[unknown]} --apply", timed_out())
    runner.queue(
        f"launch --job {refused} --apply",
        fake_completed(returncode=75, stderr="no capacity in any of the pools"),
    )
    path = _write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--submit-only", "--format", "json"]

    assert main([*args, "--wait-for-capacity", "0"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    assert error["job_id"] == names[unknown]
    for flag in ("--job-status", "--cancel"):
        assert f"{flag} {names[unknown]}" in error["message"]
    assert f"--attach {outdir}/batch-shards.json" in error["message"]
    assert f"job {refused}): submitted (" in error["message"]
    shards = json.loads((outdir / "batch-shards.json").read_text())["shards"]
    assert shards[unknown]["state"] == "launching"
    assert shards[1 - unknown]["state"] == "submitted"
