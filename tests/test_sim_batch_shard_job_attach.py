"""Attaching one shard of a sharded ``--submit-only`` by its job id keeps the
shard map its siblings are collected through (issue #10913), and a job id
with no receipt or map tying it to the request is held to the requested
units by identity (issue #11633); a sibling of test_sim_batch_shard_attach.py,
which is at the file-size limit."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_complete as sbc
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)

_PIN = "a" * 64  # the stamp `require_pdk_match` expects
_OTHER = "b" * 64
_CORNER_IDS = [f"tt_1.800_{temp}" for temp in range(4)]
#: The same four units as an echoing worker names them.
_UNIT_IDS = [f"default/novdd/{temp}C" for temp in range(4)]


def _fleet(monkeypatch, *, shard_stamps=None, echo=False):
    """``_split_runner``'s fake fleet, answering each shard's first unit
    (its temperature) with the worker PDK stamp ``shard_stamps`` maps it to.
    ``echo``: each shard's report names its units as the request does.
    Returns the runner, for the launches it saw."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    pdk = json.loads(_capture())["pdk"]
    inner = sb._run_subprocess

    def _register(argv, timeout_s):
        captured = uploaded_request_of(argv)
        result = inner(argv, timeout_s)
        if captured is None:
            return result
        document, job_id = captured
        if echo:
            points = sim._corner_points_from_wire(document["_explicit_points"])
            runner.outputs_by_job[job_id] = {"report.json": _sim_report(points=points)}
        if shard_stamps is not None:
            first = int(document["_explicit_points"][0]["temperature_c"])
            runner.outputs_by_job[job_id]["worker_environment.json"] = _capture(
                pdk={**pdk, "stamp_sha256": shard_stamps[first]}
            )
        return result

    monkeypatch.setattr(sb, "_run_subprocess", _register)
    return runner


def _request(tmp_path, *, gated=False, corners=None):
    """Four corners (``corners`` to say others); ``gated``:
    ``options.require_pdk_match`` against a pin the first shard's worker does
    not report, so its units are withheld."""
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path, corners=corners or {"temperature_c": [0, 1, 2, 3]}
    )
    if gated:
        request["options"] = {"require_pdk_match": True}
        request["models"]["pdk_expect"] = {"stamp_sha256": _PIN}
    return str(_write_request(tmp_path, request))


def _submit(tmp_path, monkeypatch, *, gated=False, echo=False):
    """A ``--submit-only --hosts 2`` run: ``(runner, request path, payload,
    the submit's artifacts dir)``."""
    runner = _fleet(
        monkeypatch,
        shard_stamps={0: _OTHER, 2: _PIN} if gated else None,
        echo=echo,
    )
    path = _request(tmp_path, gated=gated)
    out = str(tmp_path / "artifacts")
    payload = sim.run_sim(path, submit_only=True, hosts=2, artifacts_dir=out)
    return runner, path, payload, out


def _jobs(manifest_path):
    """The job ids the shard map lists, in shard order."""
    with open(manifest_path, encoding="utf-8") as handle:
        return [shard["job_id"] for shard in json.load(handle)["shards"]]


def test_attach_one_shard_by_job_id_keeps_the_map(tmp_path, monkeypatch, capsys):
    runner, path, payload, out = _submit(tmp_path, monkeypatch)
    manifest = payload["manifest_path"]
    jobs = _jobs(manifest)
    launches = len(runner.argvs_matching("launch"))
    assert len(jobs) == 2

    report = sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS[:2]
    assert report["environment"]["remote"]["shard"] == {
        "unit_start": 0,
        "unit_count": 2,
        "request_unit_count": 4,
    }
    assert f"--attach {jobs[0]}: the shard map in {out} narrows this request's 4" in (
        capsys.readouterr().err
    )
    assert {c["job_id"] for c in report["corners"]} == {jobs[0]}
    assert len(runner.argvs_matching("launch")) == launches
    assert _jobs(manifest) == jobs  # the sibling shard is still collectible
    assert not os.path.exists(sbc.record_path(out))


@pytest.mark.parametrize(
    "damage", ["corrupt-units", "bad-legacy-digest", "bad-legacy-hosts"]
)
def test_bare_attach_refuses_a_shard_with_unverifiable_units(
    tmp_path, monkeypatch, damage
):
    runner, path, payload, out = _submit(tmp_path, monkeypatch)
    manifest = Path(payload["manifest_path"])
    document = json.loads(manifest.read_text())
    entry = document["shards"][0]
    if damage == "corrupt-units":
        entry["units"] = document["shards"][1]["units"]
    else:
        entry.pop("units")
        if damage == "bad-legacy-digest":
            entry["units_sha256"] = "bad-digest"
        else:
            document["hosts"] = "invalid"
    manifest.write_text(json.dumps(document))
    calls = len(runner.calls)

    with pytest.raises(sim.SimError, match="cannot recover the shard's units") as error:
        sim.run_sim(path, attach_job_id=entry["job_id"], artifacts_dir=out)

    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert len(runner.calls) == calls


def test_map_attach_after_a_one_shard_attach_collects_both_and_launches_nothing(
    tmp_path, monkeypatch
):
    runner, path, payload, out = _submit(tmp_path, monkeypatch)
    manifest = payload["manifest_path"]
    jobs = _jobs(manifest)
    sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)
    launches = len(runner.argvs_matching("launch"))

    report = sim.run_sim(path, attach_job_id=manifest, artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert [
        shard["job_id"] for shard in report["environment"]["remote"]["fleet"]
    ] == jobs
    assert len(runner.argvs_matching("launch")) == launches


def test_a_shard_withheld_by_require_pdk_match_keeps_the_map(tmp_path, monkeypatch):
    _, path, payload, out = _submit(tmp_path, monkeypatch, gated=True)
    manifest = payload["manifest_path"]
    jobs = _jobs(manifest)

    report = sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)

    assert [c["status"] for c in report["corners"]] == ["error", "error"]
    assert {d["code"] for c in report["corners"] for d in c["diagnostics"]} == {
        "pdk_stamp_mismatch"
    }
    assert _jobs(manifest) == jobs
    assert not os.path.exists(sbc.record_path(out))


def test_unsharded_attach_by_job_id_is_unchanged(tmp_path, monkeypatch):
    """No map lists the job: the attach writes no completion record and
    leaves the submit receipt, as before. That receipt ties the job to the
    request, so the worker's underscore labels collect (#11633)."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    points = sim.expand_corners({"temperature_c": list(range(4))}, [])
    runner.outputs = {"report.json": _sim_report(_CORNER_IDS, points=points)}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    path = _request(tmp_path)
    out = str(tmp_path / "artifacts")
    submitted = sim.run_sim(path, submit_only=True, artifacts_dir=out)
    assert "sharded" not in submitted

    report = sim.run_sim(path, attach_job_id=submitted["job_id"], artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert sorted(os.listdir(out)) == [sb.BATCH_RECEIPT_FILENAME]


def test_finished_blocking_sharded_run_is_unchanged(tmp_path, monkeypatch):
    """A sharded run that collected every shard still replaces its map with
    the completion record."""
    _fleet(monkeypatch)
    path = _request(tmp_path)
    out = str(tmp_path / "artifacts")

    report = sim.run_sim(path, hosts=2, artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert os.path.isfile(sbc.record_path(out))
    assert not os.path.exists(os.path.join(out, sb.BATCH_SHARDS_FILENAME))


# --- a job id no receipt or map ties to the request (issue #11633) -----------


@pytest.mark.parametrize("same_dir", [False, True], ids=["fresh-dir", "submit-dir"])
@pytest.mark.parametrize(
    ("corners", "count", "first"),
    [
        ({"temperature_c": [2, 3]}, "2 of 2", _UNIT_IDS[2]),
        ({"temperature_c": [3]}, "1 of 1", _UNIT_IDS[3]),
        (
            {"units": [{"temperature_c": 2}, {"temperature_c": 3}]},
            "2 of 2",
            _UNIT_IDS[2],
        ),
        ({"units": [{"temperature_c": 3}]}, "1 of 1", _UNIT_IDS[3]),
    ],
    ids=["axis-2", "axis-1", "units-2", "units-1"],
)
def test_an_attached_job_id_is_refused_a_report_for_other_corners(
    tmp_path, monkeypatch, same_dir, corners, count, first
):
    """Nothing ties the job to these units: a fresh directory has no receipt
    or map, and the submit directory's map lists other units for the job. A
    report naming none of them is refused by name, whatever its row count,
    instead of passing as the request's own."""
    runner, _, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    launches = len(runner.argvs_matching("launch"))
    reduced = _request(tmp_path, corners=corners)

    with pytest.raises(sim.SimError) as error:
        sim.run_sim(
            reduced,
            attach_job_id=job,
            artifacts_dir=out if same_dir else str(tmp_path / "fresh"),
        )

    assert error.value.code == "batch_report_invalid"
    assert f"no result for {count} requested corner(s), first {first!r}" in str(
        error.value
    )
    assert len(runner.argvs_matching("launch")) == launches


@pytest.mark.parametrize(
    ("same_dir", "corners", "count", "first"),
    [
        (False, {"temperature_c": [1, 2]}, "1 of 2", _UNIT_IDS[2]),
        (True, {"temperature_c": [1, 2]}, "1 of 2", _UNIT_IDS[2]),
        (False, {"temperature_c": [0, 1, 2, 3]}, "2 of 4", _UNIT_IDS[2]),
    ],
    ids=["fresh-dir", "submit-dir", "whole-request-fresh-dir"],
)
def test_a_report_overlapping_the_request_in_part_is_refused(
    tmp_path, monkeypatch, same_dir, corners, count, first
):
    """Some requested units are in the report and some are not: with no map
    narrowing the request to this job, that is no verified change of scope."""
    runner, _, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    launches = len(runner.argvs_matching("launch"))
    reduced = _request(tmp_path, corners=corners)

    with pytest.raises(sim.SimError) as error:
        sim.run_sim(
            reduced,
            attach_job_id=job,
            artifacts_dir=out if same_dir else str(tmp_path / "fresh"),
        )

    assert error.value.code == "batch_report_invalid"
    assert f"no result for {count} requested corner(s), first {first!r}" in str(
        error.value
    )
    assert len(runner.argvs_matching("launch")) == launches


def test_the_exact_reduced_request_collects_without_a_receipt(tmp_path, monkeypatch):
    runner, _, payload, _ = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    launches = len(runner.argvs_matching("launch"))
    reduced = _request(tmp_path, corners={"temperature_c": [0, 1]})
    fresh = str(tmp_path / "fresh")

    report = sim.run_sim(reduced, attach_job_id=job, artifacts_dir=fresh)

    assert [c["corner_id"] for c in report["corners"]] == _UNIT_IDS[:2]
    assert [c["status"] for c in report["corners"]] == ["pass", "pass"]
    assert "shard" not in report["environment"]["remote"]
    assert not os.path.exists(os.path.join(fresh, sb.BATCH_RECEIPT_FILENAME))
    assert len(runner.argvs_matching("launch")) == launches


def test_the_maps_units_collect_and_the_report_says_so(tmp_path, monkeypatch, capsys):
    """The submit directory's map narrows the whole request to the job's own
    two units: they collect, and the report names them and the change of
    scope rather than passing two rows off as a four-unit request."""
    runner, path, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    jobs = _jobs(payload["manifest_path"])
    launches = len(runner.argvs_matching("launch"))

    report = sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _UNIT_IDS[:2]
    remote = report["environment"]["remote"]
    assert remote["corner_ids"] == _UNIT_IDS[:2]
    assert remote["shard"] == {
        "unit_start": 0,
        "unit_count": 2,
        "request_unit_count": 4,
    }
    assert (
        f"--attach {jobs[0]}: the shard map in {out} narrows this request's 4 "
        "units to the 2 that job was sent (units 0-1 of the request)"
        in capsys.readouterr().err
    )
    assert _jobs(payload["manifest_path"]) == jobs
    assert not os.path.exists(sbc.record_path(out))
    assert len(runner.argvs_matching("launch")) == launches


def _spell_units(runner, job, labels):
    """Give the job's report ``labels`` for its rows, keeping each row's own
    process, supplies and temperature: a worker's spelling of its units."""
    report = json.loads(runner.outputs_by_job[job]["report.json"])
    for row, label in zip(report["corners"], labels, strict=True):
        row["corner_id"] = label
    runner.outputs_by_job[job]["report.json"] = json.dumps(report)


def test_a_worker_spelling_of_the_requested_units_collects(tmp_path, monkeypatch):
    """A standalone job may spell a unit's id its own way: rows that name
    the requested units by process, supplies and temperature collect, under
    the worker's labels."""
    runner, _, payload, _ = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    _spell_units(runner, job, ["worker-0", "worker-1"])
    reduced = _request(tmp_path, corners={"temperature_c": [0, 1]})

    report = sim.run_sim(
        reduced, attach_job_id=job, artifacts_dir=str(tmp_path / "fresh")
    )

    assert [c["corner_id"] for c in report["corners"]] == ["worker-0", "worker-1"]
    assert "shard" not in report["environment"]["remote"]


def test_an_equal_count_of_other_units_is_no_identity(tmp_path, monkeypatch):
    """The same two spelled rows, for a request asking two other units: the
    count matches and the units do not."""
    runner, _, payload, _ = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    _spell_units(runner, job, ["worker-0", "worker-1"])
    reduced = _request(tmp_path, corners={"temperature_c": [2, 3]})

    with pytest.raises(sim.SimError, match=_UNIT_IDS[2]) as error:
        sim.run_sim(reduced, attach_job_id=job, artifacts_dir=str(tmp_path / "fresh"))

    assert error.value.code == "batch_report_invalid"


@pytest.mark.parametrize("labels", [None, ["worker-0", "worker-1"]])
def test_a_tied_job_returning_its_siblings_report_is_refused(
    tmp_path, monkeypatch, labels
):
    """The map says which units the job was sent, not what its report
    measured: rows naming the other shard's temperatures are refused, under
    the requested spelling of those units or a worker's own."""
    runner, path, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    jobs = _jobs(payload["manifest_path"])
    runner.outputs_by_job[jobs[0]] = dict(runner.outputs_by_job[jobs[1]])
    if labels:
        _spell_units(runner, jobs[0], labels)

    with pytest.raises(sim.SimError, match="2 of 2") as error:
        sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)

    assert error.value.code == "batch_report_invalid"
    assert len(runner.argvs_matching("launch")) == 2


@pytest.mark.parametrize(
    "labels",
    [["worker-0", "worker-1"], [_UNIT_IDS[0], "worker-1"]],
    ids=["all-respelled", "mixed"],
)
def test_a_tied_job_collects_its_own_units_under_a_worker_spelling(
    tmp_path, monkeypatch, labels
):
    runner, path, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    _spell_units(runner, job, labels)

    report = sim.run_sim(path, attach_job_id=job, artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == labels
    assert [c["temperature_c"] for c in report["corners"]] == [0, 1]
    assert report["environment"]["remote"]["shard"]["unit_start"] == 0


# --- the identity rule and the recorded scope, directly ----------------------


@pytest.mark.parametrize("hosts", ["many", None], ids=["unreadable", "absent"])
def test_a_recorded_shard_narrows_without_a_readable_host_count(
    tmp_path, monkeypatch, hosts
):
    """The map records the job's units, so its host count is only needed to
    recover a legacy row (issue #11576)."""
    runner, path, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    document = json.loads(open(payload["manifest_path"]).read())
    document["hosts"] = hosts
    if hosts is None:
        del document["hosts"]
    open(payload["manifest_path"], "w").write(json.dumps(document))

    report = sim.run_sim(path, attach_job_id=job, artifacts_dir=out)

    units = document["shards"][0]["units"]
    assert [c["corner_id"] for c in report["corners"]] == units
    assert report["environment"]["remote"]["shard"] == {
        "unit_start": 0,
        "unit_count": 2,
        "request_unit_count": 4,
    }
    assert len(runner.argvs_matching("launch")) == 2
