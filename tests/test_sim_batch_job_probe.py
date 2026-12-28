"""The ``job.json`` existence probe behind ``--attach`` and shard-resume
reconciliation (issue #5613): one ``head-object`` probe where a 404 means "no
such job" and every other failure is a transport error, never "never
submitted". Kept apart from test_sim_batch.py, which sits at its size ceiling."""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch_job_lookup,
    sim_batch_reattach,
    sim_batch_transport,
)
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _attach,
    _config,
    _FakeRunner,
    _launches,
    _poll_with_clock,
    _receipt_job_kwargs,
    _shard_resume_fixture,
    _split_runner,
    _status,
)
from test_sim_batch_async import _launch_dies_on, _submit_shards
from test_sim_batch_resume_harvest_run import _harvest_run_fixture
from test_sim_batch_resume_interrupted import _one_job_resume_fixture
from test_sim_batch_resume_running_shard import _abandoned, _Fleet, _unit
from test_sim_decks import batch_deck_request, write_stub_engine
from test_sim_decks_batch_split import _run as run_decks

_ACCESS_DENIED = (
    "An error occurred (AccessDenied) when calling the HeadObject operation: "
    "Access Denied"
)
_THROTTLED = (
    "An error occurred (SlowDown) when calling the HeadObject operation "
    "(reached max retries: 4): Please reduce your request rate."
)
_EXPIRED = "An error occurred (ExpiredToken): The provided token has expired."
_EXPIRED_GET_OBJECT = (
    "An error occurred (ExpiredToken) when calling the GetObject operation"
)


@pytest.fixture
def runner(monkeypatch):
    fake = _FakeRunner()
    monkeypatch.setattr(sim_batch_transport, "sleep", fake.sleep)
    return fake


@pytest.mark.parametrize("stderr", [_ACCESS_DENIED, _THROTTLED])
def test_attach_reports_a_non_404_probe_failure_as_a_transport_error(tmp_path, stderr):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=255, stderr=stderr))

    with pytest.raises(sb.BatchError) as excinfo:
        _attach(tmp_path, runner)

    assert stderr in str(excinfo.value)
    assert "never submitted" not in str(excinfo.value)
    assert excinfo.value.code == sim_batch_job_lookup.BATCH_JOB_LOOKUP_FAILED_CODE
    assert runner.argvs_matching("status.json") == []
    assert runner.argvs_matching("launch") == []


def test_attach_reports_expired_probe_credentials_with_a_refresh_hint(tmp_path):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=255, stderr=_EXPIRED))

    with pytest.raises(sb.BatchError) as excinfo:
        _attach(tmp_path, runner)

    assert excinfo.value.code == sb.BATCH_LAUNCH_CREDENTIALS_CODE
    message = str(excinfo.value)
    assert "Refresh the credentials for the configured AWS profile" in message
    assert _EXPIRED not in message
    assert "never submitted" not in message
    assert runner.argvs_matching("status.json") == []
    assert runner.argvs_matching("launch") == []


def test_expired_credentials_on_prelaunch_status_probe_stop_reattach(tmp_path, runner):
    runner.queue(
        "/status.json", fake_completed(returncode=255, stderr=_EXPIRED_GET_OBJECT)
    )
    kwargs = _receipt_job_kwargs(
        tmp_path, runner, attach=True, launch_if_unlaunched=True
    )
    with pytest.raises(sb.BatchError) as error:
        sim_batch_reattach._try_reattach_job(
            lambda: sb._run_batch_job(**kwargs), job_id="job-1"
        )
    assert error.value.code == sb.BATCH_LAUNCH_CREDENTIALS_CODE
    assert len(runner.argvs_matching("/status.json")) == 1
    assert not runner.argvs_matching("--apply") and not runner.argvs_matching("/inputs")


@pytest.fixture(
    params=[
        "Error when retrieving credentials from Ec2InstanceMetadata",
        _EXPIRED_GET_OBJECT,
    ],
    ids=["imds", "expired"],
)
def failed_read(request):
    return fake_completed(returncode=255, stderr=request.param)


def test_poll_retries_credential_read_on_its_own_clock(tmp_path, runner, failed_read):
    runner.queue("status.json", fake_completed(_status("running")))
    runner.queue("status.json", failed_read)
    runner.queue("status.json", fake_completed(_status("done")))
    result = _poll_with_clock(tmp_path, runner, poll_timeout_s=20)
    assert result["state"] == "done"
    assert len(runner.argvs_matching("status.json")) == 3 and runner.sleeps == []


def test_unreadable_poll_preserves_interrupted_clock(tmp_path, runner, failed_read):
    runner.queue("status.json", fake_completed(_status("interrupted")))
    runner.queue("status.json", failed_read)
    runner.queue("status.json", failed_read)
    runner.queue("status.json", fake_completed(_status("interrupted")))
    with pytest.raises(sb.BatchJobInterrupted) as error:
        _poll_with_clock(tmp_path, runner, interrupted_grace_s=20)
    assert error.value.last_state == "interrupted" and error.value.interrupted_s == 30
    assert len(runner.argvs_matching("status.json")) == 4 and runner.sleeps == []


def test_persistent_credential_failure_respects_poll_timeout(
    tmp_path, runner, failed_read
):
    runner.default = failed_read
    with pytest.raises(sb.BatchPollTimeout) as error:
        _poll_with_clock(tmp_path, runner, poll_timeout_s=20)
    assert error.value.last_state is None
    assert len(runner.argvs_matching("status.json")) == 3 and runner.sleeps == []


@pytest.mark.parametrize(
    "stderr",
    [
        "404",
        "404 Not Found",
        "NoSuchKey",
        "aws: [ERROR]: An error occurred (404) when calling the HeadObject operation "
        "(reached max retries: 0): Not Found",
        "An error occurred (NotFound) when calling the HeadObject operation: Not Found",
        "An error occurred (404) when calling the HeadObject operation: Not Found",
        "An error occurred (NoSuchKey) when calling the HeadObject operation",
    ],
)
def test_attach_still_reports_a_404_as_an_unknown_job(tmp_path, stderr):
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=254, stderr=stderr))

    with pytest.raises(sb.BatchError, match="never submitted") as excinfo:
        _attach(tmp_path, runner)

    assert excinfo.value.code == sb.BATCH_UNKNOWN_JOB_CODE


@pytest.mark.parametrize("job_id", ["a" * 32, "a" * 12 + "404" + "a" * 17])
def test_job_id_in_connection_error_does_not_imply_a_missing_object(tmp_path, job_id):
    detail = (
        "aws: [ERROR]: Connect timeout on endpoint URL: "
        f'"http://127.0.0.1:8080/example/jobs/{job_id}/job.json"'
    )
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=255, stderr=detail))
    with pytest.raises(sb.BatchError) as error:
        sb.job_exists(_config(tmp_path), job_id, runner=runner)
    assert detail in str(error.value)


def test_job_exists_uses_the_service_code_even_when_detail_mentions_a_missing_key(
    tmp_path,
):
    detail = "An error occurred (403) when calling the HeadObject operation: Not Found"
    runner = _FakeRunner()
    runner.queue("job.json", fake_completed(returncode=254, stderr=detail))
    with pytest.raises(sb.BatchError) as error:
        sb.job_exists(_config(tmp_path), "job-1", runner=runner)
    assert detail in str(error.value)


def test_job_exists_probes_with_head_object_not_a_body_download(tmp_path):
    runner = _FakeRunner()

    assert sb.job_exists(_config(tmp_path), "job-1", runner=runner) is True

    (argv,) = runner.calls
    assert argv[argv.index("s3api") + 1] == "head-object"
    assert argv[argv.index("--key") + 1] == "jobs/job-1/job.json"
    assert "cp" not in argv


def test_job_exists_probe_is_bounded_to_a_metadata_lookup(tmp_path):
    seen: list[float] = []

    def run(argv, timeout_s):
        seen.append(timeout_s)
        return fake_completed()

    sb.job_exists(_config(tmp_path), "job-1", runner=run)

    assert seen == [60.0]


@pytest.mark.parametrize("stdout", ["", "not json", "[1, 2]"])
def test_job_exists_counts_any_successful_head_as_existing(tmp_path, stdout):
    runner = _FakeRunner()
    runner.default = fake_completed(stdout)

    assert sb.job_exists(_config(tmp_path), "job-1", runner=runner) is True


@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(cmd="aws", timeout=60.0), OSError("aws not found")],
)
def test_job_exists_raises_on_a_probe_timeout_or_spawn_failure(tmp_path, error):
    runner = _FakeRunner()
    runner.queue("job.json", error)

    with pytest.raises(sb.BatchError, match="job.json"):
        sb.job_exists(_config(tmp_path), "job-1", runner=runner)


def test_shard_resume_does_not_resubmit_a_pending_shard_on_a_throttled_probe(
    tmp_path, monkeypatch
):
    """A throttled ``job.json`` probe is no evidence the upload never happened:
    treating it as absent would mint a second, billed submission."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _launch_dies_on(monkeypatch, nth=2)
    with pytest.raises(sim.SimError):
        _submit_shards(tmp_path)
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    before = json.loads(path.read_text())["shards"]
    assert [e["state"] for e in before] == ["launched", "submitted", "pending"]

    monkeypatch.undo()
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    submits: list[str] = []
    real_submit = sb.submit_job

    def _spy(config, job_id, spec, **kwargs):
        submits.append(job_id)
        return real_submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", _spy)
    runner.queue("job.json", fake_completed(returncode=254, stderr=_THROTTLED))

    with pytest.raises(sim.SimError, match="SlowDown") as excinfo:
        _submit_shards(tmp_path)

    assert "never submitted" not in str(excinfo.value)
    assert submits == []
    # Shard 1 is legitimately launched on the way; the pending shard is untouched.
    after = json.loads(path.read_text())["shards"]
    assert after[2] == before[2]
    assert after[2]["state"] == "pending"


# --------------------------------------------------------------------------- #
# --resume: a job that cannot be looked up is not a missing one (issue #10605)
# --------------------------------------------------------------------------- #

_LOOKUP_FAILED = sim_batch_job_lookup.BATCH_JOB_LOOKUP_FAILED_CODE
_MISSING = "An error occurred (404) when calling the HeadObject operation: Not Found"


@pytest.fixture(
    params=[
        (_THROTTLED, _LOOKUP_FAILED),
        (_ACCESS_DENIED, _LOOKUP_FAILED),
        (subprocess.TimeoutExpired(cmd="aws", timeout=60.0), _LOOKUP_FAILED),
        (
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            _LOOKUP_FAILED,
        ),
        (_EXPIRED, sb.BATCH_LAUNCH_CREDENTIALS_CODE),
    ],
    ids=["throttled", "denied", "timeout", "decode", "credentials"],
)
def failed_lookup(request):
    """A failed ``job.json`` lookup and the ``error.code`` it is reported with."""
    stderr, code = request.param
    if isinstance(stderr, Exception):
        return stderr, code
    return fake_completed(returncode=254, stderr=stderr), code


def _shards(path):
    return json.loads(path.read_text())["shards"]


def test_single_job_resume_stops_when_the_lookup_fails(
    tmp_path, monkeypatch, failed_lookup
):
    failure, code = failed_lookup
    runner, run, receipt = _one_job_resume_fixture(tmp_path, monkeypatch)
    run()
    recorded = receipt.read_text()
    job_id = json.loads(recorded)["job_id"]
    runner.queue(f"{job_id}/job.json", failure)

    with pytest.raises(sim.SimError) as error:
        run(resume=True)

    assert error.value.code == code
    assert job_id in str(error.value) and "--resume" in str(error.value)
    assert len(_launches(runner)) == 1
    assert receipt.read_text() == recorded

    _, _, environment = run(resume=True)
    assert environment["job_id"] == job_id
    assert len(_launches(runner)) == 1


def test_single_job_resume_submits_a_confirmed_missing_job_once(tmp_path, monkeypatch):
    runner, run, receipt = _one_job_resume_fixture(tmp_path, monkeypatch)
    run()
    gone = json.loads(receipt.read_text())["job_id"]
    runner.queue(f"{gone}/job.json", fake_completed(returncode=254, stderr=_MISSING))

    _, _, environment = run(resume=True)

    assert len(_launches(runner)) == 2
    assert environment["job_id"] != gone
    assert json.loads(receipt.read_text())["job_id"] == environment["job_id"]


def test_shard_reattach_reports_the_shard_lost_when_the_lookup_fails(
    tmp_path, monkeypatch, failed_lookup
):
    failure, _ = failed_lookup
    runner, fleet, path = _shard_resume_fixture(tmp_path, monkeypatch)
    fleet()
    before = _shards(path)
    job_id = before[1]["job_id"]
    runner.queue(f"{job_id}/job.json", failure)

    corners, _, environment = fleet(resume=True)

    assert len(_launches(runner)) == 2
    assert [c["status"] for c in corners] == ["pass", "pass", "error", "error"]
    assert all(job_id in c["diagnostics"][0]["message"] for c in corners[2:])
    assert environment["fleet"][1] is None
    assert _shards(path) == before

    corners, _, environment = fleet(resume=True)
    assert [c["status"] for c in corners] == ["pass"] * 4
    assert environment["fleet"][1]["job_id"] == job_id
    assert len(_launches(runner)) == 2


def _launched_run(tmp_path, monkeypatch, *, hosts, units):
    """A ``run_sim`` sweep whose client gave up polling: every shard is
    launched and none is collected. Its jobs are ``done`` from then on."""
    supplies = tuple(1.0 + step / 10 for step in range(units))
    runner, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=False, supplies=supplies, hosts=hosts
    )
    request = tmp_path / "request.json"
    document = json.loads(request.read_text())
    document["batch"]["poll_timeout_s"] = 0.01
    request.write_text(json.dumps(document))
    runner.default = fake_completed(_status("running"))
    run()
    runner.default = fake_completed(_status("done"))
    path = artifacts / sb.BATCH_SHARDS_FILENAME
    assert [e["state"] for e in _shards(path)] == ["launched"] * hosts
    return runner, run, path


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize("units", [4, 2], ids=["resplit", "one-unit-left"])
def test_run_sim_resume_launches_nothing_for_a_finished_shard_it_cannot_look_up(
    tmp_path, monkeypatch, failed_lookup, units
):
    """The harvest reads the map before dispatch. Its other shard is reused, so
    a dispatch would split the remaining units anew and not find their job."""
    failure, code = failed_lookup
    if code != sb.BATCH_LAUNCH_CREDENTIALS_CODE:
        code = "lost_shard"
    runner, run, path = _launched_run(tmp_path, monkeypatch, hosts=2, units=units)
    before = _shards(path)
    job_id = before[1]["job_id"]
    runner.queue(f"{job_id}/job.json", failure)

    report = run(resume=True)

    assert len(_launches(runner)) == 2
    half = units // 2
    statuses = [c["status"] for c in report["corners"]]
    assert statuses == ["pass"] * half + ["error"] * half
    for corner in report["corners"][half:]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == code
        assert job_id in diagnostic["message"]
    assert report["environment"]["remote"]["resumable"] is True
    assert report["environment"]["resume"]["resumed_corners"] == half
    after = _shards(path)
    assert after[0]["state"] == "collected" and after[1] == before[1]

    report = run(resume=True)
    assert [c["status"] for c in report["corners"]] == ["pass"] * units
    assert len(_launches(runner)) == 2


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_run_sim_resume_keeps_a_running_shard_when_a_finished_one_is_unreadable(
    tmp_path, monkeypatch
):
    fleet = _Fleet(tmp_path, monkeypatch, units=6, hosts=3)
    _abandoned(fleet)
    running = fleet.job(_unit(2), _unit(3))
    unreadable = fleet.job(_unit(4), _unit(5))
    before = fleet.entry(unreadable)
    fleet.scripts[running] = ["running", "done"]
    fleet.runner.queue(
        f"{unreadable}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
    )

    report = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == 3
    assert [c["status"] for c in report["corners"]] == ["pass"] * 4 + ["error"] * 2
    assert fleet.reads[running] == 2
    for corner in report["corners"][4:]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert unreadable in diagnostic["message"]
    after = fleet.entry(unreadable)
    assert after == {**before, "index": after["index"]}

    retry = fleet.run(resume=True)
    assert [c["status"] for c in retry["corners"]] == ["pass"] * 6
    assert len(_launches(fleet.runner)) == len(fleet.submitted) == 3


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize(("units", "missing_index"), [(2, 1), (4, 0), (4, 1)])
def test_run_sim_resume_submits_a_confirmed_missing_shard_once(
    tmp_path, monkeypatch, units, missing_index
):
    fleet = _Fleet(tmp_path, monkeypatch, units=units, hosts=2)
    _abandoned(fleet)
    missing = fleet.read_map()["shards"][missing_index]
    fleet.absent.add(missing["job_id"])

    report = fleet.run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * units
    assert len(_launches(fleet.runner)) == 3
    assert fleet.submitted[2:] == [missing["units"]]
    assert fleet.job(*missing["units"]) != missing["job_id"]


def test_deck_list_attach_names_the_job_when_the_lookup_fails(tmp_path, monkeypatch):
    write_stub_engine(tmp_path)
    job_id = "klt-sim-recorded"
    runner = _FakeRunner()
    runner.queue(
        f"{job_id}/job.json", fake_completed(returncode=254, stderr=_THROTTLED)
    )
    monkeypatch.setattr(sb, "_run_subprocess", runner)

    with pytest.raises(sim.SimError) as error:
        run_decks(tmp_path, batch_deck_request(tmp_path), attach_job_id=job_id)

    assert error.value.code == _LOOKUP_FAILED
    assert job_id in str(error.value) and "SlowDown" in str(error.value)
    assert not runner.argvs_matching("status.json") and not _launches(runner)
