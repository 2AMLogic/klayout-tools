"""``batch_capacity_not_honoured`` (issue #10282): a collected ``klt sim``
batch job that selected on-demand capacity (``batch.capacity``, issue #10198)
but whose ``status.json`` says it ran on Spot is reported -- one
``klt sim: warning:`` line and one report-level ``diagnostics[]`` entry per
report, naming the affected job(s) -- with ``status``, the exit code and
``schema_version`` unchanged.

Offline throughout: every fleet call goes to the fake transports of
``test_sim_batch`` and ``test_sim_decks_batch_split``, so nothing is
uploaded, launched or billed.
"""

import json
from dataclasses import replace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_decks_pool
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_launch_fields import (
    BATCH_CAPACITY_NOT_HONOURED_CODE as CODE,
)
from klayout_tools.sim_batch_launch_fields import (
    capacity_diagnostic,
    shard_capacity_diagnostic,
)
from test_sim_batch import (
    _ceiling_request,
    _FakeRunner,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_on_demand import (
    ON_DEMAND,
    SPOT,
    offline_transport,  # noqa: F401  (autouse pytest fixture)
)
from test_sim_decks_batch_split import (
    _install_and_fleet,
    _request,
    _run,
    _staged_ids,
)

#: What ``status.json`` observes on a Spot instance, on an on-demand one, and
#: a status document that publishes neither field.
SPOTTED = {"lifecycle": "spot", "spot": True}
ON_DEMAND_RUN = {"lifecycle": "on-demand", "spot": False}
UNOBSERVED = {"lifecycle": None, "spot": None}

_PHRASE = "selected on-demand capacity"


def _warnings(stderr: str) -> list[str]:
    return [
        line
        for line in stderr.splitlines()
        if line.startswith("klt sim: warning: ") and _PHRASE in line
    ]


def _capacity(report: dict) -> list[dict]:
    return [d for d in report.get("diagnostics", []) if d.get("code") == CODE]


def _assert_one_warning(report: dict, stderr: str) -> dict:
    """One stderr line, one report entry, the line being the entry's message."""
    [line] = _warnings(stderr)
    [diagnostic] = _capacity(report)
    assert diagnostic["severity"] == "warning"
    assert line == f"klt sim: warning: {diagnostic['message']}"
    return diagnostic


def _assert_no_warning(report: dict, stderr: str) -> None:
    assert _capacity(report) == []
    assert _warnings(stderr) == []


def _observing(runner: _FakeRunner, spot_jobs: set[str]):
    """A transport that answers the ``status.json`` read of every job in
    ``spot_jobs`` with a Spot status and every other read through ``runner``,
    whose default status now says on-demand."""
    runner.default = fake_completed(_status("done", **ON_DEMAND_RUN))
    spot = fake_completed(_status("done", **SPOTTED))

    def run(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("/status.json -") and any(j in joined for j in spot_jobs):
            return spot
        return runner(argv, timeout_s)

    return run


# --------------------------------------------------------------------------- #
# The comparison itself
# --------------------------------------------------------------------------- #


def _job(capacity, job_id="klt-sim-a", **observed):
    """One job's ``environment.remote``: its selection beside what its
    ``status.json`` observed."""
    return {"job_id": job_id, "capacity": capacity, **observed}


@pytest.mark.parametrize(
    "remote",
    [
        None,
        {},
        {"spot": True},
        _job(SPOT, **SPOTTED),
        _job(ON_DEMAND, **ON_DEMAND_RUN),
        _job(ON_DEMAND, **UNOBSERVED),
        _job(ON_DEMAND),
        {"fleet": [None, 7, _job(SPOT, **SPOTTED)]},
    ],
    ids=repr,
)
def test_nothing_is_reported_unless_on_demand_was_observed_on_spot(remote):
    assert capacity_diagnostic(remote) is None


@pytest.mark.parametrize(
    "observed",
    [SPOTTED, {"lifecycle": "spot"}, {"spot": True}],
    ids=["both", "lifecycle-only", "spot-only"],
)
def test_either_observed_field_alone_is_enough(observed):
    diagnostic = capacity_diagnostic(_job(ON_DEMAND, **observed))

    assert diagnostic["code"] == CODE
    assert diagnostic["severity"] == "warning"
    assert diagnostic["jobs"] == [
        {
            "job_id": "klt-sim-a",
            "index": None,
            "capacity": ON_DEMAND,
            "lifecycle": observed.get("lifecycle"),
            "spot": observed.get("spot"),
        }
    ]
    assert _PHRASE in diagnostic["message"]
    assert (
        'lifecycle "spot"' in diagnostic["message"]
        or "spot true" in diagnostic["message"]
    )


def test_a_fleet_report_names_only_the_members_that_ran_on_spot():
    fleet = [
        _job(ON_DEMAND, job_id="a", **ON_DEMAND_RUN),
        None,
        _job(ON_DEMAND, job_id="c", **SPOTTED),
        _job(ON_DEMAND, job_id="d", **SPOTTED),
        _job(SPOT, job_id="e", **SPOTTED),
    ]

    diagnostic = capacity_diagnostic({"fleet": fleet})

    assert [job["index"] for job in diagnostic["jobs"]] == [2, 3]
    assert "2 of 5 batch jobs" in diagnostic["message"]
    assert "batch job c (fleet[2]), batch job d (fleet[3])" in diagnostic["message"]
    assert "job a" not in diagnostic["message"]
    assert "job e" not in diagnostic["message"]


def test_a_shard_report_is_built_from_each_shards_own_report():
    def shard(*args, **kwargs):
        return {"environment": {"remote": _job(*args, **kwargs)}}

    reports = [
        shard(ON_DEMAND, job_id="a", **ON_DEMAND_RUN),
        {"environment": {}},
        shard(ON_DEMAND, job_id="c", **SPOTTED),
    ]

    diagnostic = shard_capacity_diagnostic(reports)

    assert diagnostic["jobs"] == [
        {"job_id": "c", "index": 2, "capacity": ON_DEMAND, **SPOTTED}
    ]
    assert "batch job c (shards[2])" in diagnostic["message"]
    assert shard_capacity_diagnostic(reports[:2]) is None


# --------------------------------------------------------------------------- #
# Corner reports: one job
# --------------------------------------------------------------------------- #


def _corner_transport(monkeypatch, stored, observed):
    """A fake fleet serving one done job whose stored ``job.json`` names
    ``stored`` and whose ``status.json`` observed ``observed``."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done", **observed))
    # The request's one unit: with no receipt, nothing else ties job to it.
    runner.outputs = {"report.json": _sim_report(corner_ids=("default/novdd/27C",))}
    runner.queue(
        "/job.json -", fake_completed(json.dumps({"cmd": "klt sim", **stored}))
    )
    monkeypatch.setattr(sb, "_run_subprocess", runner)


def _corner_attach(tmp_path, monkeypatch, *, stored, observed):
    """``--attach`` that job; the local request says Spot."""
    _corner_transport(monkeypatch, stored, observed)
    request = _ceiling_request(tmp_path, capacity=SPOT)
    _write_body(tmp_path)
    return sim.run_sim(str(_write_request(tmp_path, request)), attach_job_id="old-job")


@pytest.mark.parametrize(
    "observed",
    [SPOTTED, {"lifecycle": "spot", "spot": None}, {"lifecycle": None, "spot": True}],
    ids=["both", "lifecycle-only", "spot-only"],
)
def test_corner_attach_warns_when_an_on_demand_job_ran_on_spot(
    tmp_path, monkeypatch, capsys, observed
):
    report = _corner_attach(
        tmp_path, monkeypatch, stored={"capacity": ON_DEMAND}, observed=observed
    )

    remote = report["environment"]["remote"]
    assert (remote["capacity"], remote["job_id"]) == (ON_DEMAND, "old-job")
    diagnostic = _assert_one_warning(report, capsys.readouterr().err)
    assert diagnostic["jobs"] == [
        {"job_id": "old-job", "index": None, "capacity": ON_DEMAND, **observed}
    ]
    assert "batch job old-job" in diagnostic["message"]


@pytest.mark.parametrize(
    "stored, observed",
    [
        ({"capacity": ON_DEMAND}, ON_DEMAND_RUN),
        ({"capacity": SPOT}, SPOTTED),
        ({}, SPOTTED),
        ({"capacity": ON_DEMAND}, UNOBSERVED),
    ],
    ids=["on-demand-run", "spot", "legacy-spot", "unobserved"],
)
def test_corner_attach_is_silent_when_the_run_matches_the_selection(
    tmp_path, monkeypatch, capsys, stored, observed
):
    report = _corner_attach(tmp_path, monkeypatch, stored=stored, observed=observed)

    _assert_no_warning(report, capsys.readouterr().err)


def test_cli_exit_code_status_and_schema_version_are_unchanged(
    tmp_path, monkeypatch, capsys
):
    """The same job observed on on-demand capacity and on Spot: the warning
    is the only difference between the two reports."""
    request = _ceiling_request(tmp_path, capacity=SPOT)
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, request))

    def attach(observed):
        _corner_transport(monkeypatch, {"capacity": ON_DEMAND}, observed)
        code = main(["sim", path, "--attach", "old-job", "--format", "json"])
        captured = capsys.readouterr()
        return code, json.loads(captured.out), captured.err

    honoured = attach(ON_DEMAND_RUN)
    code, report, err = attach(SPOTTED)

    assert honoured[0] != 0  # the fixture declares no limits: not_checked
    assert (code, report["status"]) == (honoured[0], honoured[1]["status"])
    assert report["schema_version"] == sim.SCHEMA_VERSION
    assert honoured[1]["schema_version"] == sim.SCHEMA_VERSION
    assert _capacity(honoured[1]) == [] and _warnings(honoured[2]) == []
    [line] = _warnings(err)
    assert line == f"klt sim: warning: {_capacity(report)[0]['message']}"
    assert _capacity(honoured[1]) == []


# --------------------------------------------------------------------------- #
# Corner reports: fleet[]
# --------------------------------------------------------------------------- #


def _corner_shards(tmp_path, monkeypatch, *, stored, spot_members):
    """``--attach <shard map>`` a two-shard sweep whose stored ``job.json``
    documents name ``stored``; the shards at ``spot_members`` (by position)
    were observed on Spot, the others on-demand capacity."""
    runner, _ = _split_runner(monkeypatch)
    request = _ceiling_request(tmp_path, max_units_per_job=1)
    request["corners"] = {"temperature_c": [0, 1]}
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, request))
    submitted = sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "out"))
    for shard, fields in zip(submitted["shards"], stored, strict=True):
        runner.queue(
            f"/{shard['job_id']}/job.json -",
            fake_completed(json.dumps({"cmd": "true", **fields})),
        )
    jobs = [shard["job_id"] for shard in submitted["shards"]]
    monkeypatch.setattr(
        sb, "_run_subprocess", _observing(runner, {jobs[i] for i in spot_members})
    )
    return sim.run_sim(path, attach_job_id=submitted["manifest_path"])


def test_corner_fleet_warns_once_naming_the_shard_that_ran_on_spot(
    tmp_path, monkeypatch, capsys
):
    report = _corner_shards(
        tmp_path, monkeypatch, stored=[{"capacity": ON_DEMAND}] * 2, spot_members=[1]
    )

    fleet = report["environment"]["remote"]["fleet"]
    assert [member["capacity"] for member in fleet] == [ON_DEMAND] * 2
    diagnostic = _assert_one_warning(report, capsys.readouterr().err)
    assert diagnostic["jobs"] == [
        {"job_id": fleet[1]["job_id"], "index": 1, "capacity": ON_DEMAND, **SPOTTED}
    ]
    assert f"{fleet[1]['job_id']} (fleet[1])" in diagnostic["message"]
    assert fleet[0]["job_id"] not in diagnostic["message"]


@pytest.mark.parametrize(
    "stored, spot_members",
    [
        ([{"capacity": ON_DEMAND}] * 2, []),
        ([{}, {}], [0, 1]),
    ],
    ids=["on-demand-run", "legacy-spot"],
)
def test_corner_fleet_is_silent_when_every_shard_matches_its_selection(
    tmp_path, monkeypatch, capsys, stored, spot_members
):
    report = _corner_shards(
        tmp_path, monkeypatch, stored=stored, spot_members=spot_members
    )

    _assert_no_warning(report, capsys.readouterr().err)


# --------------------------------------------------------------------------- #
# Deck reports: one job, and shards[]
# --------------------------------------------------------------------------- #


def _deck_attach(tmp_path, monkeypatch, *, max_units_per_job, stored, observed):
    """A deck list submitted once, whose contracts are then rewritten to
    ``stored`` and whose jobs' statuses read ``observed`` (both in shard
    order) before ``--attach`` collects the job or the shard map."""
    fleet = _install_and_fleet(monkeypatch)
    request = _request(
        tmp_path, count=3, max_units_per_job=max_units_per_job, capacity=SPOT
    )
    _run(tmp_path, request)
    shard_map = tmp_path / "out/batch-shards.json"
    if max_units_per_job == 1:  # slices are submitted concurrently: index order
        jobs = [
            entry["job_id"] for entry in json.loads(shard_map.read_text())["shards"]
        ]
        target = str(shard_map)
    else:
        jobs = list(fleet.specs)
        target = jobs[0]
    for job, fields, status in zip(jobs, stored, observed, strict=True):
        fleet.specs[job] = replace(fleet.specs[job], capacity=fields.get("capacity"))
        fleet.statuses[job] = {"state": "done", "exit_code": "0", **status}
    return _run(tmp_path, request, attach_job_id=target)


def test_deck_attach_warns_when_an_on_demand_job_ran_on_spot(
    tmp_path, monkeypatch, capsys
):
    report = _deck_attach(
        tmp_path,
        monkeypatch,
        max_units_per_job=3,
        stored=[{"capacity": ON_DEMAND}],
        observed=[SPOTTED],
    )

    remote = report["environment"]["remote"]
    assert (remote["capacity"], remote["spot"]) == (ON_DEMAND, True)
    assert report["status"] == "pass"
    diagnostic = _assert_one_warning(report, capsys.readouterr().err)
    assert diagnostic["jobs"] == [
        {"job_id": remote["job_id"], "index": None, "capacity": ON_DEMAND, **SPOTTED}
    ]


@pytest.mark.parametrize(
    "max_units_per_job, stored, observed",
    [
        (3, [{"capacity": ON_DEMAND}], [ON_DEMAND_RUN]),
        (3, [{}], [SPOTTED]),
        (3, [{"capacity": ON_DEMAND}], [UNOBSERVED]),
        (1, [{"capacity": ON_DEMAND}] * 3, [ON_DEMAND_RUN] * 3),
        (1, [{}] * 3, [SPOTTED] * 3),
    ],
    ids=["ondemand", "legacy-spot", "unobserved", "shards-ondemand", "shards-spot"],
)
def test_deck_attach_is_silent_when_the_run_matches_the_selection(
    tmp_path, monkeypatch, capsys, max_units_per_job, stored, observed
):
    report = _deck_attach(
        tmp_path,
        monkeypatch,
        max_units_per_job=max_units_per_job,
        stored=stored,
        observed=observed,
    )

    assert report["status"] == "pass"
    _assert_no_warning(report, capsys.readouterr().err)


def test_deck_shards_warn_once_naming_the_shard_that_ran_on_spot(
    tmp_path, monkeypatch, capsys
):
    report = _deck_attach(
        tmp_path,
        monkeypatch,
        max_units_per_job=1,
        stored=[{"capacity": ON_DEMAND}] * 3,
        observed=[ON_DEMAND_RUN, SPOTTED, ON_DEMAND_RUN],
    )

    shards = report["environment"]["remote"]["shards"]
    assert [shard["capacity"] for shard in shards] == [ON_DEMAND] * 3
    assert report["status"] == "pass"
    diagnostic = _assert_one_warning(report, capsys.readouterr().err)
    assert diagnostic["jobs"] == [
        {"job_id": shards[1]["job_id"], "index": 1, "capacity": ON_DEMAND, **SPOTTED}
    ]
    assert f"{shards[1]['job_id']} (shards[1])" in diagnostic["message"]
    assert shards[0]["job_id"] not in diagnostic["message"]
    assert shards[2]["job_id"] not in diagnostic["message"]


def test_blocking_deck_run_keeps_later_diagnostic_beside_capacity_warning(
    tmp_path, monkeypatch, capsys
):
    fleet = _install_and_fleet(monkeypatch)
    submit = sb.submit_job
    hoist = sim_decks_pool.hoist_batch_diagnostics
    predated = {"code": "batch_runner_request_feature_predated", "severity": "warning"}

    def submit_observed(config, job_id, spec, **kwargs):
        submit(config, job_id, spec, **kwargs)
        observed = SPOTTED if _staged_ids(spec) == ["d1"] else ON_DEMAND_RUN
        fleet.statuses[job_id] = {"state": "done", "exit_code": "0", **observed}

    def hoist_with_predated(report, prelaunch, *args, **kwargs):
        hoist(report, prelaunch, *args, **kwargs)
        if report["units"][0]["id"] == "d2":
            report.setdefault("diagnostics", []).append(predated)

    monkeypatch.setattr(sb, "submit_job", submit_observed)
    monkeypatch.setattr(sim_decks_pool, "hoist_batch_diagnostics", hoist_with_predated)
    request = _request(tmp_path, count=3, max_units_per_job=1, capacity=ON_DEMAND)

    report = _run(tmp_path, request)

    shards = report["environment"]["remote"]["shards"]
    diagnostic = _assert_one_warning(report, capsys.readouterr().err)
    assert report["diagnostics"] == [predated, diagnostic]
    assert diagnostic["jobs"] == [
        {"job_id": shards[1]["job_id"], "index": 1, "capacity": ON_DEMAND, **SPOTTED}
    ]
    assert report["status"] == "pass"


def test_failed_job_keeps_its_status_and_still_reports_the_spot_run(
    tmp_path, monkeypatch, capsys
):
    """A job that failed and left no report: its status block is still
    collected, so the Spot run is still reported -- as a warning only."""
    fleet = _install_and_fleet(monkeypatch)
    request = _request(tmp_path, count=3)
    _run(tmp_path, request)
    job = next(iter(fleet.specs))
    fleet.specs[job] = replace(fleet.specs[job], capacity=ON_DEMAND)
    fleet.fail_collect = True
    fleet.statuses[job] = {"state": "failed", "exit_code": "1", **SPOTTED}

    report = _run(tmp_path, request, attach_job_id=job)

    remote = report["environment"]["remote"]
    assert (remote["state"], remote["capacity"]) == ("failed", ON_DEMAND)
    assert report["status"] == "error"
    _assert_one_warning(report, capsys.readouterr().err)
