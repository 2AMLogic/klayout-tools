"""The whole-job ceiling assessment of a sharded request (issue #8011).

``remote.hosts`` runs one job per shard, each sized from its own units, but
the planner assessed the whole request as one job: three corners at 1800 s
are bound at 5520 s, so ``--submit-only`` refused an ``enforce`` request
whose ``remote.hosts: 3`` shards it into three 1920 s jobs before any S3
write. The planner now receives the resolved host count, so the assessment
describes the largest shard -- the bound that job's own ``job.json``
``timeout_seconds`` carries -- on ``--submit-only`` as on ``--dry-run`` and
the ``--batch-set`` preflight.
"""

from __future__ import annotations

import json
from threading import Event

import pytest

from helpers import batch_memory_fakes as fakes
from klayout_tools import sim, sim_batch_warn
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_contract import JOB_CEILING_BASIS_CALLER
from klayout_tools.sim_batch_plan import plan_batch_job, preflight_batch_request
from klayout_tools.sim_remote import _shard_corner_points
from test_sim_batch import (
    _SET_MEASUREMENT,
    _ceiling_request,
    _config,
    _corner_points,
    _FakeRunner,
    _grade_shard_reports,
    _split_runner,
    _write_body,
)
from test_sim_dry_run_batch_ceiling import (
    CORNERS,
    _configless_request,
    _sharded,
    _write_request,
)

TIMEOUT_S = 1800.0


@pytest.fixture(autouse=True)
def _batch_env(monkeypatch):
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sim_batch_warn, "SERIAL_BOUND_WARNED", Event())


def _submit_sharded(tmp_path, monkeypatch, *, hosts, timeout_s=TIMEOUT_S, **batch):
    runner, shard_sizes = _split_runner(monkeypatch)
    request = _ceiling_request(tmp_path, max_job_seconds=3600, **batch)
    payload = sba.submit_only(
        request=request,
        corner_points=_corner_points(3),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=timeout_s,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-8011",
        hosts=hosts,
    )
    return payload, runner, shard_sizes


def test_submit_only_assesses_the_jobs_it_launches(tmp_path, monkeypatch):
    payload, runner, shard_sizes = _submit_sharded(
        tmp_path, monkeypatch, hosts=3, job_ceiling_check="enforce"
    )

    assert payload["sharded"] is True
    assert sorted(shard_sizes) == [1, 1, 1]
    assert len(runner.argvs_matching("launch", "--apply")) == 3
    ceiling = payload["job_ceiling"]
    assert ceiling["job_bound_s"] == 1920.0
    assert ceiling["job_unit_count"] == 1
    assert ceiling["unit_count"] == payload["unit_count"] == 3
    assert ceiling["exceeds_ceiling"] is False
    assert ceiling["effective_hosts"] == 3


def test_submit_only_refuses_an_overflowing_shard_before_any_s3_write(
    tmp_path, monkeypatch
):
    with pytest.raises(SimError) as excinfo:
        _submit_sharded(tmp_path, monkeypatch, hosts=2, job_ceiling_check="enforce")

    assert excinfo.value.code == sb.BATCH_JOB_CEILING_CODE
    assert "batch job bound 3720s (options.timeout_s 1800s x 2 units" in str(
        excinfo.value
    )


def test_submit_only_warns_with_the_largest_shards_bound(tmp_path, monkeypatch):
    payload, _, shard_sizes = _submit_sharded(tmp_path, monkeypatch, hosts=2)

    assert sorted(shard_sizes) == [1, 2]
    ceiling = payload["job_ceiling"]
    assert ceiling["job_bound_s"] == 3720.0
    assert ceiling["exceeds_ceiling"] is True
    assert ceiling["recommended_hosts"] == 3
    assert ceiling["effective_hosts"] == 2


@pytest.mark.parametrize(("hosts", "cap", "sizes"), [(3, 2, [1, 1, 1]), (2, 3, [1, 2])])
def test_submit_only_split_diagnostics_match_launched_shards(
    tmp_path, monkeypatch, capsys, hosts, cap, sizes
):
    payload, _, shard_sizes = _submit_sharded(
        tmp_path, monkeypatch, hosts=hosts, max_units_per_job=cap
    )
    err = capsys.readouterr().err

    assert sorted(shard_sizes) == sizes
    assert payload["job_ceiling"]["effective_hosts"] == len(sizes)
    assert f"into {len(sizes)} batch jobs of at most {max(sizes)} units" in err
    assert ("leaves jobs of 2 units" in err) is (max(sizes) == 2)


@pytest.mark.parametrize(
    ("units", "hosts"), [(3, 2), (3, 3), (63, 2), (63, 3), (10, 7), (7, 10)]
)
def test_bound_is_the_one_the_largest_shard_job_really_carries(tmp_path, units, hosts):
    """Checked against the shard engine's real split, as
    ``test_sim_batch.test_recommended_hosts_keeps_every_shard_within_the_ceiling``
    checks the recommendation."""
    config = sb.resolve_batch_config(
        _ceiling_request(tmp_path),
        corner_count=units,
        timeout_s=TIMEOUT_S,
        check_runner=False,
    )
    assessment = sb.assess_job_ceiling(
        unit_count=units, per_unit_timeout_s=TIMEOUT_S, config=config, hosts=hosts
    )

    shards = _shard_corner_points(_corner_points(units), hosts)
    sizes = [len(shard) for shard in shards if shard]
    assert assessment["job_unit_count"] == max(sizes)
    assert assessment["job_bound_s"] == max(
        sb.default_batch_job_timeout_s(size, TIMEOUT_S) for size in sizes
    )
    assert assessment["unit_count"] == units


def test_configless_dry_run_still_rejects_excess_hosts(tmp_path):
    path = _configless_request(tmp_path)
    with pytest.raises(
        sim.SimError, match=r"remote.hosts \(4\) exceeds.*dispatch \(3\)"
    ):
        sim.run_sim(path, backend="batch", dry_run=True, hosts=4)


@pytest.mark.parametrize("batch_set", [False, True])
def test_dry_run_refuses_more_hosts_than_units(tmp_path, capsys, batch_set):
    path = _sharded(tmp_path, 1, job_ceiling_check="enforce")
    args = ["--batch-set", path] if batch_set else [path]
    assert main(["sim", *args, "--hosts", "4", "--dry-run", "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert (
        "remote.hosts (4) exceeds the number of units to dispatch (3)"
        in error["message"]
    )


@pytest.mark.parametrize("completed", [2, 3])
def test_resume_dry_run_plans_only_outstanding_units(tmp_path, monkeypatch, completed):
    path = _sharded(tmp_path, 3, job_ceiling_check="enforce")
    points = sim.expand_corners(CORNERS, [])
    reused = {point.corner_id: {} for point in points[:completed]}
    monkeypatch.setattr(
        sim, "_open_resume_checkpoint", lambda *a, **kw: (reused, None, None)
    )

    report = sim.run_sim(path, dry_run=True, resume=True)

    assert report["hosts"] == report["unit_count"] == 3
    if completed == 3:
        assert "job_ceiling" not in report
    else:
        assert report["job_ceiling"].get("effective_hosts", 1) == 1
        assert report["job_ceiling"]["unit_count"] == 1


@pytest.mark.parametrize("batch_set", [False, True])
@pytest.mark.parametrize(("hosts", "cap", "largest"), [(3, 2, 1), (2, 3, 2)])
def test_split_diagnostics_use_final_host_count(
    tmp_path, capsys, batch_set, hosts, cap, largest
):
    path = _sharded(tmp_path, hosts, max_units_per_job=cap)
    args = ["--batch-set", path] if batch_set else [path]
    assert main(["sim", *args, "--dry-run", "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert ("leaves jobs of 2 units" in captured.err) is (largest == 2)
    if not batch_set:
        assert f"into {hosts} batch jobs of at most {largest} units" in captured.err
        assert json.loads(captured.out)["job_ceiling"]["effective_hosts"] == hosts


def _blocking_request(tmp_path, timeout_s=300, **batch):
    return _write_request(
        tmp_path,
        timeout_s=timeout_s,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": list(range(45))},
        remote={"hosts": 5},
        measurements=[_SET_MEASUREMENT],
        batch={"max_job_seconds": 3600, "max_concurrent_jobs": 1, **batch},
    )


@pytest.mark.parametrize(
    ("timeout_s", "batch", "bound", "exceeds", "shard_size"),
    [
        (300, {}, 2820, False, 9),
        (420, {}, 3900, True, 9),
        (300, {"max_units_per_job": 5}, 1620, False, 5),
        (420, {"job_timeout_s": 2400}, 2400, False, 9),
    ],
)
def test_blocking_fleet_reports_the_dry_run_plan(
    tmp_path, monkeypatch, capsys, timeout_s, batch, bound, exceeds, shard_size
):
    runner, sizes = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    path = _blocking_request(tmp_path, timeout_s, **batch)
    plan = sim.run_sim(path, dry_run=True)["job_ceiling"]
    capsys.readouterr()
    out = tmp_path / "out"
    assert main(["sim", path, "--format", "json", "-o", str(out)]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report == json.loads((out / "report.json").read_text())
    remote = report["environment"]["remote"]
    assert remote["job_ceiling"] == plan
    assert plan["job_bound_s"] == bound
    assert plan["exceeds_ceiling"] is exceeds
    assert ("exceeds the fleet" in captured.err) is exceeds
    jobs = remote["run"]["observed_launched_jobs"]
    assert (
        jobs
        == plan["effective_hosts"]
        == len(runner.argvs_matching("launch", "--apply"))
    )
    assert sorted(sizes) == [shard_size] * (45 // shard_size)
    assert remote["run"]["completed_units"] == 45


def test_blocking_fleet_enforce_refuses_before_any_upload(tmp_path, monkeypatch):
    runner, sizes = _split_runner(monkeypatch)
    path = _blocking_request(tmp_path, 420, job_ceiling_check="enforce")
    with pytest.raises(SimError) as caught:
        sim.run_sim(path, artifacts_dir=str(tmp_path / "out"))
    assert caught.value.code == sb.BATCH_JOB_CEILING_CODE
    assert not sizes
    assert not runner.argvs_matching("launch", "--apply")
    assert not [
        argv
        for argv in runner.argvs_matching("s3", "cp")
        if argv[argv.index("cp") + 2].startswith("s3://")
    ]


@pytest.mark.parametrize("remaining", [0, 2])
def test_blocking_resume_assesses_only_dispatched_shards(
    tmp_path, monkeypatch, remaining
):
    runner, sizes = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    path = _blocking_request(tmp_path)
    prior = sim.run_sim(path, artifacts_dir=str(tmp_path / "first"))
    reused = {c["corner_id"]: c for c in prior["corners"][: 45 - remaining]}
    monkeypatch.setattr(
        sim, "_open_resume_checkpoint", lambda *a, **kw: (reused, None, None)
    )
    sizes.clear()
    report = sim.run_sim(path, resume=True, artifacts_dir=str(tmp_path / "resumed"))
    remote = report["environment"].get("remote", {})
    assert report["passed"] == 45
    assert sorted(sizes) == [1] * remaining
    if remaining:
        ceiling = remote["job_ceiling"]
        assert ceiling["effective_hosts"] == ceiling["unit_count"] == remaining
        assert ceiling["job_unit_count"] == 1
        assert ceiling["job_bound_s"] == 420
    else:
        assert "job_ceiling" not in remote


# --- a split that raises the job count sizes the bound too (#9355) -------- #
# `max_units_per_job` with `remote.hosts` unset splits three units at 1500 s
# into a 2-unit and a 1-unit job, but the assessment still described one
# 3-unit job: bound 4620 s, `exceeds_ceiling: true` and a `warning`, for jobs
# that each fit. Once the split raises the job count above the requested
# `hosts`, the plan is re-assessed by its largest shard, as a `remote.hosts`
# split is (#8011). The caller-stated `batch.job_timeout_s` bound is
# unit-count-independent and is left alone.

ISSUE_TIMEOUT_S = 1500.0


def _cap_split_request(tmp_path, *, units=3, **batch) -> str:
    return _write_request(
        tmp_path,
        timeout_s=ISSUE_TIMEOUT_S,
        batch={"max_job_seconds": 3600, **batch},
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": list(range(units))},
        measurements=[_SET_MEASUREMENT],
    )


@pytest.mark.parametrize(
    ("units", "timeout_s", "hosts", "batch", "jobs", "job_units", "bound", "exceeds"),
    [
        (3, 1500.0, 1, {"max_units_per_job": 2}, 2, 2, 3120.0, False),  # the issue
        (12, 1500.0, 1, {"max_units_per_job": 2}, 6, 2, 3120.0, False),
        (63, 120.0, 1, {"job_ceiling_check": "split"}, 3, 21, 2640.0, False),
        (12, 1500.0, 2, {"max_units_per_job": 2}, 6, 2, 3120.0, False),
        (12, 1500.0, 1, {"max_units_per_job": 5}, 3, 4, 6120.0, True),  # #4982
        (3, 1500.0, 1, {"max_units_per_job": 9}, 1, 3, 4620.0, True),  # no split
    ],
)
def test_plan_sizes_the_bound_by_the_largest_shard_of_the_split(
    tmp_path, units, timeout_s, hosts, batch, jobs, job_units, bound, exceeds
):
    """``jobs`` is the job count the split resolves to; above the requested
    ``hosts``, the assessment describes that plan's largest shard."""
    config = sb.resolve_batch_config(
        _ceiling_request(tmp_path, max_job_seconds=3600, **batch),
        corner_count=units,
        timeout_s=timeout_s,
        check_runner=False,
    )
    ceiling, planned = plan_batch_job(
        config, unit_count=units, timeout_s=timeout_s, hosts=hosts, quiet=True
    )

    assert planned == ceiling["effective_hosts"] == jobs
    assert ceiling["split"] is (jobs > 1)
    assert ceiling["unit_count"] == units
    assert ceiling["job_unit_count"] == job_units
    assert ceiling["job_bound_s"] == bound
    assert ceiling["exceeds_ceiling"] is exceeds
    assert ("warning" in ceiling) is exceeds
    assert ceiling["check"] == config.job_ceiling_check
    assert ceiling["image_profile"] == "sim"


def test_cap_split_dry_run_reports_the_largest_shard(tmp_path, capsys):
    path = _cap_split_request(tmp_path, max_units_per_job=2)

    plan = sim.run_sim(path, dry_run=True)["job_ceiling"]

    assert plan["unit_count"] == 3
    assert plan["split"] is True
    assert plan["effective_hosts"] == 2
    assert plan["job_unit_count"] == 2
    assert plan["job_bound_s"] == 3120.0
    assert plan["exceeds_ceiling"] is False
    assert plan["recommended_hosts"] == 2
    assert "warning" not in plan
    err = capsys.readouterr().err
    assert "into 2 batch jobs of at most 2 units" in err
    assert "klt sim: warning" not in err


def test_cap_split_report_dry_run_and_preflight_agree(tmp_path, monkeypatch, capsys):
    runner, shard_sizes = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    path = _cap_split_request(tmp_path, max_units_per_job=2)
    plan = sim.run_sim(path, dry_run=True)["job_ceiling"]
    assert plan == preflight_batch_request(path)
    capsys.readouterr()
    out = tmp_path / "out"

    assert main(["sim", path, "--format", "json", "-o", str(out)]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report == json.loads((out / "report.json").read_text())
    assert sorted(shard_sizes) == [1, 2]
    assert report["environment"]["remote"]["job_ceiling"] == plan
    assert plan["effective_hosts"] == len(runner.argvs_matching("launch", "--apply"))
    assert "exceeds the fleet" not in captured.err


def test_cap_split_batch_set_dry_run_plans_the_shards(tmp_path, monkeypatch):
    from klayout_tools import sim_set

    path = _cap_split_request(tmp_path, max_units_per_job=2)
    planned: list[dict] = []
    real = sim_set.preflight_batch_request
    monkeypatch.setattr(
        sim_set,
        "preflight_batch_request",
        lambda *a, **kw: planned.append(real(*a, **kw)) or planned[-1],
    )

    assert main(["sim", "--batch-set", path, "--dry-run", "--format", "json"]) == 0

    ceiling = planned[0]
    assert ceiling["effective_hosts"] == 2
    assert ceiling["job_unit_count"] == 2
    assert ceiling["job_bound_s"] == 3120.0
    assert ceiling["exceeds_ceiling"] is False


def test_submit_only_cap_split_assesses_the_shards_it_launches(tmp_path, monkeypatch):
    payload, _, shard_sizes = _submit_sharded(
        tmp_path, monkeypatch, hosts=1, timeout_s=ISSUE_TIMEOUT_S, max_units_per_job=2
    )

    assert sorted(shard_sizes) == [1, 2]
    ceiling = payload["job_ceiling"]
    assert ceiling["effective_hosts"] == 2
    assert ceiling["job_unit_count"] == 2
    assert ceiling["job_bound_s"] == 3120.0
    assert ceiling["exceeds_ceiling"] is False
    assert "warning" not in ceiling


def test_cap_split_over_the_ceiling_keeps_exceeds_with_the_shards_warning(
    tmp_path, capsys
):
    # Twelve units at 1500 s with a cap of 5 run as three 4-unit jobs, and the
    # ceiling allows two: the cap is honored (#4982), so the largest shard
    # really is over the ceiling, and the assessment says so for *it*.
    path = _cap_split_request(tmp_path, units=12, max_units_per_job=5)

    plan = sim.run_sim(path, dry_run=True)["job_ceiling"]

    assert plan["effective_hosts"] == 3
    assert plan["job_unit_count"] == 4
    assert plan["job_bound_s"] == 6120.0
    assert plan["exceeds_ceiling"] is True
    assert plan["warning"].startswith(
        "batch job bound 6120s (options.timeout_s 1500s x 4 units + 120s"
    )
    assert "leaves jobs of 4 units" in capsys.readouterr().err


def test_cap_split_with_a_stated_job_timeout_keeps_the_caller_bound(tmp_path):
    path = _cap_split_request(tmp_path, max_units_per_job=2, job_timeout_s=2000)

    plan = sim.run_sim(path, dry_run=True)["job_ceiling"]

    assert plan == preflight_batch_request(path)
    assert plan["basis"] == JOB_CEILING_BASIS_CALLER
    assert plan["job_bound_s"] == 2000.0
    assert plan["exceeds_ceiling"] is False
    assert "job_unit_count" not in plan
    assert plan["split"] is True
    assert plan["effective_hosts"] == 2


def test_cap_split_keeps_the_nested_instance_memory_assessment(tmp_path):
    runner = _FakeRunner()
    fakes.fleet(runner)
    config = _config(tmp_path, max_job_seconds=3600, max_units_per_job=2)

    ceiling, hosts = plan_batch_job(
        config,
        unit_count=3,
        timeout_s=ISSUE_TIMEOUT_S,
        hosts=1,
        runner=runner,
        request={"options": {"mem_per_worker_mb": 5120, "max_workers": 8}},
    )

    assert hosts == ceiling["effective_hosts"] == 2
    assert ceiling["job_unit_count"] == 2
    assert ceiling["exceeds_ceiling"] is False
    assert ceiling["image_profile"] == "sim"
    assessed = ceiling["instance_memory"]
    assert assessed["assessed"] is True
    assert assessed["required_mib"] == 40960
    assert fakes.read_kinds(runner) == ["admission", "ec2"]
