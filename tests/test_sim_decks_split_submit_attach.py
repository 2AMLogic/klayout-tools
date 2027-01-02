"""A fresh client collects a split deck list's ``--submit-only`` map with
``--attach`` (issue #9978), the submit reports a shard the fleet refused,
and each collected shard keeps its own worker facts (issue #10200). The
submit itself is ``test_sim_decks_split_submit.py``.
"""

from __future__ import annotations

import json
import shlex

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_batch_refusal import _CAPACITY_CASES
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_capacity import (
    _EXHAUSTED,
    _abandoned,
    _capacity_lines,
    _fleet,
    _refuse_shard,
    _waiter,
    _waiting,
)
from test_sim_decks_split_shard_facts import (
    _FACTS,
    _STATUS_FIELDS,
    _install_workers,
    _two_unit_request,
)
from test_sim_decks_split_submit import (
    _IDS,
    _MAP,
    _attach,
    _entries,
    _install,
    _no_host_fleet_config,  # noqa: F401  (pytest fixture, requested by pytestmark)
    _submit,
    _submit_args,
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


def test_a_fresh_client_attaches_the_map_in_request_order(tmp_path, monkeypatch):
    """Submitted with a capacity wait and a concurrency cap -- the two
    submission-only overrides -- and attached without either."""
    fleet, calls = _install(monkeypatch)
    request = _request(tmp_path)
    submitted = _submit(tmp_path, request, capacity_wait_s=600, max_concurrent_jobs=3)
    calls.clear()

    report = _attach(tmp_path, request, submitted["manifest_path"], max_units_per_job=2)

    assert [u["id"] for u in report["units"]] == _IDS
    assert report["status"] == "pass" and report["mode"] == "decks"
    assert "launch" not in calls and len(fleet.specs) == 3
    remote = report["environment"]["remote"]
    assert remote["split"] is True and remote["shard_count"] == 3
    assert [s["job_id"] for s in remote["shards"]] == [
        s["job_id"] for s in submitted["shards"]
    ]
    assert [s["state"] for s in remote["shards"]] == ["collected"] * 3


def test_replaying_a_split_submit_preserves_the_collected_report(
    tmp_path, monkeypatch, capsys
):
    _, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path)))
    out = tmp_path / "out"
    args = ["sim", path, "--backend", "batch", "--max-units-per-job", "2"]
    args += ["-o", str(out), "--format", "json"]
    report_path = out / "report.json"

    assert main([*args, "--submit-only"]) == 0
    submitted = json.loads(capsys.readouterr().out)
    assert calls.count("launch") == 3
    assert not report_path.exists()

    assert main([*args, "--attach", submitted["manifest_path"]]) == 0
    saved = report_path.read_bytes()
    assert saved == capsys.readouterr().out.encode()
    collected = json.loads(saved)
    assert collected["status"] == "pass"
    assert [unit["id"] for unit in collected["units"]] == _IDS
    assert [shard["state"] for shard in _entries(out)] == ["collected"] * 3

    calls.clear()
    assert main([*args, "--submit-only"]) == 0
    replayed = json.loads(capsys.readouterr().out)
    assert replayed["status"] == "submitted"
    assert [s["job_id"] for s in replayed["shards"]] == [
        s["job_id"] for s in submitted["shards"]
    ]
    assert "launch" not in calls and "submit" not in calls
    assert report_path.read_bytes() == saved


@_CAPACITY_CASES
def test_retry_of_a_refused_split_submit_saves_only_shard_identities(
    tmp_path, monkeypatch, capsys, refusal, code, limit
):
    fleet, _ = _fleet(monkeypatch)
    # Make shard order distinguishable from sorting by job ID.
    first, middle, last = "klt-sim-c", "klt-sim-b", "klt-sim-a"
    jobs = iter([first, middle, last])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))
    fleet.launcher.refusal_exit_code = 75
    fleet.launcher.refuse = _refuse_shard(
        fleet, ["d2", "d3"], refusals=2, message=refusal
    )
    path = str(write_request(tmp_path, _request(tmp_path)))
    out = tmp_path / "out"
    args = _submit_args(path, "2", "-o", str(out), "--wait-for-capacity", "0")
    report_path = out / "report.json"

    # On the second refusal both launches are from the previous submit.
    for attempt in (1, 2):
        assert main(args) == 1
        output = capsys.readouterr()
        assert output.out == ""
        document = output.err[output.err.index("{\n") :]
        assert report_path.read_text() == document
        error = json.loads(document)["error"]
        assert [s["job_id"] for s in _entries(out)] == [first, middle, last]
        assert error["code"] == code
        assert error["image_profile"] == "sim" and error["limit"] == limit
        assert error["pool_error_counts"] == {}
        assert error["launched_job_ids"] == [first, last]
        assert f"{first}, {last}" in error["message"]
        assert f"shard 1 (job {middle}): submitted" in error["message"]
        assert fleet.launcher.attempts == {first: 1, middle: attempt, last: 1}

    assert main(args) == 0
    submitted = json.loads(capsys.readouterr().out)
    assert [s["job_id"] for s in submitted["shards"]] == [first, middle, last]
    assert fleet.launcher.attempts == {first: 1, middle: 3, last: 1}
    saved = report_path.read_text()
    assert submitted["bucket"] not in saved
    assert json.loads(saved) == {
        "schema_version": submitted["schema_version"],
        "status": "submitted",
        "sharded": True,
        "shards": [
            {"index": s["index"], "job_id": s["job_id"]} for s in submitted["shards"]
        ],
    }


def test_each_shard_keeps_its_own_worker_facts(tmp_path, monkeypatch):
    """Two one-deck jobs, each reporting its own worker (#10200): from a
    shard's job id and deck id one reaches its own instance type, elapsed
    time, CPU model and engine banner -- the fields a one-job report carries
    under ``environment.remote`` -- and the fleet's ``done`` still reads
    ``collected``. The fake fleet and its per-deck facts are those of
    ``test_sim_decks_split_shard_facts.py``."""
    _fleet, _calls = _install_workers(monkeypatch)
    request = _two_unit_request(tmp_path)
    submitted = _run(tmp_path, request, submit_only=True)

    report = _attach(tmp_path, request, submitted["manifest_path"])

    assert [u["id"] for u in report["units"]] == ["d0", "d1"]
    assert [u["status"] for u in report["units"]] == ["pass", "pass"]
    remote = report["environment"]["remote"]
    assert remote["split"] is True and remote["shard_count"] == 2
    assert [s["state"] for s in remote["shards"]] == ["collected", "collected"]
    assert [s["job_id"] for s in remote["shards"]] == [
        s["job_id"] for s in submitted["shards"]
    ]
    for shard in remote["shards"]:
        fact = _FACTS[shard["unit_ids"][0]]
        own = shard["remote"]
        assert own["job_id"] == shard["job_id"]
        assert {field: own[field] for field in _STATUS_FIELDS} == fact["status"]
        assert own["state"] == "done" and own["exit_code"] == "0"
        assert own["runner_klt_version"] == fact["runner"]
        assert own["runner_compatibility"] == "match"
        worker = own["worker_environment"]
        assert worker["capture"] == "ok"
        assert (
            worker["simulator"]["version_banner"]
            == fact["capture"]["simulator"]["version_banner"]
        )
        assert worker["cpu_model"] == fact["capture"]["cpu_model"]
        assert worker["pdk"]["stamp_sha256"] == fact["capture"]["pdk"]["stamp_sha256"]
        # The shard's #9399 stamps are the same worker's.
        assert shard["worker_pdk"] == worker["pdk"]
        assert shard["pdk_stamp_comparison"] == worker["pdk_stamp_comparison"]
    first, second = (s["remote"] for s in remote["shards"])
    for field in _STATUS_FIELDS:
        assert first[field] != second[field], field
    assert (
        first["worker_environment"]["simulator"]["version_banner"]
        != second["worker_environment"]["simulator"]["version_banner"]
    )
    assert first["runner_klt_version"] != second["runner_klt_version"]


def test_attach_without_the_split_override_is_refused(tmp_path, monkeypatch):
    """``--max-units-per-job`` is part of the request digest, as it is for a
    blocking run's map."""
    _install(monkeypatch)
    request = _request(tmp_path)
    submitted = _submit(tmp_path, request)

    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, request, submitted["manifest_path"])

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "differing request field(s): batch.max_units_per_job" in str(err.value)


def test_attach_refuses_a_foreign_request(tmp_path, monkeypatch):
    _install(monkeypatch)
    submitted = _submit(tmp_path, _request(tmp_path))
    other = _request(tmp_path)
    other["decks"][0]["timeout_s"] = 31

    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, other, submitted["manifest_path"], max_units_per_job=2)

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "differing request field(s): decks" in str(err.value)


def test_a_refused_launch_that_outlives_its_budget_fails_the_submit_and_keeps_the_map(
    tmp_path, monkeypatch, capsys
):
    """The middle slice is refused at t = 0, 30, 90, 210, 450 and 600 s; the
    other two launch at once and settle before it first reports waiting, so
    the pending count is fixed."""
    fleet, clock = _fleet(monkeypatch)

    def refuse(job, attempt):
        if _staged_ids(fleet.specs[job]) == ["d2", "d3"]:
            for index in (0, 2):
                fleet.settled[index].wait(timeout=10)
            return _NO_CAPACITY
        return None

    fleet.launcher.refuse = refuse
    map_path = tmp_path / "out" / _MAP

    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, _request(tmp_path, capacity_wait_s=600))

    shards = _entries(tmp_path / "out")
    job = shards[1]["job_id"]
    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    message = str(err.value)
    assert "shard 1" in message and job in message and str(map_path) in message
    assert [e["state"] for e in shards] == ["launched", "submitted", "launched"]
    assert shards[1]["launched_at"] is None
    assert fleet.launcher.attempts[job] == 6 and clock.now == 600.0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert _capacity_lines(captured.err) == [
        _waiting("1 of 3", _waiter(1, job)),
        _waiting("1 of 3", _waiter(1, job)),
        _abandoned(1, job, _EXHAUSTED, blocking=False),
    ]


def test_collect_partial_lists_the_shard_a_refused_launch_left_unlaunched(
    tmp_path, monkeypatch
):
    fleet, _clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    request = _request(tmp_path, capacity_wait_s=600)
    with pytest.raises(sim.SimError):
        _submit(tmp_path, request)
    job = _entries(tmp_path / "out")[1]["job_id"]
    fleet.statuses[job] = {}  # The capacity-refused job has no worker status.
    monkeypatch.setattr(
        sb, "_read_status", lambda config, job_id, runner: fleet.poll(config, job_id)
    )

    report = _attach(
        tmp_path,
        request,
        tmp_path / "out" / _MAP,
        max_units_per_job=2,
        collect_partial=True,
    )

    remote = report["environment"]["remote"]
    assert [s["state"] for s in remote["shards"]] == [
        "collected",
        "unlaunched",
        "collected",
    ]
    assert remote["unfinished_shards"] == [
        {"index": 1, "job_id": job, "state": "unlaunched", "unit_ids": ["d2", "d3"]}
    ]
    assert [u["status"] for u in report["units"]] == [
        "pass",
        "pass",
        "error",
        "error",
        "pass",
    ]

    # After partial collection, neither collected sibling counts as launched.
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, request)
    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    assert "launched_job_ids" not in (err.value.details or {})


@pytest.mark.parametrize(
    ("batch", "overrides"),
    [
        ({}, ["--wait-for-capacity", "60"]),
        ({"capacity_wait_s": -1}, ["--wait-for-capacity", "60"]),
        ({"max_concurrent_jobs": 0}, ["--max-concurrent-jobs", "3"]),
    ],
)
def test_text_output_names_the_map_and_gives_a_working_attach_command(
    tmp_path, monkeypatch, capsys, batch, overrides
):
    _fleet, _calls = _install(monkeypatch)
    path = str(
        write_request(tmp_path, _request(tmp_path, **batch), name="decks request.json")
    )
    out = tmp_path / "deck results"

    code = main(
        [
            "sim",
            path,
            "--backend",
            "batch",
            "--submit-only",
            "--max-units-per-job",
            "2",
            *overrides,
            "-o",
            str(out),
        ]
    )

    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    entries = _entries(out)
    assert lines[0] == "submitted: 5 units  shards: 3"
    assert [line.split()[2] for line in lines[1:4]] == [e["job_id"] for e in entries]
    assert lines[4] == f"manifest: {out / _MAP}"
    command = shlex.split(lines[5].removeprefix("attach with: "))
    assert command == [
        "klt",
        "sim",
        path,
        "--attach",
        str(out / _MAP),
        "--backend",
        "batch",
        "--max-units-per-job",
        "2",
        "-o",
        str(out),
    ]

    capsys.readouterr()
    assert main(command[1:]) == 0
    report = json.loads((out / "report.json").read_text())
    assert [u["id"] for u in report["units"]] == _IDS and report["status"] == "pass"
