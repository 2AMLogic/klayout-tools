"""``--submit-only`` with client-side ``--hosts N`` sharding (issue #5281),
and the concurrency-cap refusal a corner split shares with a split deck list
(issue #11253)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_shard_map as sbm
from klayout_tools import sim_batch_shards as sbs
from klayout_tools import sim_remote
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_request_overrides import _with_max_concurrent_override
from test_sim_batch import (
    _SET_MEASUREMENT,
    FAKE_BUCKET,
    _batch_request,
    _ceiling_request,
    _corner_points,
    _FakeClock,
    _FakeRunner,
    _grade_shard_reports,
    _install_fake_batch_transport,
    _SbTime,
    _split_runner,
    _write_body,
)
from test_sim_batch_async import _attach_shards, _launch_dies_on

#: How a 10-unit corner request splits -- ``batch`` fields, the ``submit_only``
#: arguments, and the shards each makes -- for ``batch.max_units_per_job``,
#: ``--hosts N``, and a ``job_ceiling_check: "split"`` the ceiling forces.
_SPLITS = [
    ({"max_units_per_job": 4}, {}, 3),
    ({}, {"hosts": 3}, 3),
    (
        {"job_ceiling_check": "split", "max_job_seconds": 3600},
        {"timeout_s": 1800.0},
        10,
    ),
]


@pytest.fixture(autouse=True)
def _fleet(monkeypatch):
    for name in (sb.MAX_JOB_SECONDS_ENV, sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(name, raising=False)
    return _split_runner(monkeypatch)


def _submit(tmp_path, *, batch=None, flag=None, **kwargs):
    """A ``--submit-only`` of 10 units under the ``batch`` fields and the
    ``--max-concurrent-jobs`` override ``flag``, as the CLI folds them in."""
    request = _with_max_concurrent_override(
        _ceiling_request(tmp_path, **(batch or {})), flag
    )
    return sba.submit_only(
        request=request,
        corner_points=_corner_points(10),
        netlist_path=str(_write_body(tmp_path)),
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-async",
        **{"timeout_s": 120.0, **kwargs},
    )


def _split(tmp_path, batch, kwargs, cap):
    return _submit(tmp_path, batch={**batch, "max_concurrent_jobs": cap}, **kwargs)


def test_submit_only_client_hosts_shards_the_submit(tmp_path, _fleet):
    """Issue #5281: ``hosts=3`` submits 3 shard jobs and writes the shard map."""
    runner, shard_sizes = _fleet

    payload = _submit(tmp_path, hosts=3)

    assert payload["sharded"] is True
    assert len(payload["shards"]) == 3
    assert sorted(shard_sizes) == [3, 3, 4]
    assert len(runner.argvs_matching("launch", "--apply")) == 3
    document = json.loads(open(payload["manifest_path"]).read())
    assert document["hosts"] == 3


def test_submit_only_dispatches_uncapped_shards_under_one_deadline(
    tmp_path, _fleet, monkeypatch
):
    clock = _FakeClock()
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    fleet, _ = _fleet
    paid = []

    def runner(argv, timeout_s):
        if "--apply" in argv:
            paid.append((clock.now, timeout_s))
            clock.sleep(30)
        return fleet(argv, timeout_s)

    with pytest.raises(SimError) as err:
        _submit(tmp_path, hosts=3, batch={"capacity_wait_s": 60}, runner=runner)

    assert err.value.code == "batch_launch_budget_expired"
    assert paid == [(0, 60), (30, 30)]
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    assert [entry["state"] for entry in json.loads(path.read_text())["shards"]] == [
        "launched",
        "launched",
        "submitted",
    ]


@pytest.mark.parametrize(
    ("batch", "kwargs", "shards"),
    _SPLITS,
    ids=["max_units_per_job", "hosts", "split-ceiling"],
)
def test_a_cap_below_the_shard_count_is_refused_before_any_upload(
    tmp_path, _fleet, batch, kwargs, shards
):
    runner, shard_sizes = _fleet

    with pytest.raises(SimError) as err:
        _split(tmp_path, batch, kwargs, shards - 1)

    assert err.value.code == sbs.SUBMIT_ONLY_CONCURRENCY_CAP_CODE
    assert f"a request split into {shards} batch jobs" in str(err.value)
    assert f"batch.max_concurrent_jobs = {shards - 1}" in str(err.value)
    assert f"Raise the cap to at least {shards}, unset it, or run without" in str(
        err.value
    )
    assert runner.calls == [] and shard_sizes == []
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize(("field", "flag"), [(1, None), (None, 1), (3, 1), (1, 2)])
def test_the_request_field_and_the_override_are_each_the_effective_cap(
    tmp_path, _fleet, field, flag
):
    """The request field and ``--max-concurrent-jobs`` are each the effective
    cap, and the override wins over the field."""
    runner, _ = _fleet

    with pytest.raises(SimError) as err:
        _submit(
            tmp_path,
            batch={"max_units_per_job": 4, "max_concurrent_jobs": field},
            flag=flag,
        )

    assert err.value.code == sbs.SUBMIT_ONLY_CONCURRENCY_CAP_CODE
    assert "3 batch jobs" in str(err.value)
    assert f"max_concurrent_jobs = {flag if flag is not None else field}" in str(
        err.value
    )
    assert runner.calls == []


@pytest.mark.parametrize(
    ("field", "flag"), [(None, None), (3, None), (None, 5), (1, 3)]
)
def test_an_unset_or_sufficient_cap_submits_every_shard(tmp_path, _fleet, field, flag):
    runner, _ = _fleet

    payload = _submit(
        tmp_path,
        batch={"max_units_per_job": 4, "max_concurrent_jobs": field},
        flag=flag,
    )

    assert len(payload["shards"]) == 3
    assert len(runner.argvs_matching("launch", "--apply")) == 3


def test_a_one_job_request_submits_under_any_cap(tmp_path, monkeypatch, _fleet):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)

    payload = _submit(tmp_path, batch={"max_concurrent_jobs": 1})

    assert payload["job_id"] and "sharded" not in payload
    assert len(runner.argvs_matching("launch", "--apply")) == 1


def test_a_rerun_over_a_map_is_held_to_the_full_shard_count_and_leaves_it(
    tmp_path, _fleet
):
    """A re-run counts every recorded shard, launched or not, as a deck-list
    retry does; the refusal writes nothing, and the cap being no part of the
    request identity, raising it resumes the same map."""
    runner, _ = _fleet
    first = _split(tmp_path, {"max_units_per_job": 4}, {}, None)
    path = first["manifest_path"]
    before = open(path, "rb").read()
    calls = len(runner.calls)

    with pytest.raises(SimError) as err:
        _split(tmp_path, {"max_units_per_job": 4}, {}, 2)

    assert err.value.code == sbs.SUBMIT_ONLY_CONCURRENCY_CAP_CODE
    assert "3 batch jobs" in str(err.value)
    assert open(path, "rb").read() == before
    assert len(runner.calls) == calls

    resumed = _split(tmp_path, {"max_units_per_job": 4}, {}, 3)
    assert resumed["request_sha256"] == first["request_sha256"]
    assert [s["job_id"] for s in resumed["shards"]] == [
        s["job_id"] for s in first["shards"]
    ]
    assert len(runner.argvs_matching("launch", "--apply")) == 3
    assert len(runner.calls) == calls


def test_attach_accepts_a_cap_below_the_count_and_limits_collection(
    tmp_path, _fleet, monkeypatch
):
    runner, _ = _fleet
    first = _split(tmp_path, {"max_units_per_job": 4}, {}, None)
    capped = _ceiling_request(tmp_path, max_units_per_job=4, max_concurrent_jobs=1)
    widths = []
    executor = sim_remote.ThreadPoolExecutor

    def record_width(*, max_workers):
        widths.append(max_workers)
        return executor(max_workers=max_workers)

    monkeypatch.setattr(sim_remote, "ThreadPoolExecutor", record_width)

    corners, _, _ = _attach_shards(tmp_path, capped, first["manifest_path"])

    assert len(corners) == 10
    assert widths == [1]
    assert len(runner.argvs_matching("launch", "--apply")) == 3


def _cli_request(tmp_path, *, split=False, include_batch=True):
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1, 2, 3]},
        measurements=[_SET_MEASUREMENT],
        options={"timeout_s": 120},
    )
    if split:
        request["batch"]["job_ceiling_check"] = "split"
    if not include_batch:
        del request["batch"]
    path = tmp_path / "corners.json"
    path.write_text(json.dumps(request))
    return request, [
        "sim",
        str(path),
        "--backend",
        "batch",
        "-o",
        str(tmp_path / "out"),
        "--format",
        "json",
    ]


def _cli_error(capsys):
    stderr = capsys.readouterr().err
    return json.loads(stderr[stderr.index("{") :])["error"]


def test_cli_reports_the_refusal_and_writes_no_map(tmp_path, _fleet, capsys):
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path)

    assert (
        main(
            [
                *cli,
                "--submit-only",
                "--max-units-per-job",
                "2",
                "--max-concurrent-jobs",
                "1",
            ]
        )
        == 1
    )
    error = _cli_error(capsys)
    assert error["code"] == "submit_only_concurrency_cap"
    assert "2 batch jobs" in error["message"]
    assert all("get-object" in " ".join(argv) for argv in runner.calls)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(("ceiling", "cap"), [("360", "2"), ("600", "1")])
def test_cli_retry_uses_the_recorded_plan_after_the_ceiling_changes(
    tmp_path, capsys, monkeypatch, ceiling, cap
):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _, cli = _cli_request(tmp_path, split=True)
    submit = [*cli, "--submit-only"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "240")
    assert main(submit) == 0
    first = json.loads(capsys.readouterr().out)
    assert len(first["shards"]) == 4
    path = Path(first["manifest_path"])
    before = path.read_bytes()
    calls = len(runner.calls)

    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, ceiling)
    assert main([*submit, "--max-concurrent-jobs", cap]) == 1
    error = _cli_error(capsys)
    assert error["code"] == "submit_only_concurrency_cap"
    assert "4 batch jobs" in error["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])

    assert main([*submit, "--max-concurrent-jobs", "4"]) == 0
    retried = json.loads(capsys.readouterr().out)
    assert retried["job_ceiling"]["effective_hosts"] == 4
    assert retried["shards"] == first["shards"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])


def test_cli_retry_of_partial_map_uses_all_recorded_hosts(tmp_path, _fleet, capsys):
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path)
    submit = [*cli, "--submit-only", "--hosts", "4"]
    assert main(submit) == 0
    path = Path(json.loads(capsys.readouterr().out)["manifest_path"])
    document = json.loads(path.read_text())
    # Older writers published pending entries one at a time, before upload.
    first = document["shards"][0]
    document["shards"] = [sbm.pending_entry(0, first["job_id"], first["units_sha256"])]
    path.write_text(json.dumps(document))
    before, calls = path.read_bytes(), len(runner.calls)

    assert main([*submit, "--max-concurrent-jobs", "2"]) == 1
    error = _cli_error(capsys)
    assert error["code"] == sbs.SUBMIT_ONLY_CONCURRENCY_CAP_CODE
    assert "4 batch jobs" in error["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])

    assert main([*submit, "--max-concurrent-jobs", "4"]) == 0
    shards = json.loads(capsys.readouterr().out)["shards"]
    assert shards[0]["job_id"] == first["job_id"]
    assert [(s["unit_start"], s["unit_count"]) for s in shards] == [
        (i, 1) for i in range(4)
    ]
    assert json.loads(path.read_text())["hosts"] == 4


def test_retry_refuses_a_partial_map_that_disagrees_with_the_partition(
    tmp_path, _fleet
):
    runner, _ = _fleet
    path = Path(_submit(tmp_path, hosts=3)["manifest_path"])
    document = json.loads(path.read_text())
    row = document["shards"][1]
    row["index"] = 0
    document["shards"] = [row]
    path.write_text(json.dumps(document))
    before, calls = path.read_bytes(), len(runner.calls)

    with pytest.raises(SimError, match="cannot recover the 3 recorded shards") as err:
        _submit(tmp_path, hosts=3, flag=3)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert path.read_bytes() == before
    assert len(runner.calls) == calls


@pytest.mark.parametrize("field", ["index", "job_id"])
def test_retry_refuses_ambiguous_shard_rows(tmp_path, _fleet, field):
    runner, _ = _fleet
    path = Path(_submit(tmp_path, hosts=3)["manifest_path"])
    document = json.loads(path.read_text())
    document["shards"][1][field] = document["shards"][0][field]
    path.write_text(json.dumps(document))
    before, calls = path.read_bytes(), len(runner.calls)
    with pytest.raises(SimError, match="duplicate shard") as err:
        _submit(tmp_path, hosts=3)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert path.read_bytes() == before
    assert len(runner.calls) == calls


@pytest.mark.parametrize(
    "ceiling", ["240", "200"], ids=["needs-resplit", "no-unit-fits"]
)
def test_cli_retry_checks_the_ceiling_before_launching_a_submitted_shard(
    tmp_path, _fleet, capsys, monkeypatch, ceiling
):
    runner, _ = _fleet
    _, cli = _cli_request(tmp_path, split=True)
    submit = [*cli, "--submit-only"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "360")
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(submit) == 1
    capsys.readouterr()
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    assert [s["state"] for s in json.loads(path.read_text())["shards"]] == [
        "launched",
        "submitted",
    ]
    before, calls = path.read_bytes(), len(runner.calls)

    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, ceiling)
    assert main(submit) == 1
    assert _cli_error(capsys)["code"] == sb.BATCH_JOB_CEILING_CODE
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])


@pytest.mark.parametrize("digest", ["original", "missing", "null"])
def test_cli_retry_rejects_a_changed_worker_setting(
    tmp_path, _fleet, capsys, monkeypatch, digest
):
    runner, _ = _fleet
    request, cli = _cli_request(tmp_path, split=True)
    submit = [*cli, "--submit-only"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "240")
    assert main(submit) == 0
    path = Path(json.loads(capsys.readouterr().out)["manifest_path"])
    document = json.loads(path.read_bytes())
    if digest == "missing":
        del document["request_sha256"]
    elif digest == "null":
        document["request_sha256"] = None
    path.write_text(json.dumps(document))
    before, calls = path.read_bytes(), len(runner.calls)

    request["options"]["retry_on_convergence_error"] = True
    Path(cli[1]).write_text(json.dumps(request))
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "600")
    assert main(submit) == 1
    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    detail = (
        "options.retry_on_convergence_error"
        if digest == "original"
        else "request digest"
    )
    assert detail in error["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])


@pytest.mark.parametrize("legacy", [False, True], ids=["new-map", "legacy-empty-batch"])
def test_cli_attach_ignores_a_submit_cap_on_a_request_without_batch(
    tmp_path, _fleet, capsys, monkeypatch, legacy
):
    runner, _ = _fleet
    _grade_shard_reports(runner, monkeypatch)
    request, cli = _cli_request(tmp_path, include_batch=False)
    monkeypatch.setenv(
        sb.PROVISION_SCRIPT_ENV, str(tmp_path / "batch-fleet-provision.sh")
    )
    monkeypatch.setenv(sb.BUCKET_ENV, FAKE_BUCKET)
    cli += ["--hosts", "2"]

    assert main([*cli, "--submit-only", "--max-concurrent-jobs", "2"]) == 0
    submitted = json.loads(capsys.readouterr().out)
    path = Path(submitted["manifest_path"])
    manifest = json.loads(path.read_text())
    if legacy:
        manifest["request_sha256"] = sbs.legacy_request_sha256({**request, "batch": {}})
        path.write_text(json.dumps(manifest))
    else:
        assert manifest["request_sha256"] == sbs.legacy_request_sha256(request)
        assert manifest["request_sha256"] == submitted["request_sha256"]

    assert main([*cli, "--submit-only"]) == 0
    retry = json.loads(capsys.readouterr().out)
    assert retry["shards"] == submitted["shards"]
    assert retry["request_sha256"] == manifest["request_sha256"]
    assert json.loads(path.read_text())["request_sha256"] == manifest["request_sha256"]
    assert main([*cli, "--attach", str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [c["corner_id"] for c in report["corners"]] == [
        f"default/1.800V/{t}C" for t in range(4)
    ]
    assert json.loads(path.read_text())["request_sha256"] == manifest["request_sha256"]
