"""Deck-list batch jobs get the corner path's whole-job ceiling assessment and
a requested-vs-observed worker-pool diagnostic (issue #8243).

Same fake fleet as ``tests/test_sim_decks.py``: no paid infrastructure, and the
fake "executes" the staged worker request through the real worker, so the
pool the worker reports is a real ``environment.max_workers``.
"""

from __future__ import annotations

import json
from unittest.mock import ANY

import pytest

import test_sim_decks as decks_tests
import test_sim_decks_batch_split as split_tests
from klayout_tools import sim, sim_batch_plan
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_pool as pool
from klayout_tools.sim import SimError
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    run_local,
    write_request,
    write_stub_engine,
)

_BOUND_S = 30 + 120 + 120
_DONE = {"state": "done", "exit_code": "0"}
_OVER_CEILING = {
    "serial": (
        {"job_ceiling_check": "enforce", "max_job_seconds": 200},
        "whole-job ceiling of 200s",
    ),
    "stated": (
        {"job_ceiling_check": "enforce", "job_timeout_s": 6420},
        "batch.job_timeout_s 6420s",
    ),
}


def _deck_batch(tmp_path, **batch) -> dict:
    write_stub_engine(tmp_path)
    request = batch_deck_request(tmp_path)
    request["batch"].update(batch)
    return request


def _install_async(monkeypatch, fleet) -> list[str]:
    return decks_tests.TestBatchAsync.install(monkeypatch, fleet)


def _run_async(tmp_path, request, **kwargs) -> dict:
    return decks_tests.TestBatchAsync.run(tmp_path, request, **kwargs)


@pytest.mark.parametrize("name", sorted(_OVER_CEILING))
def test_over_ceiling_deck_list_is_refused_before_any_submit(
    tmp_path, monkeypatch, name
):
    batch, _match = _OVER_CEILING[name]
    fleet = _FakeFleet(dict(_DONE))
    calls = _install_async(monkeypatch, fleet)
    with pytest.raises(SimError) as err:
        _run_async(
            tmp_path,
            _deck_batch(tmp_path, **batch),
            artifacts_dir=str(tmp_path / "out"),
        )
    assert err.value.code == sb.BATCH_JOB_CEILING_CODE
    assert "refused before submission" in str(err.value)
    assert fleet.specs == {}
    assert calls == []
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("name", sorted(_OVER_CEILING))
def test_over_ceiling_deck_list_warns_and_submits_under_warn(
    tmp_path, monkeypatch, capsys, name
):
    batch, match = _OVER_CEILING[name]
    batch = {**batch, "job_ceiling_check": "warn"}
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = run_local(tmp_path, _deck_batch(tmp_path, **batch), outdir="out")
    assert report["status"] == "pass"
    assert fleet.spec is not None
    ceiling = report["environment"]["remote"]["job_ceiling"]
    assert ceiling["exceeds_ceiling"] is True
    assert ceiling["check"] == "warn"
    assert match in ceiling["warning"]
    stderr = capsys.readouterr().err
    assert f"klt sim: warning: {ceiling['warning']}" in stderr


@pytest.mark.parametrize("name", sorted(_OVER_CEILING))
def test_submit_only_refuses_an_over_ceiling_deck_list_before_any_submit(
    tmp_path, monkeypatch, name
):
    batch, _match = _OVER_CEILING[name]
    fleet = _FakeFleet(dict(_DONE))
    calls = _install_async(monkeypatch, fleet)
    with pytest.raises(SimError) as err:
        _run_async(
            tmp_path,
            _deck_batch(tmp_path, **batch),
            submit_only=True,
            artifacts_dir=str(tmp_path / "out"),
        )
    assert err.value.code == sb.BATCH_JOB_CEILING_CODE
    assert fleet.specs == {}
    assert calls == []


def test_submit_only_ceiling_takes_the_stated_bound(tmp_path, monkeypatch):
    _install_async(monkeypatch, _FakeFleet(dict(_DONE)))
    result = _run_async(
        tmp_path,
        _deck_batch(tmp_path, job_timeout_s=3400),
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
    )
    ceiling = result["job_ceiling"]
    assert ceiling["basis"] == "caller_job_timeout"
    assert ceiling["job_bound_s"] == 3400
    assert ceiling["exceeds_ceiling"] is False


def test_fitting_deck_list_gains_only_the_preflights_own_assessment(
    tmp_path, monkeypatch, capsys
):
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = run_local(tmp_path, _deck_batch(tmp_path), outdir="out")
    remote = report["environment"]["remote"]
    ceiling = remote["job_ceiling"]
    assert ceiling["unit_count"] == 1
    assert ceiling["per_unit_timeout_s"] == 150
    assert ceiling["job_bound_s"] == _BOUND_S
    assert ceiling["exceeds_ceiling"] is False
    assert ceiling["image_profile"] == "sim"
    assert "warning" not in ceiling
    assert pool.POOL_DIAGNOSTIC_KEY not in remote
    assert "klt sim: warning:" not in capsys.readouterr().err
    preflight = sim_batch_plan.preflight_batch_request(str(tmp_path / "request.json"))
    assert ceiling == preflight


@pytest.mark.parametrize("failure", ["poll_timeout", "failed_job", "interrupted"])
def test_synthesized_failure_reports_still_carry_the_assessment(
    tmp_path, monkeypatch, failure
):
    fleet = _FakeFleet({"state": "failed", "exit_code": "1", "detail": "boom"})
    fleet.fail_collect = True
    install_fake_batch(monkeypatch, fleet)

    def poll_timeout(config, job_id, **kwargs):
        raise sb.BatchPollTimeout("no terminal state", last_state="running")

    def interrupted(config, job_id, **kwargs):
        raise sb.BatchJobInterrupted("interrupted", interrupted_s=4.0)

    if failure == "poll_timeout":
        monkeypatch.setattr(sb, "poll_status", poll_timeout)
    elif failure == "interrupted":
        monkeypatch.setattr(sb, "poll_status", interrupted)
    report = run_local(tmp_path, _deck_batch(tmp_path), outdir="out")
    assert report["status"] == "error"
    remote = report["environment"]["remote"]
    assert remote["job_ceiling"]["job_bound_s"] == _BOUND_S
    assert report["environment"]["max_workers"] is None
    assert pool.POOL_DIAGNOSTIC_KEY not in remote


def test_attach_does_not_assess_the_ceiling(tmp_path, monkeypatch, capsys):
    calls = _install_async(monkeypatch, _FakeFleet(dict(_DONE)))
    request = _deck_batch(tmp_path, max_job_seconds=200)
    submitted = _run_async(tmp_path, request, submit_only=True)
    assert submitted["job_ceiling"]["exceeds_ceiling"] is True
    calls.clear()
    capsys.readouterr()
    attached = _run_async(
        tmp_path,
        request,
        attach_job_id=submitted["job_id"],
        artifacts_dir=str(tmp_path / "attached"),
    )
    assert attached["status"] == "pass"
    assert calls == ["poll", "collect"]
    assert "job_ceiling" not in attached["environment"]["remote"]
    assert "klt sim: warning:" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("requested", "cap", "expected"),
    [
        (8, "2", {"requested": 8, "observed": 2}),
        (8, None, None),
        (None, "2", None),
    ],
    ids=["mismatch", "equal", "unset"],
)
def test_pool_diagnostic_is_reported_only_on_a_mismatch(
    tmp_path, monkeypatch, capsys, requested, cap, expected
):
    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    request = _deck_batch(tmp_path)
    if requested is not None:
        request.setdefault("options", {})["max_workers"] = requested
    if cap is not None:
        monkeypatch.setenv(sim.MAX_WORKERS_ENV, cap)
    report = run_local(tmp_path, request, outdir="out")
    remote = report["environment"]["remote"]
    stderr = capsys.readouterr().err
    if expected is None:
        assert pool.POOL_DIAGNOSTIC_KEY not in remote
        assert "options.max_workers asked for" not in stderr
        return
    diagnostic = remote[pool.POOL_DIAGNOSTIC_KEY]
    assert diagnostic == {
        "code": pool.BATCH_MAX_WORKERS_MISMATCH_CODE,
        "severity": "warning",
        "message": ANY,
        **expected,
    }
    assert report["environment"]["max_workers"] == 2
    assert f"klt sim: warning: {diagnostic['message']}" in stderr
    assert (
        "asked for 8 workers but the fleet worker ran the deck list on a pool of 2"
        in diagnostic["message"]
    )


_FAILED_JOB = {"state": "failed", "exit_code": "1", "detail": "boom"}
_TIMED_OUT_JOB = {"state": "timeout", "exit_code": "124"}


@pytest.mark.parametrize(
    ("failure", "cap", "observed"),
    [
        ("failed", "2", 2),
        ("failed", "8", 8),
        ("timeout", "2", 2),
        ("unrecovered", "2", None),
        ("poll_timeout", "2", None),
    ],
    ids=[
        "failed-mismatch",
        "failed-match",
        "timeout-mismatch",
        "unrecovered",
        "poll-timeout",
    ],
)
def test_failed_job_compares_the_pool_of_a_recovered_deck_report(
    tmp_path, monkeypatch, capsys, failure, cap, observed
):
    """Issue #8251: a job that finished failed/timeout but whose collected
    outputs hold a complete deck report carries the worker's real pool, so it
    gets the success path's comparison and warning; a synthesized failure
    report (no pool) stays without one even when a pool was requested."""
    status = _TIMED_OUT_JOB if failure == "timeout" else _FAILED_JOB
    install_fake_batch(
        monkeypatch, _FakeFleet(dict(status), fail_collect=failure == "unrecovered")
    )
    if failure == "poll_timeout":

        def poll_timeout(config, job_id, **kwargs):
            raise sb.BatchPollTimeout("no terminal state", last_state="running")

        monkeypatch.setattr(sb, "poll_status", poll_timeout)
    request = _deck_batch(tmp_path)
    request["options"]["max_workers"] = 8
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, cap)
    report = run_local(tmp_path, request, outdir="out")
    remote = report["environment"]["remote"]
    stderr = capsys.readouterr().err
    assert report["environment"]["max_workers"] == observed
    if observed != 2:
        assert pool.POOL_DIAGNOSTIC_KEY not in remote
        assert "options.max_workers asked for" not in stderr
        return
    diagnostic = remote[pool.POOL_DIAGNOSTIC_KEY]
    assert diagnostic["code"] == pool.BATCH_MAX_WORKERS_MISMATCH_CODE
    assert (diagnostic["requested"], diagnostic["observed"]) == (8, 2)
    assert f"klt sim: warning: {diagnostic['message']}" in stderr


def test_cli_json_defers_a_recovered_reports_pool_warning_to_stderr(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main

    install_fake_batch(monkeypatch, _FakeFleet(dict(_FAILED_JOB)))
    request = _deck_batch(tmp_path)
    request["options"]["max_workers"] = 8
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    path = write_request(tmp_path, request)
    argv = ["sim", str(path), "--backend", "batch", "--format", "json"]
    assert main(argv) == 0
    out, err = capsys.readouterr()
    report = json.loads(out)
    diagnostic = report["environment"]["remote"][pool.POOL_DIAGNOSTIC_KEY]
    assert (diagnostic["requested"], diagnostic["observed"]) == (8, 2)
    assert f"klt sim: warning: {diagnostic['message']}" in err


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"environment": None},
        {"environment": {}},
        {"environment": {"max_workers": None}},
        {"environment": {"max_workers": "2"}},
        {"environment": {"max_workers": True}},
    ],
    ids=["no-environment", "null", "absent", "null-pool", "string", "bool"],
)
def test_no_pool_diagnostic_without_a_reported_pool(report):
    worker_request = {"options": {"max_workers": 8}}
    assert pool.pool_mismatch_diagnostic(worker_request, report) is None
    assert pool.annotate_pool(dict(report), worker_request) is None


@pytest.mark.parametrize(
    "options", [{}, {"max_workers": None}, {"max_workers": "8"}, None]
)
def test_no_pool_diagnostic_without_a_requested_pool(options):
    report = {"environment": {"max_workers": 2}}
    assert pool.pool_mismatch_diagnostic({"options": options}, report) is None
    assert pool.annotate_pool({"environment": {"max_workers": 2}}, {}) is None


def test_no_pool_diagnostic_when_the_memory_cap_set_the_pool(capsys):
    """Issue #8373: a worker pool that the worker's own ``environment
    .memory_cap`` set is the pool the request asked for -- ``max_workers``
    bounded by ``options.mem_per_worker_mb`` -- not a stale-runner skew."""
    worker_request = {"options": {"max_workers": 8, "mem_per_worker_mb": 4616}}
    report = {
        "environment": {
            "max_workers": 6,
            "mem_per_worker_mb": 4616,
            "memory_cap": {"workers": 6, "available_bytes": 32 * 1024**3},
        }
    }
    assert pool.pool_mismatch_diagnostic(worker_request, report) is None
    assert pool.annotate_pool(report, worker_request) is None
    assert "remote" not in report["environment"]
    assert "options.max_workers asked for" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "memory_cap",
    [
        {"workers": 4, "available_bytes": 32 * 1024**3},
        {"workers": None},
        {},
        None,
        "6",
    ],
    ids=["cap-allowed-more", "null-workers", "empty", "null", "string"],
)
def test_pool_diagnostic_survives_a_memory_cap_that_did_not_set_the_pool(memory_cap):
    report = {"environment": {"max_workers": 2, "memory_cap": memory_cap}}
    diagnostic = pool.pool_mismatch_diagnostic({"options": {"max_workers": 8}}, report)
    assert diagnostic is not None
    assert "KLT_SIM_MAX_WORKERS" in diagnostic["message"]


def test_pool_diagnostic_shape():
    diagnostic = pool.pool_mismatch_diagnostic(
        {"options": {"max_workers": 8}}, {"environment": {"max_workers": 2}}
    )
    assert diagnostic == {
        "code": "batch_max_workers_mismatch",
        "severity": "warning",
        "message": ANY,
        "requested": 8,
        "observed": 2,
    }
    assert "KLT_SIM_MAX_WORKERS" in diagnostic["message"]
    assert "environment.remote.job_ceiling" in diagnostic["message"]


def test_cli_json_keeps_stdout_a_clean_report_and_stderr_the_lines(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main

    install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    request = _deck_batch(tmp_path)
    request["options"]["max_workers"] = 8
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    path = write_request(tmp_path, request)
    argv = ["sim", str(path), "--backend", "batch", "--format", "json"]
    assert main(argv) == 0
    out, err = capsys.readouterr()
    report = json.loads(out)
    remote = report["environment"]["remote"]
    assert remote["job_ceiling"]["job_bound_s"] == _BOUND_S
    assert remote[pool.POOL_DIAGNOSTIC_KEY]["requested"] == 8
    assert "klt sim: warning: options.max_workers asked for 8 workers" in err
    request = _deck_batch(tmp_path, job_ceiling_check="enforce", max_job_seconds=200)
    write_request(tmp_path, request)
    assert main(argv) == 1
    out, err = capsys.readouterr()
    assert out == ""
    envelope = json.loads(err)
    assert envelope["error"]["code"] == sb.BATCH_JOB_CEILING_CODE


def test_split_refuses_an_over_ceiling_slice_before_any_submit(tmp_path, monkeypatch):
    fleet = split_tests._MultiFleet()
    split_tests._install(monkeypatch, fleet)
    request = split_tests._request(
        tmp_path, count=5, max_units_per_job=2, max_job_seconds=170
    )
    with pytest.raises(SimError) as err:
        run_local(tmp_path, request, outdir="out")
    assert err.value.code == sb.BATCH_JOB_CEILING_CODE
    assert fleet.specs == {}


#: ``batch_deck_request`` holds two decks (30 s and the 120 s default), so its
#: bound is 270 s against this 200 s ceiling, and a cap of 2 or more leaves it
#: as that one over-ceiling slice.
_CAPPED_OVER_CEILING = {"job_ceiling_check": "warn", "max_job_seconds": 200}


@pytest.mark.parametrize(
    ("via", "cap"),
    [
        ("none", None),
        ("flag", 2),
        ("flag", 20),
        ("request", 2),
        ("request", 20),
    ],
    ids=[
        "no-cap",
        "flag-cap-equals-decks",
        "flag-cap-above-decks",
        "request-cap-equals-decks",
        "request-cap-above-decks",
    ],
)
def test_an_over_ceiling_deck_list_warns_uncapped_but_a_cap_makes_it_refused(
    tmp_path, monkeypatch, capsys, via, cap
):
    """Issue #11105: under the default ``warn`` an over-ceiling deck list is
    warned about and submitted, but a cap takes the split branch, which
    refuses any over-ceiling slice whatever ``job_ceiling_check`` says -- even
    a cap at least the deck count, which leaves the list as that same single
    slice. A cap slices by count; it never sizes slices by time."""
    request = _deck_batch(tmp_path, **_CAPPED_OVER_CEILING)
    overrides = {}
    if via == "request":
        request["batch"]["max_units_per_job"] = cap
    elif via == "flag":
        overrides["max_units_per_job"] = cap
    fleet = _FakeFleet(dict(_DONE))
    calls = _install_async(monkeypatch, fleet)
    if cap is None:
        report = _run_async(tmp_path, request, **overrides)
        assert report["status"] == "pass"
        assert calls == ["submit", "launch", "poll", "collect"]
        ceiling = report["environment"]["remote"]["job_ceiling"]
        assert ceiling["exceeds_ceiling"] is True
        assert ceiling["check"] == "warn"
        assert "split" not in ceiling
        assert f"klt sim: warning: {ceiling['warning']}" in capsys.readouterr().err
        return
    with pytest.raises(SimError) as err:
        _run_async(tmp_path, request, **overrides)
    assert err.value.code == sb.BATCH_JOB_CEILING_CODE
    assert "refused before submission" in str(err.value)
    assert "whole-job ceiling of 200s" in str(err.value)
    assert fleet.specs == {}
    assert calls == []
    assert not (tmp_path / "out").exists()


def test_merged_split_report_keeps_the_pool_diagnostic(tmp_path, monkeypatch):
    fleet = split_tests._MultiFleet()
    split_tests._install(monkeypatch, fleet)
    request = split_tests._request(tmp_path, count=5, max_units_per_job=2)
    request["options"]["max_workers"] = 8
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    report = run_local(tmp_path, request, outdir="out")
    assert report["status"] == "pass"
    assert len(fleet.specs) == 3
    remote = report["environment"]["remote"]
    assert remote["split"] is True
    assert remote[pool.POOL_DIAGNOSTIC_KEY]["requested"] == 8
    assert remote[pool.POOL_DIAGNOSTIC_KEY]["observed"] == 2
    assert pool.split_pool_diagnostic([{"environment": {}}]) == {}
    assert pool.split_pool_diagnostic([]) == {}


@pytest.mark.parametrize("shard_state", ["done", "failed"], ids=["done", "recovered"])
def test_reattached_split_report_keeps_the_pool_diagnostic(
    tmp_path, monkeypatch, shard_state
):
    """Issue #8251: ``--attach <shard map>`` merges through ``merge_reports``
    like the blocking run, so the diagnostic survives whether the shards are
    done or recovered from a failed job."""
    fleet = split_tests._MultiFleet()
    split_tests._install(monkeypatch, fleet)
    request = split_tests._request(tmp_path, count=5, max_units_per_job=2)
    request["options"]["max_workers"] = 8
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    run_local(tmp_path, request, outdir="out")
    if shard_state == "failed":
        for job_id in fleet.specs:
            fleet.statuses[job_id] = dict(_FAILED_JOB)
    path = write_request(tmp_path, request)
    report = sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
        max_units_per_job=2,
    )
    remote = report["environment"]["remote"]
    assert remote["split"] is True
    assert remote["shard_count"] == 3
    assert remote[pool.POOL_DIAGNOSTIC_KEY]["requested"] == 8
    assert remote[pool.POOL_DIAGNOSTIC_KEY]["observed"] == 2


def test_dry_run_refuses_what_the_submit_refuses(tmp_path, monkeypatch, capsys):
    calls: list[str] = []
    for name in ("submit_job", "launch_job", "poll_status", "collect_outputs"):
        monkeypatch.setattr(sb, name, lambda *a, _n=name, **k: calls.append(_n))
    for batch, _match in _OVER_CEILING.values():
        path = write_request(tmp_path, _deck_batch(tmp_path, **batch))
        with pytest.raises(SimError) as err:
            sim.run_sim(str(path), backend="batch", dry_run=True)
        assert err.value.code == sb.BATCH_JOB_CEILING_CODE
    assert calls == []
    path = write_request(
        tmp_path, _deck_batch(tmp_path, job_ceiling_check="warn", max_job_seconds=200)
    )
    report = sim.run_sim(str(path), backend="batch", dry_run=True)
    assert report["dry_run"] is True
    # Issue #10488: the assessment rides the report, its warning included.
    ceiling = report["job_ceiling"]
    assert ceiling["exceeds_ceiling"] is True
    assert "whole-job ceiling of 200s" in ceiling["warning"]
    assert f"klt sim: warning: {ceiling['warning']}" in capsys.readouterr().err
