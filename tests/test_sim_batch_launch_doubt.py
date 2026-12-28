"""The doubt about a timed-out paid launch outlives failed writes, missing job
contracts and later resumes (#10665). Every fleet call is faked.
"""

import contextlib
import json
import shlex
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_record, sim_batch_shard_map
from klayout_tools.cli import main
from klayout_tools.sim_batch_launch_seen import JobStillAtWork
from klayout_tools.sim_batch_refusal import batch_attach_command
from klayout_tools.sim_batch_transport import BatchCredentialError
from test_sim_batch import (
    _attach,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _shard_resume_fixture,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_launch_unknown_resume import (
    _deck_report,
    _Fleet,
    _number_jobs,
    _shards,
)
from test_sim_decks_batch_split import _request


def _cloud(monkeypatch):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    cloud = _Fleet(runner, sb._run_subprocess)
    monkeypatch.setattr(sb, "_run_subprocess", cloud)
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    _number_jobs(monkeypatch)
    cloud.timeouts.add("klt-sim-1")
    for job, deck in (("klt-sim-1", "d0"), ("klt-sim-2", "d1")):
        runner.outputs_by_job[job] = _deck_report(deck)
    return cloud


def _disk_full_once(monkeypatch, when):
    publish = sim_batch_shard_map._publish_batch_json

    def maybe_publish(path, document):
        if when(document):
            raise OSError(28, "No space left on device")
        publish(path, document)

    monkeypatch.setattr(sim_batch_shard_map, "_publish_batch_json", maybe_publish)


def _deck_args(tmp_path, count=1, **knobs):
    path = _write_request(tmp_path, _request(tmp_path, count=count, **knobs))
    return ["sim", str(path), "-o", str(tmp_path / "out"), "--format", "json"]


def _receipt(tmp_path):
    return json.loads((tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).read_text())


def _age_receipt(tmp_path):
    receipt = {**_receipt(tmp_path), "launch_started_at": "2020-01-01T00:00:00+00:00"}
    (tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))


@pytest.mark.parametrize("submit_only", [False, True])
def test_writes_failing_after_the_paid_timeout_keep_the_doubt(
    tmp_path, monkeypatch, capsys, submit_only
):
    cloud = _cloud(monkeypatch)
    _disk_full_once(monkeypatch, lambda document: bool(cloud.launched()))
    args = _deck_args(tmp_path)

    assert main([*args, "--submit-only"] if submit_only else args) == 1
    error = _stderr_json(capsys)["error"]
    assert (error["code"], error["job_id"]) == ("batch_launch_unknown", "klt-sim-1")
    assert _receipt(tmp_path)["launch_outcome_unknown"] is True

    _age_receipt(tmp_path)
    assert main([*args, "--resume"]) == 1
    assert _stderr_json(capsys)["error"]["code"] == "batch_launch_unknown"
    assert cloud.launched() == ["klt-sim-1"]


def test_an_unrecordable_shard_launch_is_never_paid(tmp_path, monkeypatch):
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    _disk_full_once(
        monkeypatch,
        lambda document: any(
            row.get("launch_outcome_unknown") for row in document.get("shards", [])
        ),
    )
    corners, _, _ = fleet()
    assert not runner.argvs_matching("--apply")
    assert {corner["status"] for corner in corners} == {"error"}


def test_a_listed_job_with_no_contract_is_not_replaced(tmp_path, monkeypatch, capsys):
    cloud = _cloud(monkeypatch)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    args = ["sim", str(path), "-o", str(tmp_path / "out"), "--format", "json"]
    assert main(args) == 1
    capsys.readouterr()

    cloud.listed = ["klt-sim-1"]
    monkeypatch.setattr(sb, "job_exists", lambda *args, **kwargs: False)
    for _ in range(2):
        assert main([*args, "--resume"]) != 0
        assert "klt-sim-1" in capsys.readouterr().err
        assert cloud.launched() == ["klt-sim-1"]


def test_an_unconfirmed_deck_job_keeps_its_concurrency_slot(
    tmp_path, monkeypatch, capsys
):
    cloud = _cloud(monkeypatch)
    args = _deck_args(tmp_path, max_concurrent_jobs=1)
    assert main(args) == 1
    capsys.readouterr()
    _age_receipt(tmp_path)

    request = json.loads((tmp_path / args[1]).read_text())
    other = _request(tmp_path, count=2, max_concurrent_jobs=1)["decks"][1]
    _write_request(tmp_path, {**request, "decks": [other]})
    cloud.listed = ["klt-sim-1"]
    assert main([*args, "--resume"]) != 0
    assert "batch_concurrency_held" in "".join(capsys.readouterr())
    assert cloud.launched() == ["klt-sim-1"]


def test_an_interrupted_deck_job_is_confirmed_and_then_replaced(
    tmp_path, monkeypatch, capsys
):
    cloud = _cloud(monkeypatch)
    monkeypatch.setattr(sb.time, "sleep", lambda seconds: None)
    args = _deck_args(tmp_path, interrupted_grace_s=0.01, poll_interval_s=0.0)
    assert main(args) == 1
    capsys.readouterr()

    cloud.states.update({"klt-sim-1": "interrupted", "klt-sim-2": "done"})
    cloud.runner.outputs_by_job["klt-sim-2"] = _deck_report("d0")
    assert main([*args, "--resume"]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 1
    assert cloud.launched() == ["klt-sim-1", "klt-sim-2"]


def test_a_finished_deck_job_releases_an_edited_deck(tmp_path, monkeypatch, capsys):
    cloud = _cloud(monkeypatch)
    args = _deck_args(tmp_path)
    assert main(args) == 1
    capsys.readouterr()

    deck = tmp_path / json.loads((tmp_path / args[1]).read_text())["decks"][0]["deck"]
    deck.write_text(deck.read_text() + "* edited\n")
    cloud.states.update({"klt-sim-1": "done", "klt-sim-2": "done"})
    cloud.runner.outputs_by_job["klt-sim-2"] = _deck_report("d0")
    assert main([*args, "--resume"]) == 0
    assert cloud.launched() == ["klt-sim-1", "klt-sim-2"]


def test_the_printed_recovery_command_restores_control_characters():
    request = "dir\twith 'quotes'\n/é\\request.json"
    command = batch_attach_command(request, "klt-sim-1", {"artifacts_dir": "o\x1bt"})
    assert command.isprintable()
    echoed = subprocess.run(
        ["bash", "-c", f"printf '%s\\0' {command}"], capture_output=True, check=True
    )
    argv = echoed.stdout.decode().split("\0")[:-1]
    assert argv == shlex.split("klt sim") + [request, "--attach", "klt-sim-1"] + [
        "--hosts",
        "1",
        "-o",
        "o\x1bt",
    ]


@pytest.mark.parametrize("submit_only", [False, True])
def test_split_deck_map_keeps_the_doubt_when_later_writes_fail(
    tmp_path, monkeypatch, capsys, submit_only
):
    cloud = _cloud(monkeypatch)
    cloud.states["klt-sim-2"] = "done"  # the sibling, when it launches
    full = [True]
    _disk_full_once(
        monkeypatch, lambda document: full and "klt-sim-1" in cloud.launched()
    )
    args = _deck_args(tmp_path, count=2, max_units_per_job=1)
    assert main([*args, "--submit-only"] if submit_only else args) != 0
    capsys.readouterr()
    rows = _shards(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    (row,) = [row for row in rows if row["job_id"] == "klt-sim-1"]
    assert row["launch_outcome_unknown"] is True

    full.clear()
    assert main([*args, "--resume"]) != 0
    # One paid call per deck at most: neither run replaced the timed-out job.
    assert cloud.launched().count("klt-sim-1") == 1 and len(cloud.launched()) <= 2


def test_ctrl_c_during_a_deck_launch_leaves_no_doubt(tmp_path, monkeypatch):
    """A caught interrupt is a recorded outcome, so ``--resume`` may still age
    the job out. Only a killed client, which records none, never does."""
    cloud = _cloud(monkeypatch)

    def interrupted(argv, timeout_s):
        if "--apply" in argv:
            raise KeyboardInterrupt
        return cloud(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", interrupted)
    with contextlib.suppress(KeyboardInterrupt):
        main(_deck_args(tmp_path))

    receipt = _receipt(tmp_path)
    assert receipt["launch_state"] == "launching"
    assert receipt.get("launch_outcome_unknown") is None


def test_attach_unknown_job_id_is_a_coded_error(tmp_path):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=1, stderr="404"))

    with pytest.raises(sb.BatchError, match="no batch job 'job-1'") as excinfo:
        _attach(tmp_path, runner)
    assert excinfo.value.code == sb.BATCH_UNKNOWN_JOB_CODE
    assert not isinstance(excinfo.value, JobStillAtWork)
    # A missing job.json does not prove nothing is running (#10665), so the
    # inventory and then the status are read once each. Nothing is launched.
    assert _probe_order(runner) == ["job.json", "inventory", "status.json"]
    assert runner.argvs_matching("launch") == []


def _probe_order(runner):
    names = {"job.json": "job.json", "status --json": "inventory"}
    names["status.json"] = "status.json"
    return [
        name
        for argv in runner.calls
        for needle, name in names.items()
        if needle in " ".join(argv)
    ]


@pytest.mark.parametrize("state", ["pending", "running", "interrupted"])
def test_attach_to_job_at_work_with_no_contract_keeps_it(tmp_path, state):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=1, stderr="404"))
    runner.queue("status.json", fake_completed(_status(state)))

    with pytest.raises(JobStillAtWork, match="--cancel job-1") as excinfo:
        _attach(tmp_path, runner)
    assert excinfo.value.code == sb.BATCH_UNKNOWN_JOB_CODE
    assert runner.argvs_matching("launch") == []


def test_attach_probe_credential_failure_is_not_an_unknown_job(tmp_path):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=1, stderr="404"))
    runner.queue(
        "status.json",
        fake_completed(returncode=255, stderr="Unable to locate credentials"),
    )

    with pytest.raises(BatchCredentialError):
        _attach(tmp_path, runner)
    assert runner.argvs_matching("launch") == []
