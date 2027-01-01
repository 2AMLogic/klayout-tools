"""``$KLT_BATCH_CAPACITY_WAIT_S``: an environment-wide default for the
capacity-wait budget of ``klt sim`` batch launches (issue #9930), for the
block harnesses that until now each passed ``--wait-for-capacity``.

Split from ``test_sim_batch_capacity_provenance`` (file-size ceiling), whose
single-job helper and fakes this reuses; the four-source precedence matrix,
the environment column included, lives there. Here: what the default *does*
-- waits, exhausts, is validated before any upload, and only when selected --
and what the report says about it, per launched shard under sharding.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.place_and_route_batch_job import PAR_IMAGE_PROFILES
from klayout_tools.sim_batch_capacity import CapacityWait
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from klayout_tools.sim_batch_plan import preflight_batch_request
from test_sim_batch import (
    _SET_MEASUREMENT,
    FAKE_BUCKET,
    _batch_request,
    _FakeClock,
    _FakeRunner,
    _grade_shard_reports,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_cancel import _CANCELLED_STDOUT, JOB
from test_sim_batch_capacity_provenance import (
    _done,
    _fleet_with_refusals,
    _on_clock,
    _run_single,
    _wait,
)
from test_sim_batch_capacity_retry import _lost
from test_sim_batch_fleet_status import inventory
from test_sim_commands import _approvals as commands_approvals
from test_sim_commands import _request as commands_request
from test_sim_decks import write_request
from test_sim_decks_batch_split import _install_and_fleet
from test_sim_decks_batch_split import _request as _deck_request
from test_sim_decks_batch_split import _run as _run_decks
from test_sim_job_status_requestless import _requestless_batch_env

_ENV = CAPACITY_WAIT_ENV


def _refused(refusals: int) -> _FakeRunner:
    """A runner answering a successful job, its first ``refusals`` launches
    refused for capacity."""
    return _done(_FakeRunner(), refusals=refusals)


# --------------------------------------------------------------------------- #
# Only the environment default set
# --------------------------------------------------------------------------- #


def test_the_environment_default_alone_waits_out_a_refusal(tmp_path, monkeypatch):
    clock = _FakeClock()
    runner = _refused(1)

    report = _run_single(tmp_path, monkeypatch, runner, clock, env="600")

    assert len(runner.argvs_matching("launch")) == 2
    assert clock.sleeps == [30.0]
    assert report["environment"]["remote"]["capacity_wait"] == _wait(
        requested_s=600.0, source="env", waited_s=30.0, attempts=1
    )


def test_the_environment_default_is_a_budget_not_an_order_to_keep_waiting(
    tmp_path, monkeypatch
):
    clock = _FakeClock()
    runner = _refused(10)

    with pytest.raises(sim.SimError) as excinfo:
        _run_single(tmp_path, monkeypatch, runner, clock, env="100")

    assert excinfo.value.code == "batch_no_capacity"
    assert clock.sleeps == [30.0, 60.0, 10.0]


def test_a_blank_environment_default_is_no_setting(tmp_path, monkeypatch):
    report = _run_single(tmp_path, monkeypatch, _refused(0), _FakeClock(), env="   ")

    assert report["environment"]["remote"]["capacity_wait"] == _wait()


def test_submit_only_waits_out_a_refusal(tmp_path, monkeypatch):
    clock = _FakeClock()
    runner = _refused(1)
    _on_clock(monkeypatch, clock)
    monkeypatch.setenv(_ENV, "600")
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))

    receipt = sim.run_sim(str(path), submit_only=True)

    assert receipt["job_id"]
    assert len(runner.argvs_matching("launch")) == 2
    assert clock.sleeps == [30.0]


# --------------------------------------------------------------------------- #
# An explicit zero elsewhere wins; an overridden default is never read
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "run_kwargs", [{"wait_s": 0}, {"flag": 0}], ids=["zero-request", "zero-flag"]
)
def test_an_explicit_zero_wins_over_the_environment_default(
    tmp_path, monkeypatch, run_kwargs
):
    # A refused launch is not retried: the environment's 600 s never applies.
    runner = _refused(1)

    with pytest.raises(sim.SimError) as excinfo:
        _run_single(
            tmp_path, monkeypatch, runner, _FakeClock(), env="600", **run_kwargs
        )

    assert excinfo.value.code == "batch_no_capacity"
    assert len(runner.argvs_matching("launch")) == 1


@pytest.mark.parametrize(
    ("run_kwargs", "expected_source"),
    [({"wait_s": 600}, "request"), ({"flag": 600}, "flag")],
    ids=["request-wins", "flag-wins"],
)
def test_an_overridden_environment_default_is_never_read(
    tmp_path, monkeypatch, run_kwargs, expected_source
):
    # Junk in the variable is beside the point once a budget was given: only
    # the value that gets selected is validated.
    report = _run_single(
        tmp_path,
        monkeypatch,
        _refused(0),
        _FakeClock(),
        env="not-a-number",
        **run_kwargs,
    )

    assert report["environment"]["remote"]["capacity_wait"]["source"] == expected_source


# --------------------------------------------------------------------------- #
# A selected default is validated before any upload
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad", ["six hundred", "-5", "nan", "inf", "1e400"], ids=lambda value: repr(value)
)
def test_a_malformed_environment_default_is_refused_before_any_upload(
    tmp_path, monkeypatch, bad
):
    runner = _refused(0)

    with pytest.raises(sim.SimError) as excinfo:
        _run_single(tmp_path, monkeypatch, runner, _FakeClock(), env=bad)

    assert str(excinfo.value) == (
        f"${_ENV} must be a non-negative number of seconds (got {bad!r})"
    )
    assert not runner.calls


def test_only_klt_sim_reads_the_environment_default(tmp_path, monkeypatch):
    monkeypatch.setenv(_ENV, "600")
    request = _batch_request(tmp_path)

    def resolved(**kwargs):
        return sb.resolve_batch_config(
            request, corner_count=1, timeout_s=30.0, check_runner=False, **kwargs
        )

    sim_config = resolved(for_launch=True)
    assert sim_config.capacity_wait_s == 600.0
    assert sim_config.capacity_wait == CapacityWait(600.0, "env")
    # Another verb's launch shares the resolver but not the vocabulary.
    for profiles in (None, PAR_IMAGE_PROFILES):
        other = resolved(for_launch=True, image_profiles=profiles)
        assert other.capacity_wait_s == 0.0
        assert other.capacity_wait == CapacityWait()


@pytest.mark.parametrize(
    ("args", "response", "field", "expected", "commands"),
    [
        # status.json, the job.json head and the terminal job's runner identity.
        (["--job-status", JOB], _status("done"), "state", "done", 3),
        (["--cancel", JOB], _CANCELLED_STDOUT, "state", "cancelled", 1),
        (["--list-jobs"], json.dumps(inventory()), "jobs", [], 1),
    ],
    ids=["status", "cancel", "list"],
)
def test_existing_job_commands_ignore_a_bad_default(
    tmp_path, monkeypatch, capsys, args, response, field, expected, commands
):
    runner = _FakeRunner()
    runner.default = fake_completed(response)
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    _requestless_batch_env(tmp_path, monkeypatch)
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    )
    monkeypatch.setenv(_ENV, "bad")

    assert main(["sim", *args, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)[field] == expected
    assert len(runner.calls) == commands
    if "--job-status" in args:
        assert len(runner.argvs_matching("/outputs/runner_identity.json -")) == 1


def test_attaching_to_an_existing_corner_job_ignores_a_bad_default(
    tmp_path, monkeypatch
):
    runner = _refused(0)
    original = _run_single(tmp_path, monkeypatch, runner, _FakeClock())
    job_id = original["environment"]["remote"]["job_id"]
    runner.calls.clear()
    monkeypatch.setenv(_ENV, "bad")

    report = sim.run_sim(str(tmp_path / "request.json"), attach_job_id=job_id)

    assert report["corners"] == original["corners"]
    assert report["environment"]["remote"]["job_id"] == job_id
    assert "capacity_wait" not in report["environment"]["remote"]
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize("max_units_per_job", [1, 2], ids=["split", "single"])
def test_attaching_to_existing_deck_jobs_ignores_a_bad_default(
    tmp_path, monkeypatch, max_units_per_job
):
    fleet = _install_and_fleet(monkeypatch)
    request = _deck_request(tmp_path, count=2, max_units_per_job=max_units_per_job)
    original = _run_decks(tmp_path, request)
    target = (
        str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
        if max_units_per_job == 1
        else next(iter(fleet.specs))
    )
    monkeypatch.setenv(_ENV, "bad")

    assert _run_decks(tmp_path, request, attach_job_id=target)["status"] == "pass"
    assert original["status"] == "pass"


def test_deck_batch_set_explicit_zero_overrides_a_bad_default(
    tmp_path, monkeypatch, capsys
):
    fleet = _install_and_fleet(monkeypatch)
    request = _deck_request(tmp_path, count=1)
    path = write_request(tmp_path, request)
    monkeypatch.setenv(_ENV, "bad")

    assert main(["sim", "--batch-set", str(path), "--wait-for-capacity", "0"]) == 0
    assert len(fleet.specs) == 1
    assert _ENV not in capsys.readouterr().err


def test_batch_set_dry_run_ignores_a_bad_default(tmp_path, monkeypatch, capsys):
    _write_body(tmp_path)
    corner = write_request(tmp_path, _batch_request(tmp_path), name="corner.json")
    deck = write_request(tmp_path, _deck_request(tmp_path), name="deck.json")
    outdir = tmp_path / "out"
    monkeypatch.setenv(_ENV, "bad")

    args = ["sim", "--batch-set", str(corner), str(deck), "--dry-run"]
    assert main([*args, "--format", "json", "-o", str(outdir)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [entry["status"] for entry in report["requests"]] == ["dry_run"] * 2
    assert not outdir.exists()


@pytest.mark.parametrize(
    ("state", "exit_code"), [("done", 0), ("cancelled", 4), ("running", 4)]
)
def test_batch_set_collection_validates_only_members_that_will_launch(
    tmp_path, monkeypatch, capsys, state, exit_code
):
    fleet = _install_and_fleet(monkeypatch)
    monkeypatch.setattr(
        sb, "_read_status", lambda config, job, _: fleet.poll(config, job)
    )
    outdir = tmp_path / "out"
    existing = write_request(
        tmp_path, _deck_request(tmp_path, count=2, max_units_per_job=1), "deck.json"
    )
    fresh = write_request(tmp_path, _deck_request(tmp_path, count=1), "fresh.json")
    args = ["sim", "--format", "json", "-o", str(outdir), "--batch-set", str(existing)]
    assert main(args) == 0
    original = json.loads(capsys.readouterr().out)["requests"][0]
    assert (outdir / "deck" / sb.BATCH_SHARDS_FILENAME).is_file()
    original_jobs = set(fleet.specs)
    assert len(original_jobs) == 2
    assert set(original["job_ids"]) == original_jobs
    original_ids = original["job_ids"]
    if state != "done":
        fleet.statuses[original_ids[1]] = {"state": state}
    submit = Mock(wraps=fleet.submit)
    launch = Mock(wraps=fleet.launch)
    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sb, "launch_job", launch)

    monkeypatch.setenv(_ENV, "bad")
    assert main([*args, str(fresh), "--collect-partial"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "batch_set_preflight_failed"
    assert str(fresh) in error["message"] and _ENV in error["message"]
    assert str(existing) not in error["message"]
    assert set(fleet.specs) == original_jobs
    assert not (outdir / "fresh").exists()

    assert main([*args, "--collect-partial"]) == exit_code
    collected = json.loads(capsys.readouterr().out)["requests"][0]
    assert collected["job_ids"] == original_ids
    assert {shard["job_id"]: shard["last_state"] for shard in collected["shards"]} == {
        original_ids[0]: "done",
        original_ids[1]: state,
    }
    manifest = json.loads((outdir / "set-manifest.json").read_text())
    assert manifest["requests"][0]["job_ids"] == original_ids
    assert set(fleet.specs) == original_jobs
    submit.assert_not_called()
    launch.assert_not_called()


_COMMAND_UNIT = {"id": "u1", "argv": ["sh", "-c", "true"]}


def test_batch_set_refuses_a_command_list_that_selects_a_bad_default_up_front(
    tmp_path, monkeypatch, capsys
):
    fleet = _install_and_fleet(monkeypatch)
    # The deck states its own budget, so only the command list reads the variable.
    deck = write_request(
        tmp_path, _deck_request(tmp_path, count=1, capacity_wait_s=0), "deck.json"
    )
    commands = write_request(tmp_path, {"commands": [_COMMAND_UNIT]}, "commands.json")
    outdir = tmp_path / "out"
    monkeypatch.setenv(_ENV, "bad")

    args = ["sim", "--format", "json", "-o", str(outdir), "--batch-set"]
    assert main([*args, str(deck), str(commands)]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "batch_set_preflight_failed"
    assert str(commands) in error["message"] and _ENV in error["message"]
    assert str(deck) not in error["message"]
    assert not fleet.specs
    assert not outdir.exists()  # no member output and no set-manifest.json


def test_command_list_preflight_validates_only_the_budget_a_launch_selects(
    tmp_path, monkeypatch
):
    own = write_request(
        tmp_path,
        {"commands": [_COMMAND_UNIT], "batch": {"capacity_wait_s": 0}},
        "own.json",
    )
    bare = write_request(tmp_path, {"commands": [_COMMAND_UNIT]}, "bare.json")
    monkeypatch.setenv(_ENV, "bad")

    assert preflight_batch_request(str(own)) == {}
    assert preflight_batch_request(str(bare), dry_run=True) == {}
    with pytest.raises(sim.SimError, match=_ENV):
        preflight_batch_request(str(bare))
    monkeypatch.setenv(_ENV, "600")
    assert preflight_batch_request(str(bare)) == {}


def _command_list_cli(tmp_path, monkeypatch, env, *extra, wait_s=None):
    """``klt sim`` on a one-unit command list whose launches are all refused
    for capacity, with ``$KLT_BATCH_CAPACITY_WAIT_S`` set to ``env``, and the
    fake clock it waited on. The request states no budget unless ``wait_s``
    does, so otherwise only the environment (or the flag) can give one."""
    clock = _FakeClock()
    monkeypatch.setattr(sb, "_run_subprocess", _refused(10))
    _on_clock(monkeypatch, clock)  # clears the variable: set it after
    monkeypatch.setenv(_ENV, env)
    request = json.loads(Path(commands_request(tmp_path)).read_text())
    request["batch"] = _batch_request(tmp_path)["batch"]
    if wait_s is not None:
        request["batch"]["capacity_wait_s"] = wait_s
    path = write_request(tmp_path, request, "commands-batch.json")
    argv = ["sim", str(path), "--backend", "batch", "--format", "json"]
    argv += ["--command-approvals", commands_approvals(tmp_path), *extra]
    return main(argv), clock


def test_a_command_list_that_outwaits_the_default_is_an_exit_four_report(
    tmp_path, monkeypatch, capsys
):
    code, clock = _command_list_cli(tmp_path, monkeypatch, "1")

    # The refusal is a failed unit in the report on stdout, never the exit-1
    # error envelope a corner sweep or deck list raises.
    assert code == 4
    assert clock.sleeps == [1.0]
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert report["units"][0]["diagnostics"][0]["code"] == "batch_no_capacity"


def test_a_command_lists_own_budget_overrides_the_default(
    tmp_path, monkeypatch, capsys
):
    # The request field is the command list's only override: even `0` forces
    # one attempt under a 600 s environment default, and a bad one is unread.
    for value in ("600", "bad"):
        code, clock = _command_list_cli(tmp_path, monkeypatch, value, wait_s=0)

        assert code == 4
        assert clock.sleeps == []
        report = json.loads(capsys.readouterr().out)
        assert report["units"][0]["diagnostics"][0]["code"] == "batch_no_capacity"


@pytest.mark.parametrize("value", ["600", "bad"])
def test_a_command_list_has_no_capacity_flag_to_override_the_default(
    tmp_path, monkeypatch, capsys, value
):
    flag = ("--wait-for-capacity", "0")
    code, clock = _command_list_cli(tmp_path, monkeypatch, value, *flag)

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "--wait-for-capacity does not apply to command-list" in error["message"]
    assert clock.sleeps == []


# --------------------------------------------------------------------------- #
# Sharded: one object per launched shard
# --------------------------------------------------------------------------- #


def test_each_launched_shard_reports_the_environment_default(tmp_path, monkeypatch):
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    monkeypatch.setenv(_ENV, "600")
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1]},
        measurements=[_SET_MEASUREMENT],
    )
    request["batch"].update(max_concurrent_jobs=1)
    _write_body(tmp_path)
    path = _write_request(tmp_path, request)

    report = sim.run_sim(str(path), hosts=2)

    assert len(runner.argvs_matching("launch", "--apply")) == 2
    fleet = report["environment"]["remote"]["fleet"]
    assert [entry["capacity_wait"] for entry in fleet] == [
        _wait(requested_s=600.0, source="env"),
        _wait(requested_s=600.0, source="env"),
    ]


def test_each_launched_shard_waits_on_its_own_share_of_the_environment_default(
    tmp_path, monkeypatch
):
    # One worker, the environment's 600 s: shard 0 is refused twice, shard 1
    # once. Each reports the same budget and its own wait.
    clock = _FakeClock()
    monkeypatch.setenv(_ENV, "600")
    _, _, (corners, _, environment) = _fleet_with_refusals(
        tmp_path, monkeypatch, clock, {0: 2, 1: 1}, hosts=2
    )

    assert _lost(corners) == [False, False]
    assert [entry["capacity_wait"] for entry in environment["fleet"]] == [
        _wait(requested_s=600.0, source="env", waited_s=90.0, attempts=2),
        _wait(requested_s=600.0, source="env", waited_s=30.0, attempts=1),
    ]
