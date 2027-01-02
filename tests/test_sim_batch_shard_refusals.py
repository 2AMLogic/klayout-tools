"""Last provisioner refusal per shard and capacity pass (issue #12618)."""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli.sim_cmd import EXIT_CORNER_ERRORED
from klayout_tools.sim_batch_capacity_retry import CapacityRetryPasses
from klayout_tools.sim_batch_refusal import REASON_LIMIT
from test_sim_batch import (
    _batch_request,
    _FakeClock,
    _grade_shard_reports,
    _shard_resume_fixture,
    _sharded_set_request,
    _write_body,
    _write_request,
)
from test_sim_batch_capacity_offers import _corner_run, _Run
from test_sim_batch_capacity_provenance import _on_clock
from test_sim_batch_capacity_retry import _fleet, _LaunchAwareRunner, _lost
from test_sim_batch_refusal import _POOL_ROWS
from test_sim_batch_resume_submitted_shard import _sharded_request


def _budget(in_flight):
    return (
        f"error: 240 vCPU already running + {in_flight} vCPU in flight "
        "(launches admitted but not yet in the inventory) + 1 instance(s) "
        "of up to 32 vCPU exceeds BATCH_MAX_VCPU=1024"
    )


def _rows(out):
    return json.loads((out / sb.BATCH_SHARDS_FILENAME).read_text())["shards"]


def _run(path, out, capsys, *, wait, retries):
    args = [
        "sim",
        str(path),
        "--hosts",
        "2",
        "--wait-for-capacity",
        str(wait),
        "--capacity-retries",
        str(retries),
        "-o",
        str(out),
        "--format",
        "json",
    ]
    assert main(args) == EXIT_CORNER_ERRORED
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    saved = json.loads((out / "report.json").read_text())
    assert saved["environment"]["remote"] == report["environment"]["remote"]
    return captured.err, report


def _refusal(row):
    assert row["state"] == "submitted"
    return {
        "index": row["index"],
        "job_id": row["job_id"],
        "reason": row["last_capacity_refusal"],
    }


def test_zero_wait_reports_only_the_refused_shard(tmp_path, monkeypatch, capsys):
    runner, _, _ = _shard_resume_fixture(tmp_path, monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    runner.queue("launch", fake_completed(returncode=75, stderr=_budget(800)))
    _write_body(tmp_path)
    path = _sharded_set_request(tmp_path, "request.json")
    out = tmp_path / "out"

    err, report = _run(path, out, capsys, wait=0, retries=0)

    rows = _rows(out)
    (refused,) = [row for row in rows if row["state"] == "submitted"]
    index = refused["index"]
    assert "last_capacity_refusal" not in rows[1 - index]
    assert err.count(_budget(800)) == 1
    (line,) = [line for line in err.splitlines() if _budget(800) in line]
    assert f"shard {index} ({refused['job_id']}): launch refused" in line
    assert "[batch_no_capacity] (limit shared_vcpu_budget)" in line
    assert "no capacity wait budget" in line and "no further capacity retry" in line
    assert _budget(800) in refused["last_capacity_refusal"]
    remote = report["environment"]["remote"]
    assert remote["capacity_refusals"] == [_refusal(refused)]
    assert remote["fleet"][index] is None
    assert remote["fleet"][1 - index]["job_id"] == rows[1 - index]["job_id"]
    assert remote["unlaunched_shards"] == 1 and remote["resumable"]
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    lost = [c["diagnostics"][0] for c in report["corners"] if c["status"] == "error"]
    assert len(lost) == 2
    assert all(d["code"] == "lost_shard" and _budget(800) in d["message"] for d in lost)


def test_all_refused_samples_keep_only_each_pass_last_attempt(
    tmp_path, monkeypatch, capsys
):
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path, monte_carlo={"n": 4, "seed": 42, "vary": "process"}
    )
    request["batch"]["max_concurrent_jobs"] = 1
    out = tmp_path / "out"
    clock = _FakeClock()
    _on_clock(monkeypatch, clock)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)
    runner = _LaunchAwareRunner()
    attempts = [{}, {}]
    snapshots = []
    begin = CapacityRetryPasses.begin

    def start_retry(passes, refused, sleep):
        snapshots.append(_rows(out))
        begin(passes, refused, sleep)

    def refuse(argv, timeout_s):
        if "launch" in argv:
            job = argv[argv.index("--job") + 1]
            current = attempts[len(snapshots)]
            figures = current.setdefault(job, [])
            figures.append(_budget(800 + len(runner.argvs_matching("launch"))))
            runner.queue("launch", fake_completed(returncode=75, stderr=figures[-1]))
        return runner(argv, timeout_s)

    monkeypatch.setattr(CapacityRetryPasses, "begin", start_retry)
    monkeypatch.setattr(sb, "_run_subprocess", refuse)
    err, report = _run(
        _write_request(tmp_path, request), out, capsys, wait=600, retries=1
    )

    snapshots.append(_rows(out))
    assert len(snapshots) == 2
    assert err.count("vCPU already running") == 4
    assert err.count("will retry with backoff") == 2
    assert err.count("no further capacity retry pass") == 2
    assert "waiting for capacity" in err
    assert attempts[0].keys() == attempts[1].keys()
    for rows, by_job in zip(snapshots, attempts, strict=True):
        assert len(rows) == len(by_job) == 2
        for row in rows:
            job = row["job_id"]
            reasons = by_job[job]
            assert len(reasons) > 1
            assert row["state"] == "submitted"
            assert reasons[-1] in row["last_capacity_refusal"]
            (line,) = [line for line in err.splitlines() if reasons[-1] in line]
            assert f"shard {row['index']} ({job}): launch refused" in line
            assert "capacity wait budget of 600s exhausted" in line

    remote = report["environment"]["remote"]
    assert "fleet" not in remote
    assert remote["unlaunched_shards"] == 2
    assert remote["capacity_retry_passes"] == {"0": 1, "1": 1}
    assert remote["capacity_refusals"] == [_refusal(row) for row in snapshots[-1]]
    diagnostics = [c["diagnostics"][0] for c in report["corners"]]
    assert all(d["code"] == "lost_shard" for d in diagnostics)
    for job, reasons in attempts[1].items():
        assert reasons[-1] != attempts[0][job][-1]
        assert attempts[0][job][-1] not in json.dumps(remote)
        assert sum(reasons[-1] in d["message"] for d in diagnostics) == 2


def test_retry_recovers_the_same_job_without_a_stale_refusal(
    tmp_path, monkeypatch, capsys
):
    runner, _, (corners, _, remote) = _fleet(
        tmp_path, monkeypatch, hosts=2, refusals=[_budget(800)], retries=1
    )
    assert capsys.readouterr().err.count(_budget(800)) == 1
    assert _lost(corners) == [False, False]
    assert remote["capacity_retry_passes"] == {"0": 1, "1": 0}
    assert "capacity_refusals" not in remote
    row = _rows(tmp_path / "artifacts")[0]
    assert row["state"] == "collected" and not row.get("last_capacity_refusal")
    assert len(runner.argvs_matching("launch", row["job_id"])) == 2
    assert remote["fleet"][0]["job_id"] == row["job_id"]


@pytest.mark.parametrize("interrupt", [True, False])
def test_early_retry_replaces_the_reason_until_the_job_launches(
    tmp_path, monkeypatch, capsys, interrupt
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.refuse_until = 31  # initial refusal at 0, early refusal at 30
    scenario.message = _budget(800)
    refuse = scenario.refuse

    def changing_budget(index, job):
        reason = refuse(index, job)
        if reason and scenario.clock.now == 30:
            scenario.interrupt = interrupt  # stop during the next backoff
            return _budget(900)
        return reason

    scenario.refuse = changing_budget
    remote = _corner_run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1
    )
    err = capsys.readouterr().err
    assert "early retry after backoff" in err
    assert _budget(800) not in err
    assert remote["capacity_retry_passes"] == {"0": 0, "1": 0}
    row = _rows(tmp_path / "artifacts")[0]
    assert {job for i, job, *_ in scenario.attempts if i == 0} == {row["job_id"]}
    if interrupt:
        assert remote["interrupted"]
        (last,) = [line for line in err.splitlines() if _budget(900) in line]
        assert f"shard 0 ({row['job_id']})" in last
        assert _budget(900) in row["last_capacity_refusal"]
        assert remote["capacity_refusals"] == [_refusal(row)]
    else:
        assert _budget(900) not in err
        assert row["state"] == "collected" and not row.get("last_capacity_refusal")
        assert "capacity_refusals" not in remote


def test_only_the_last_early_reason_is_printed_before_the_next_pass(
    tmp_path, monkeypatch, capsys
):
    scenario = _Run(_FakeClock(), monkeypatch)
    scenario.release_after = 3
    scenario.message = _budget(800)
    remote = _corner_run(
        tmp_path, monkeypatch, scenario, hosts=2, cap=2, wait_s=0, retries=1
    )
    err = capsys.readouterr().err
    assert err.count("early retry after backoff") == 2
    assert err.count(_budget(800)) == 1
    assert err.index(_budget(800)) < err.index("capacity retry pass 1 of 1")
    assert remote["capacity_retry_passes"] == {"0": 1, "1": 0}
    assert "capacity_refusals" not in remote


def test_blocking_attach_updates_the_same_jobs_without_retry_passes(
    tmp_path, monkeypatch, capsys
):
    args, manifest, fleet = _sharded_request(
        tmp_path, monkeypatch, hosts=2, temperatures=[27, 125]
    )
    fleet.launch_outcomes = [fake_completed(returncode=75, stderr=_budget(800))] * 2
    assert main(args) == EXIT_CORNER_ERRORED
    capsys.readouterr()
    jobs = [row["job_id"] for row in _rows(manifest.parent)]

    fleet.launch_outcomes = [fake_completed(returncode=75, stderr=_budget(900))] * 2
    assert main([*args, "--attach", str(manifest)]) == EXIT_CORNER_ERRORED
    captured = capsys.readouterr()
    assert captured.err.count(_budget(900)) == 2
    remote = json.loads(captured.out)["environment"]["remote"]
    rows = _rows(manifest.parent)
    assert [row["job_id"] for row in rows] == jobs
    assert all(_budget(900) in row["last_capacity_refusal"] for row in rows)
    assert remote["capacity_refusals"] == [_refusal(row) for row in rows]
    assert "capacity_retry_passes" not in remote


def test_provisioner_text_stays_redacted_and_terminal_safe(
    tmp_path, monkeypatch, capsys
):
    bucket = "fake-bucket"  # _fleet's configured bucket
    refusal = (
        f"error: {bucket} subnet-deadbeef\n\x1b[31m"
        + "x" * (REASON_LIMIT * 3)
        + "\rno capacity in any of the 30 pools"
    )

    def setup(runner):
        runner.queue(
            "launch", fake_completed(_POOL_ROWS, returncode=75, stderr=refusal)
        )

    runner, _, (_, _, remote) = _fleet(tmp_path, monkeypatch, hosts=2, setup=setup)
    assert not runner.argvs_matching("status --json")
    err = capsys.readouterr().err
    row = _rows(tmp_path / "artifacts")[0]
    assert remote["capacity_refusals"] == [_refusal(row)]
    for text in (err, row["last_capacity_refusal"]):
        assert bucket not in text and "subnet-deadbeef" not in text
        assert "<bucket> <subnet>" in text
    (line,) = [line for line in err.splitlines() if "launch refused" in line]
    assert "limit spot_pools" in line and "<bucket> <subnet>" in line
    assert line.count("pool errors: InsufficientInstanceCapacity=2") == 1
    assert "SpotInstanceCountLimitExceeded=1" in line
    assert "characters omitted" in line and "no capacity in any" in line
    assert line.isprintable() and len(line) < REASON_LIMIT + 500
    assert "\x1b" not in err
