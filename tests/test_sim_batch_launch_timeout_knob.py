"""``request.batch.launch_timeout_s`` (issue #11162) bounds each paid launch
command, on the recorded fleet transport only."""

import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shards as shards
from klayout_tools.cli import main
from klayout_tools.sim_batch_job_timeout import resolve_launch_timeout_s
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _SET_MEASUREMENT,
    _batch_request,
    _config,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_decks_batch_split import _request


class _TimedRunner(_FakeRunner):
    """Also records the timeout each launch command was given."""

    def __init__(self) -> None:
        super().__init__()
        self.paid: list[float] = []
        self.reports: list[float] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if argv[1:3] == ["launch", "--job"]:
            (self.paid if "--apply" in argv else self.reports).append(timeout_s)
        return super().__call__(argv, timeout_s)


def _corner_request(tmp_path, **batch):
    _write_body(tmp_path)
    request = _batch_request(tmp_path, measurements=[_SET_MEASUREMENT])
    request["batch"].update(batch)
    return request


def _sharded_corner_request(tmp_path, **batch):
    request = _corner_request(tmp_path, max_units_per_job=1, **batch)
    request["corners"] = {"temperature_c": [-40, 27]}
    return request


SHAPES = {
    "corner": (_corner_request, 1),
    "corner-shards": (_sharded_corner_request, 2),
    "deck": (lambda tmp_path, **batch: _request(tmp_path, count=1, **batch), 1),
    "deck-shards": (
        lambda tmp_path, **batch: _request(
            tmp_path, count=2, max_units_per_job=1, **batch
        ),
        2,
    ),
}


def _submit(tmp_path, request, *extra):
    path = _write_request(tmp_path, request)
    args = ["sim", str(path), "-o", str(tmp_path / "out"), "--submit-only"]
    return main([*args, "--format", "json", *extra])


@pytest.mark.parametrize("override", [None, 1800], ids=["default", "override"])
@pytest.mark.parametrize("shape", SHAPES)
def test_every_paid_launch_gets_the_value(tmp_path, monkeypatch, shape, override):
    runner = _install_fake_batch_transport(monkeypatch, runner=_TimedRunner())
    build, jobs = SHAPES[shape]
    batch = {} if override is None else {"launch_timeout_s": override}

    assert _submit(tmp_path, build(tmp_path, **batch)) == 0

    assert runner.paid == [900.0 if override is None else 1800.0] * jobs


def test_a_relaunch_after_a_capacity_wait_keeps_the_value(tmp_path, monkeypatch):
    runner = _install_fake_batch_transport(monkeypatch, runner=_TimedRunner())
    runner.queue("--apply", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL))
    request = _corner_request(tmp_path, launch_timeout_s=1800.5)

    assert _submit(tmp_path, request, "--wait-for-capacity", "7200") == 0

    assert runner.paid == [1800.5, 1800.5]


def test_a_wait_shorter_than_the_value_cuts_each_attempt_off(tmp_path, monkeypatch):
    """Issue #12243: the capacity wait is a deadline, so a longer per-launch
    limit gets only what is left of it."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_TimedRunner())
    runner.queue("--apply", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL))
    request = _corner_request(tmp_path, launch_timeout_s=1800.5)

    assert _submit(tmp_path, request, "--wait-for-capacity", "600") == 0

    first, second = runner.paid
    assert 0 < second < first <= 600.0


def test_the_launch_report_keeps_the_default(tmp_path):
    """The report-only form launches nothing, so the field leaves it alone."""
    runner = _TimedRunner()
    runner.queue("--profile", fake_completed("launch attempts: 0 of 2\n"))
    config = _config(tmp_path, launch_timeout_s=1800.0, max_launch_attempts=2)

    sb.launch_job(config, "job-a", runner=runner)

    assert (runner.reports, runner.paid) == ([900.0], [1800.0])


@pytest.mark.parametrize("shape", ["corner", "deck"])
def test_timeout_names_the_value_and_stays_launch_unknown(
    tmp_path, monkeypatch, capsys, shape
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_TimedRunner())
    runner.queue("--apply", subprocess.TimeoutExpired("provision", 1800))
    runner.queue("status.json", fake_completed(returncode=1))
    build, _ = SHAPES[shape]
    request = build(tmp_path, launch_timeout_s=1800)

    assert _submit(tmp_path, request, "--wait-for-capacity", "3600") == 1

    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    assert "launch timed out after 1800.0s" in error["message"]
    assert len(runner.paid) == 1


def test_a_retry_may_raise_the_value_after_a_timeout(tmp_path, monkeypatch, capsys):
    """The jobs already recorded stay this request's own: no fingerprint
    refusal, and no second paid launch."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_TimedRunner())
    for _ in range(2):
        runner.queue("--apply", subprocess.TimeoutExpired("provision", 900))
    build, _ = SHAPES["deck-shards"]
    errors = []
    for batch in ({}, {"launch_timeout_s": 3600}):
        assert _submit(tmp_path, build(tmp_path, **batch)) == 1
        errors.append(_stderr_json(capsys)["error"])

    assert [e["code"] for e in errors] == ["batch_launch_unknown"] * 2
    assert errors[0]["job_id"] == errors[1]["job_id"]
    assert len(runner.paid) == 2


@pytest.mark.parametrize(
    "digest",
    [shards.request_sha256, shards.corner_request_sha256],
    ids=["shard-map", "corner-receipt"],
)
def test_the_value_is_not_part_of_the_request_identity(digest):
    request = {"netlist": "body.spice", "batch": {"region": "us-east-1"}}
    raised = {
        **request,
        "batch": {**request["batch"], "launch_timeout_s": 1800},
    }
    assert digest(raised) == digest(request)


BAD = [0, -1, True, False, "900", None, [900], 86_401]


@pytest.mark.parametrize("value", BAD, ids=repr)
@pytest.mark.parametrize("shape", ["corner", "deck"])
@pytest.mark.parametrize("dry_run", [False, True], ids=["submit", "dry-run"])
def test_a_bad_value_is_refused_before_any_upload(
    tmp_path, monkeypatch, value, shape, dry_run
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_TimedRunner())
    build, _ = SHAPES[shape]
    path = _write_request(tmp_path, build(tmp_path, launch_timeout_s=value))

    with pytest.raises(sim.SimError, match="request.batch.launch_timeout_s"):
        sim.run_sim(str(path), backend="batch", dry_run=dry_run)

    assert not runner.argvs_matching("s3", "cp")
    assert not runner.paid


@pytest.mark.parametrize("value", [float("inf"), float("nan")], ids=repr)
def test_a_non_finite_value_is_refused(value):
    with pytest.raises(sim.SimError, match="positive number of seconds"):
        resolve_launch_timeout_s({"launch_timeout_s": value})


@pytest.mark.parametrize("value", [0.5, 900, 86_400])
def test_values_inside_the_range_are_accepted(value):
    assert resolve_launch_timeout_s({"launch_timeout_s": value}) == float(value)
