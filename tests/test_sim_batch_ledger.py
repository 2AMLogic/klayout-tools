"""The batch job ledger a ``klt`` process writes under ``$KLT_BATCH_JOB_LEDGER``
(issue #11686): every fleet job it publishes, with the runner identity its own
collection observed, kept outside whatever scratch directory a wrapper
deletes. The attestation that reads it is ``test_signoff_attest_batch_jobs``.

Every test runs against a fake fleet (``test_sim_batch``'s command runner or
the fake bucket); nothing reaches ``aws`` or S3.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_ledger as ledger
from test_sim_batch import (
    _CLIENT_VERSION,
    FAKE_BUCKET,
    _batch_request,
    _config,
    _corner_points,
    _FakeRunner,
    _identity,
    _install_fake_batch_transport,
    _measurements_spec,
    _pin_client_version,
    _provision_script,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _setup, _submit, _submit_shards
from test_sim_commands import CLIENT_VERSION, _approvals, _request, _unit_outputs
from test_sim_commands import fake as fake  # a fixture
from test_sim_commands import no_local_run as no_local_run  # a fixture
from test_sim_decks import write_stub_engine
from test_sim_decks_batch_split import _install as _install_deck_fleet
from test_sim_decks_batch_split import (
    _MultiFleet,
    _run,
)
from test_sim_decks_batch_split import (
    _request as _deck_request,
)


@pytest.fixture(autouse=True)
def _fresh_ledger(tmp_path, monkeypatch):
    """A host that sets the variable must not leak it into other tests, and
    the published-job memory is per process: reset it around every test."""
    monkeypatch.delenv(ledger.LEDGER_ENV, raising=False)
    ledger.reset()
    directory = tmp_path / "ledger"
    directory.mkdir()
    yield directory
    ledger.reset()


def _record(monkeypatch, directory: Path) -> Path:
    monkeypatch.setenv(ledger.LEDGER_ENV, str(directory))
    return directory


def _jobs(directory: Path) -> list[dict]:
    return ledger.read(str(directory))


def _done_runner(identity: str | None = _CLIENT_VERSION) -> _FakeRunner:
    """A fleet whose one job finishes ``done``; with ``runner_identity.json``
    naming ``identity`` when one is given, without the file when not."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    if identity is not None:
        runner.outputs["runner_identity.json"] = _identity(identity)
    return runner


# --------------------------------------------------------------------------- #
# Corner jobs: published at submit, observed at collection
# --------------------------------------------------------------------------- #


def test_a_corner_job_is_recorded_with_the_runner_its_collection_observed(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _done_runner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _record(monkeypatch, _fresh_ledger)

    report = sim.run_sim(str(path))

    remote = report["environment"]["remote"]
    assert remote["job_id"].startswith("klt-sim-")
    assert _jobs(_fresh_ledger) == [
        {
            "job_id": remote["job_id"],
            "unit_count": 1,
            "runner_klt_version": _CLIENT_VERSION,
            "runner_compatibility": "match",
            "client_klt_version": _CLIENT_VERSION,
        }
    ]
    text = (_fresh_ledger / ledger.LEDGER_FILENAME).read_text()
    assert FAKE_BUCKET not in text
    assert str(tmp_path) not in text  # no path either


def test_the_job_is_in_the_ledger_before_it_is_launched_and_collected(
    tmp_path, monkeypatch, _fresh_ledger
):
    """A client killed later (a declared command's timeout) keeps the entry:
    it is written when ``job.json`` is published, not when the run ends."""
    _pin_client_version(monkeypatch)
    runner = _done_runner()
    seen: list[list[dict]] = []

    def _die_at_launch(argv, timeout_s):
        if "launch" in argv and "--apply" in argv:
            seen.append(_jobs(_fresh_ledger))
            raise KeyboardInterrupt
        return runner(argv, timeout_s)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", _die_at_launch)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _record(monkeypatch, _fresh_ledger)

    with pytest.raises(KeyboardInterrupt):
        sim.run_sim(str(path))

    assert seen == [
        [
            {
                "job_id": seen[0][0]["job_id"],
                "unit_count": 1,
                "runner_klt_version": None,
                "runner_compatibility": None,
                "client_klt_version": None,
            }
        ]
    ]
    assert seen[0][0]["job_id"].startswith("klt-sim-")


def test_an_older_runner_is_reported_as_it_printed_itself(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _done_runner("0.4.2")
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _record(monkeypatch, _fresh_ledger)

    sim.run_sim(str(path))

    [job] = _jobs(_fresh_ledger)
    assert job["runner_klt_version"] == "0.4.2"
    assert job["client_klt_version"] == _CLIENT_VERSION
    assert job["runner_compatibility"] == "mismatch"


def test_a_runner_that_reported_no_version_is_unknown_never_the_clients(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _done_runner(identity=None)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _record(monkeypatch, _fresh_ledger)

    sim.run_sim(str(path))

    [job] = _jobs(_fresh_ledger)
    assert job["runner_klt_version"] is None
    assert job["runner_compatibility"] == "unknown"
    assert job["client_klt_version"] == _CLIENT_VERSION


def test_a_failed_job_keeps_its_entry_and_the_identity_its_outputs_held(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _done_runner("0.4.2")
    runner.default = fake_completed(
        _status("failed", exit_code="87", detail="job command exited 87")
    )
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _record(monkeypatch, _fresh_ledger)

    corners, _, environment = sb._run_batch_job(
        config=_config(tmp_path),
        job_id="job-failed",
        corner_points=_corner_points(2),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        request={"netlist": "body.spice"},
        measurements_spec=_measurements_spec(),
        runner=runner,
        sleep=runner.sleep,
    )

    assert all(corner["status"] == "error" for corner in corners)
    assert environment["job_id"] == "job-failed"
    [job] = _jobs(_fresh_ledger)
    assert (job["job_id"], job["unit_count"]) == ("job-failed", 2)
    assert (job["runner_klt_version"], job["runner_compatibility"]) == (
        "0.4.2",
        "mismatch",
    )


def test_a_poll_timeout_leaves_the_entry_with_no_runner_observed(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _done_runner()
    runner.default = fake_completed(_status("running"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _record(monkeypatch, _fresh_ledger)

    _, _, environment = sb._run_batch_job(
        config=_config(tmp_path, poll_timeout_s=0.0),
        job_id="job-timeout",
        corner_points=_corner_points(3),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        request={"netlist": "body.spice"},
        measurements_spec=_measurements_spec(),
        runner=runner,
        sleep=runner.sleep,
    )

    assert environment["runner_compatibility"] == "unknown"
    [job] = _jobs(_fresh_ledger)
    assert (job["job_id"], job["unit_count"]) == ("job-timeout", 3)
    # No outputs were collected, so nothing observed the runner: the entry
    # says so rather than repeating the report's "unknown".
    assert job["runner_klt_version"] is None
    assert job["runner_compatibility"] is None


def test_every_shard_of_a_fleet_run_has_its_own_entry(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _done_runner()
    versions = {"0": _CLIENT_VERSION, "1": "0.4.2"}

    def _register(argv, timeout_s):
        from helpers.subprocess_fakes import uploaded_request_of

        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = document["_explicit_points"]
            first = int(points[0]["temperature_c"])
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    corner_ids=tuple(
                        f"tt_1.800_{int(p['temperature_c'])}" for p in points
                    )
                ),
                "runner_identity.json": _identity(versions["0" if first == 0 else "1"]),
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _register)
    monkeypatch.setattr(sb.time, "sleep", runner.sleep)
    _record(monkeypatch, _fresh_ledger)

    _, _, environment = sb._run_batch_fleet(
        corner_points=_corner_points(3),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        request={
            "netlist": "body.spice",
            "batch": {
                "bucket": FAKE_BUCKET,
                "provision_script_path": str(_provision_script(tmp_path)),
                "poll_interval_s": 0.0,
            },
        },
        hosts=2,
        measurements_spec=_measurements_spec(),
    )

    # Shards publish from concurrent threads, so their order is not fixed.
    by_job = {entry["job_id"]: entry for entry in environment["fleet"]}
    jobs = _jobs(_fresh_ledger)
    assert sorted(job["unit_count"] for job in jobs) == [1, 2]
    assert sorted(job["runner_klt_version"] for job in jobs) == sorted(
        entry["runner_klt_version"] for entry in by_job.values()
    )
    for job in jobs:
        shard = by_job[job["job_id"]]
        assert shard["runner_klt_version"] == job["runner_klt_version"]
        assert shard["runner_compatibility"] == job["runner_compatibility"]


# --------------------------------------------------------------------------- #
# Submit-only, and a job the process only re-attaches to
# --------------------------------------------------------------------------- #


def test_a_submitted_only_job_is_recorded_with_no_runner_observed(
    tmp_path, monkeypatch, _fresh_ledger
):
    runner = _FakeRunner()
    path = _setup(tmp_path, monkeypatch, runner)
    _record(monkeypatch, _fresh_ledger)

    payload = _submit(path)

    assert _jobs(_fresh_ledger) == [
        {
            "job_id": payload["job_id"],
            "unit_count": payload["unit_count"],
            "runner_klt_version": None,
            "runner_compatibility": None,
            "client_klt_version": None,
        }
    ]


def test_every_shard_of_a_submitted_only_split_is_recorded(
    tmp_path, monkeypatch, _fresh_ledger
):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _record(monkeypatch, _fresh_ledger)

    _, payload = _submit_shards(tmp_path, units=10, cap=4)

    shards = {shard["job_id"]: shard for shard in payload["shards"]}
    jobs = _jobs(_fresh_ledger)
    assert sorted(job["unit_count"] for job in jobs) == [3, 3, 4]
    for job in jobs:
        assert job["unit_count"] == shards[job["job_id"]]["unit_count"]
        assert job["runner_klt_version"] is None  # nothing collected a shard


def test_an_attached_job_is_not_recorded_as_launched_by_this_process(
    tmp_path, monkeypatch, _fresh_ledger
):
    _pin_client_version(monkeypatch)
    runner = _FakeRunner()
    path = _setup(tmp_path, monkeypatch, runner)
    _record(monkeypatch, _fresh_ledger)
    job_id = _submit(path)["job_id"]
    assert len(_jobs(_fresh_ledger)) == 1
    (ledger_file := _fresh_ledger / ledger.LEDGER_FILENAME).unlink()
    ledger.reset()  # a fresh process: one that published nothing

    runner.default = fake_completed(_status("done", job_id=job_id))
    runner.outputs = {
        "report.json": _sim_report(["default/novdd/27C"]),
        "runner_identity.json": _identity(_CLIENT_VERSION),
    }
    report = sim.run_sim(str(path), attach_job_id=job_id)

    assert report["environment"]["remote"]["job_id"] == job_id
    assert report["environment"]["remote"]["runner_compatibility"] == "match"
    assert not ledger_file.exists()
    assert _jobs(_fresh_ledger) == []


# --------------------------------------------------------------------------- #
# Deck-list and command-list jobs
# --------------------------------------------------------------------------- #


def test_a_deck_job_names_its_decks_and_a_split_names_each_slice(
    tmp_path, monkeypatch, _fresh_ledger
):
    """The deck paths publish through the same ``submit_job``; what each
    hands it is its own unit count -- a whole list, or one slice. (This
    fake fleet stands in for ``submit_job`` itself, so the entries it would
    write are the corner tests' business above.)"""
    write_stub_engine(tmp_path)
    fleet = _MultiFleet()
    _install_deck_fleet(monkeypatch, fleet)
    unit_counts: list[int] = []
    submit = fleet.submit

    def _counting_submit(config, job_id, spec, **kwargs):
        unit_counts.append(kwargs["unit_count"])
        submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", _counting_submit)
    _record(monkeypatch, _fresh_ledger)

    _run(tmp_path, _deck_request(tmp_path, count=4))
    assert unit_counts == [4]

    unit_counts.clear()
    _run(tmp_path, _deck_request(tmp_path, count=5, max_units_per_job=2))
    assert sorted(unit_counts) == [1, 2, 2]


def test_a_command_list_job_is_recorded_like_a_corner_job(
    tmp_path, monkeypatch, _fresh_ledger, fake, no_local_run
):
    fake.outputs = _unit_outputs()
    _record(monkeypatch, _fresh_ledger)

    report = sim.run_sim(
        _request(tmp_path),
        backend="batch",
        command_approvals=_approvals(tmp_path),
        artifacts_dir=str(tmp_path / "out"),
    )

    assert report["units"][0]["status"] == "pass"
    remote = report["environment"]["remote"]
    assert remote["job_id"].startswith("klt-commands-")
    assert _jobs(_fresh_ledger) == [
        {
            "job_id": remote["job_id"],
            "unit_count": 1,
            "runner_klt_version": CLIENT_VERSION,
            "runner_compatibility": "match",
            "client_klt_version": CLIENT_VERSION,
        }
    ]
