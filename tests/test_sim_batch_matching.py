"""Opt-in collection by content identity through the blocking sim entry points."""

# ruff: noqa: F811 (fixtures from the lookup suite)
from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch
from klayout_tools.cli import main
from klayout_tools.sim_batch_content_identity import NOT_ESTABLISHED
from test_sim_batch import _CAPACITY_REFUSAL, _capture, _status
from test_sim_batch_find_completed import (
    _edit,
    _points,
    _request,
    _submit,
    finished,  # noqa: F401 -- fixture
    store,  # noqa: F401
)
from test_sim_batch_fleet_status import AT, instance, inventory


def _run(path, outdir, **kwargs):
    return sim.run_sim(path, reuse_matching=True, artifacts_dir=str(outdir), **kwargs)


def _finish_new_jobs(store, monkeypatch):
    """Every fresh launch immediately finishes its submitted slice."""
    points = _points()

    def run(argv, timeout_s):
        response = store(argv, timeout_s)
        if "launch" in argv:
            job = argv[argv.index("--job") + 1]
            metadata = store.metadata[f"jobs/{job}/job.json"]
            count = int(metadata["unit-count"])
            for start in range(len(points) - count + 1):
                sent = points[start : start + count]
                if sim_batch._units_digest(sent) == metadata["units-sha256"]:
                    store.finish(job, sent)
                    break
            else:
                pytest.fail(f"unknown unit slice for {job}")
        return response

    monkeypatch.setattr(sim_batch, "_run_subprocess", run)


def _ids(report):
    return [(row["corner_id"], row["job_id"]) for row in report["corners"]]


def test_default_still_launches_the_full_request(
    tmp_path, store, finished, monkeypatch
):
    path, old = finished
    _finish_new_jobs(store, monkeypatch)

    report = sim.run_sim(path, artifacts_dir=str(tmp_path / "new"))

    assert "batch_reuse" not in report["environment"]
    assert not any("CommonPrefixes[].Prefix" in c for c in store.calls)
    (launch,) = [c for c in store.writes() if "launch" in c]
    new = launch[launch.index("--job") + 1]
    assert new != old
    assert _ids(report) == [(p.corner_id, new) for p in _points()]


@pytest.mark.parametrize("hosts", [1, 2])
def test_collects_from_a_fresh_directory_and_ignores_new_split(tmp_path, store, hosts):
    path = _request(tmp_path / "req")
    jobs = _submit(path, tmp_path / "first", hosts=hosts)
    points = _points()
    n = len(points) // hosts
    for i, job in enumerate(jobs):
        store.finish(job, points[i * n : (i + 1) * n])
        key = f"jobs/{job}/outputs/report.json"
        worker = json.loads(store.objects[key])
        worker["corners"].reverse()
        # A failed measurement in one job remains a failure in the merged verdict.
        if i == 0:
            worker["corners"][0]["status"] = "fail"
        store.objects[key] = json.dumps(worker)
    store.calls.clear()

    report = _run(path, tmp_path / "other", hosts=4)

    assert report["status"] == "fail"
    assert _ids(report) == [(p.corner_id, jobs[i // n]) for i, p in enumerate(points)]
    reuse = report["environment"]["batch_reuse"]
    assert reuse["reused"] is True
    assert reuse["not_established"] == list(NOT_ESTABLISHED)
    assert report["environment"]["netlist_sha256_scope"] == "client-at-collection"
    assert store.writes() == []


@pytest.mark.parametrize("ready", ["running", "allocated"])
def test_combines_results_and_inflight_work(tmp_path, store, monkeypatch, ready):
    path = _request(tmp_path / "req")
    first, second = _submit(path, tmp_path / "first", hosts=2)
    points = _points()
    store.finish(first, points[:2])
    if ready == "running":
        store.objects[f"jobs/{second}/status.json"] = _status("running")
    store.calls.clear()

    def run(argv, timeout):
        response = store(argv, timeout)
        if "status" in argv:
            return fake_completed(json.dumps(inventory(instance("i-1234", second, AT))))
        if "cp" in argv and f"/{second}/job.json" in " ".join(argv):
            store.finish(second, points[2:])
        return response

    monkeypatch.setattr(sim_batch, "_run_subprocess", run)
    report = _run(path, tmp_path / "new")
    assert _ids(report) == [
        (p.corner_id, first if i < 2 else second) for i, p in enumerate(points)
    ]
    assert sum("status" in c for c in store.calls) == (ready == "allocated")
    assert store.writes() == []


def test_timed_out_wait_names_job_and_units(tmp_path, store):
    path = _request(tmp_path / "req")
    (job,) = _submit(path, tmp_path / "first")
    store.objects[f"jobs/{job}/status.json"] = _status("running")
    _edit(path, batch__poll_timeout_s=0.01)
    store.calls.clear()

    report = _run(path, tmp_path / "new")

    assert report["status"] == "error"
    assert _ids(report) == [(p.corner_id, job) for p in _points()]
    assert all(
        c["diagnostics"][0]["code"] == "batch_poll_timeout" for c in report["corners"]
    )
    assert store.writes() == []


def _stage_refused_job(path, tmp_path, store):
    store.failures["launch"] = fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
    with pytest.raises(sim.SimError) as refused:
        _submit(path, tmp_path / "first", capacity_wait_s=0)
    assert refused.value.code == "batch_no_capacity"
    del store.failures["launch"]


def _prepare_miss(kind, path, tmp_path, store):
    if kind == "empty":
        return
    if kind == "unavailable":
        body = Path(path).with_name("body.spice")
        body.write_text(body.read_text() + '.include "$PDK_ROOT/sky130A/x.spice"\n')
        return
    if kind == "staged":
        _stage_refused_job(path, tmp_path, store)
        return
    old = _submit(path, tmp_path / "first", hosts=2)
    if kind == "partial":
        store.finish(old[0], _points()[:2])
    elif kind == "resultless":
        for job in old:
            store.finish(job, [], state="failed", exit_code="1")
    elif kind == "legacy":
        for job in old:
            del store.metadata[f"jobs/{job}/job.json"]["input-sha256"]


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("empty", "no_matches"),
        ("legacy", "no_matches"),
        ("resultless", "incomplete_coverage"),
        ("staged", "incomplete_coverage"),
        ("partial", "incomplete_coverage"),
        ("unavailable", "identity_unavailable"),
    ],
)
def test_all_or_nothing_fresh_fallback(tmp_path, store, monkeypatch, kind, reason):
    path = _request(tmp_path / "req")
    _prepare_miss(kind, path, tmp_path, store)
    store.calls.clear()
    # No allocated instances for the staged or missing shard.
    store.failures["status --json"] = fake_completed(json.dumps(inventory()))
    _finish_new_jobs(store, monkeypatch)

    report = _run(path, tmp_path / "new", hosts=2)

    reuse = report["environment"]["batch_reuse"]
    assert reuse["reused"] is False
    assert reuse["reason"] == reason
    if kind == "unavailable":
        assert reuse["input_sha256"] is None
        assert "only the worker reads" in reuse["detail"]
        assert not any("CommonPrefixes[].Prefix" in c for c in store.calls)
    if kind == "partial":
        assert reuse["missing_units"] == [p.corner_id for p in _points()[2:]]
    launches = [c[c.index("--job") + 1] for c in store.writes() if "launch" in c]
    assert len(launches) == 2
    assert set(launches) == {job for _, job in _ids(report)}
    assert [cid for cid, _ in _ids(report)] == [p.corner_id for p in _points()]


@pytest.mark.parametrize(
    "failing", ["list-objects-v2", "head-object", "status.json -", "outputs/ "]
)
def test_store_and_collection_errors_never_submit(tmp_path, store, finished, failing):
    path, job = finished
    store.failures[failing] = fake_completed(returncode=1, stderr="read failed")

    with pytest.raises(sim.SimError, match="read failed"):
        _run(path, tmp_path / "new")

    assert store.writes() == []


@pytest.mark.parametrize(
    ("capture", "code"),
    [(None, "pdk_stamp_not_comparable"), (_capture(), "pdk_stamp_mismatch")],
)
def test_collected_worker_must_match_required_pdk(tmp_path, store, capture, code):
    path = _request(tmp_path / "req")
    _edit(path, models__pdk_expect={"stamp_sha256": "b" * 64})
    (job,) = _submit(path, tmp_path / "first", require_pdk_match=True)
    store.finish(job, _points())
    if capture:
        store.objects[f"jobs/{job}/outputs/worker_environment.json"] = capture
    store.calls.clear()

    report = _run(path, tmp_path / "new", require_pdk_match=True)

    assert report["status"] == "error"
    assert all(c["diagnostics"][0]["code"] == code for c in report["corners"])
    assert report["environment"]["batch_reuse"]["reused"] is True
    assert store.writes() == []


def test_engine_version_pin_applies_to_each_reused_shard(tmp_path, store):
    path = _request(tmp_path / "req", engine_version=">=46")
    jobs = _submit(path, tmp_path / "first", hosts=2)
    points = _points()
    for i, job in enumerate(jobs):
        store.finish(job, points[2 * i : 2 * i + 2])
    store.calls.clear()
    matched = _run(path, tmp_path / "matching")
    assert matched["status"] == "not_checked"  # The request has no measurement limits.
    assert matched["environment"]["engine_version"] == "46"

    key = f"jobs/{jobs[0]}/outputs/report.json"
    worker = json.loads(store.objects[key])
    worker["environment"]["engine_version"] = "45"
    store.objects[key] = json.dumps(worker)

    with pytest.raises(sim.SimError, match="found ngspice 45") as exc:
        _run(path, tmp_path / "other")

    assert exc.value.code == "engine_version_unmet"
    assert exc.value.details["job_id"] == jobs[0]
    assert exc.value.details["units"] == [p.corner_id for p in points[:2]]
    assert store.writes() == []


@pytest.mark.parametrize(
    "fields",
    [
        {"decks": [{"id": "a", "netlist": "x"}]},
        {"commands": [{"id": "x", "argv": ["true"]}]},
        {"backend": "local"},
        {"options": {"resume": True}},
    ],
)
def test_unsupported_request_gets_usage_error(tmp_path, store, capsys, fields):
    path = _request(tmp_path / "req", **fields)
    assert main(["sim", path, "--reuse-matching"]) == 2
    assert "--reuse-matching requires" in capsys.readouterr().err
    assert not store.calls


@pytest.mark.parametrize(
    "flags",
    [
        ["--submit-only"],
        ["--attach", "j"],
        ["--dry-run"],
        ["--resume"],
        ["--batch-set", "r"],
        ["--check", "r"],
        ["--regrade", "r"],
        ["--op-lint"],
        ["--check-models", "r"],
        ["--find-completed"],
        ["--cancel", "j"],
        ["--list-jobs"],
        ["--job-status", "j"],
    ],
)
def test_cli_refuses_other_modes(store, capsys, flags):
    assert main(["sim", "--reuse-matching", *flags]) == 2
    assert "--reuse-matching" in capsys.readouterr().err
    assert not store.calls


def test_overlapping_slices_each_supply_only_their_assigned_units(
    tmp_path, store, monkeypatch
):
    """A finished half overlaps a running whole job. Collect both exactly once."""
    path = _request(tmp_path / "req", options={"keep_artifacts": True})
    half, other = _submit(path, tmp_path / "first", hosts=2)
    (whole,) = _submit(path, tmp_path / "second")
    store.finish(half, _points()[:2])
    store.finish(other, [], state="failed", exit_code="1")
    store.objects[f"jobs/{whole}/status.json"] = _status("running")
    store.calls.clear()

    def run(argv, timeout):
        result = store(argv, timeout)
        if "cp" in argv and f"/{whole}/job.json" in " ".join(argv):
            store.finish(whole, _points())
        return result

    monkeypatch.setattr(sim_batch, "_run_subprocess", run)
    report = _run(path, tmp_path / "other")

    assert _ids(report) == [
        (p.corner_id, half if i < 2 else whole) for i, p in enumerate(_points())
    ]
    assert {
        entry["job_id"]: entry["corner_ids"]
        for entry in report["environment"]["remote"]["fleet"]
    } == {
        half: [p.corner_id for p in _points()[:2]],
        whole: [p.corner_id for p in _points()[2:]],
    }
    assert len([c for c in store.calls if "--recursive" in c]) == 2
    assert store.writes() == []


@pytest.mark.parametrize("damage", ["corrupt", "duplicate", "missing", "poll_read"])
def test_selected_job_failure_reports_source_without_replacement(
    tmp_path, monkeypatch, store, finished, damage
):
    path, job = finished
    key = f"jobs/{job}/outputs/report.json"
    worker = json.loads(store.objects[key])
    if damage == "corrupt":
        store.objects[key] = "{"
    elif damage == "duplicate":
        worker["corners"].append(worker["corners"][0])
        store.objects[key] = json.dumps(worker)
    elif damage == "missing":
        del worker["corners"][0]["corner_id"]
        store.objects[key] = json.dumps(worker)
    else:

        def run(argv, timeout):
            if "cp" in argv and f"/{job}/job.json" in " ".join(argv):
                store.failures["status.json -"] = fake_completed(
                    returncode=1, stderr="read failed"
                )
            return store(argv, timeout)

        monkeypatch.setattr(sim_batch, "_run_subprocess", run)
    with pytest.raises(sim.SimError, match=job) as exc:
        _run(path, tmp_path / "new")

    assert exc.value.details["job_id"] == job
    assert set(exc.value.details["units"]) == {p.corner_id for p in _points()}
    assert store.writes() == []


def test_unreadable_pending_allocation_is_an_error(tmp_path, store):
    path = _request(tmp_path / "req")
    _submit(path, tmp_path / "first")
    store.calls.clear()
    store.failures["status --json"] = fake_completed(
        returncode=1, stderr="missing fleet"
    )
    with pytest.raises(sim.SimError, match="missing fleet"):
        _run(path, tmp_path / "new")
    assert store.writes() == []


def test_cli_text_and_saved_report_disclose_reuse(tmp_path, store, finished, capsys):
    path, job = finished
    outdir = tmp_path / "new"
    code = main(["sim", path, "--reuse-matching", "-o", str(outdir)])
    stdout = capsys.readouterr().out
    assert job in stdout and "worker's PDK revision" in stdout
    saved = json.loads((outdir / "report.json").read_text())
    assert code == 4  # This request has no measurements to check.
    assert saved["status"] == "not_checked"
    assert saved["environment"]["batch_reuse"]["reused"]
    assert store.writes() == []
