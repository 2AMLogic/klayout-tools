"""Sharded ``--submit-only`` / ``--attach`` request-digest and shard-scoping
tests (issue #4878); split from test_sim_batch_async.py to keep it small."""

from __future__ import annotations

import json
import shutil
import types

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_shards as sbs
from test_sim_batch import (
    _batch_request,
    _ceiling_request,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _attach_shards, _submit_shards


def test_attach_shard_map_ignores_submission_only_batch_fields(tmp_path, monkeypatch):
    """Issue #4878: `--wait-for-capacity` / `--max-concurrent-jobs` steer
    submission only and `--attach` cannot repeat them, so they must not break
    the digest."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    submitted_with = {
        **request,
        "batch": {**request["batch"], "capacity_wait_s": 600, "max_concurrent_jobs": 2},
    }
    assert sba.request_sha256(submitted_with) == sba.request_sha256(request)

    corners, _, _ = _attach_shards(tmp_path, submitted_with, payload["manifest_path"])

    assert len(corners) == 10


def test_attach_shard_map_mismatch_names_the_differing_field(tmp_path, monkeypatch):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)

    other = {**request, "batch": {**request["batch"], "poll_timeout_s": 12345}}
    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, other, payload["manifest_path"])

    assert "differing request field(s): batch.poll_timeout_s" in str(err.value)


@pytest.mark.parametrize(
    ("submitted", "current", "fields"),
    [
        (
            {"options": {"timeout_s": 5}},
            {"options": {"timeout_s": 6}},
            ["options.timeout_s"],
        ),
        ({"options": {"max_workers": 3}}, {"options": {}}, ["options.max_workers"]),
        ({"options": {}}, {}, ["options"]),
        ({}, {"options": {}}, ["options"]),
        ({"options": None}, {"options": {}}, ["options"]),
    ],
)
def test_differing_option_fields(submitted, current, fields):
    sections = sbs.request_section_digests(submitted)
    assert sbs.differing_request_fields(sections, current) == fields


def test_legacy_options_digest_only_reports_changed_sections():
    options = {"timeout_s": 5}
    sections = {"options": sbs.legacy_request_sha256(options)[:12]}
    assert sbs.differing_request_fields(
        sections, {"options": options, "remote": {}}
    ) == ["remote"]


def test_shard_map_without_section_digests_names_worker_override():
    document = {"request_sha256": sbs.request_sha256({"options": {"max_workers": 3}})}
    mismatch = sbs.shard_map_mismatch(document, {})
    assert mismatch is not None and "--max-workers" in mismatch


def test_attach_shard_map_accepts_a_legacy_full_request_digest(tmp_path, monkeypatch):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    path = payload["manifest_path"]
    document = json.loads(open(path).read())
    document["request_sha256"] = sbs.legacy_request_sha256(request)
    open(path, "w").write(json.dumps(document))

    corners, _, _ = _attach_shards(tmp_path, request, path)

    assert len(corners) == 10


def test_shard_points_for_job_scopes_to_that_shards_points(tmp_path, monkeypatch):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _, payload = _submit_shards(tmp_path)
    points = _corner_points(10)
    artifacts = str(tmp_path / "artifacts")

    second = payload["shards"][1]
    scoped = sbs.shard_points_for_job(artifacts, second["job_id"], points)

    expected = points[
        second["unit_start"] : second["unit_start"] + second["unit_count"]
    ]
    assert [p.corner_id for p in scoped] == [p.corner_id for p in expected]
    assert sbs.shard_points_for_job(artifacts, "klt-sim-unknown", points) is None


def test_submit_only_into_a_dir_holding_another_requests_map_is_refused(
    tmp_path, monkeypatch
):
    """Issue #4979: a sibling sharded --submit-only into an occupied dir is
    refused with submit-only wording; the first map and the fleet are left
    untouched."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    manifest_path = payload["manifest_path"]
    before = open(manifest_path, "rb").read()
    calls = len(runner.calls)

    with pytest.raises(sim.SimError) as err:
        sba.submit_only(
            request=request,
            corner_points=_corner_points(10),
            netlist_path=str(_write_body(tmp_path)),
            timeout_s=120.0,
            keep_artifacts=False,
            want_waveforms=False,
            artifacts_dir=str(tmp_path / "artifacts"),
            shard_fingerprint="fp-OTHER",
        )

    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert message.startswith("--submit-only:")
    assert "distinct -o directory" in message
    assert "--resume" not in message
    assert open(manifest_path, "rb").read() == before
    assert len(runner.calls) == calls  # no S3 write, no launch


# --- `--collect-partial` (issue #5000) ---------------------------------------


def _states(monkeypatch, states):
    """Answer `status.json` reads per job id (``{job_id: state}``); every
    other call goes to the fake fleet."""
    inner = sb._run_subprocess

    def _wrapped(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -"):
            for job_id, state in states.items():
                if job_id in joined:
                    return fake_completed(_status(state))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _wrapped)
    return states


def _lost(corners):
    return [
        c
        for c in corners
        if any(d.get("code") == "lost_shard" for d in c.get("diagnostics") or [])
    ]


def test_collect_partial_merges_done_shards_and_lists_the_rest(tmp_path, monkeypatch):
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    jobs = [s["job_id"] for s in payload["shards"]]
    states = _states(monkeypatch, {jobs[1]: "running", jobs[2]: "interrupted"})
    manifest_before = open(payload["manifest_path"]).read()
    launches = len(runner.argvs_matching("launch"))

    corners, _, environment = _attach_shards(
        tmp_path, request, payload["manifest_path"], collect_partial=True
    )

    assert len(corners) == 10
    assert len(_lost(corners)) == 6
    assert all(c["status"] == "pass" for c in corners[:4])
    unfinished = environment["unfinished_shards"]
    assert [(u["index"], u["job_id"], u["state"]) for u in unfinished] == [
        (1, jobs[1], "running"),
        (2, jobs[2], "interrupted"),
    ]
    assert environment["resumable"] is True
    assert environment["shard_map"] == payload["manifest_path"]
    assert len(runner.argvs_matching("launch")) == launches
    # Collected state only: the two unfinished entries are untouched.
    after = json.loads(open(payload["manifest_path"]).read())
    before = json.loads(manifest_before)
    assert after["shards"][1] == before["shards"][1]
    assert after["shards"][2] == before["shards"][2]

    # A later plain attach finishes the remaining shards.
    states.clear()
    corners, _, environment = _attach_shards(
        tmp_path, request, payload["manifest_path"]
    )
    assert _lost(corners) == []
    assert "unfinished_shards" not in environment


def test_with_unfinished_shard_map_is_repo_relative_inside_a_repo(tmp_path):
    """Issue #5542: the `unfinished_shards` emission normalizes the map path
    the same way as the unlaunched and unrun signals."""
    (tmp_path / ".git").mkdir()
    manifest = types.SimpleNamespace(path=str(tmp_path / "out" / "batch-shards.json"))
    environment = sbs.with_unfinished(
        None, {1: {"index": 1, "job_id": "j", "state": "running"}}, manifest
    )
    assert environment["shard_map"] == "out/batch-shards.json"
    assert environment["resumable"] is True
    assert environment["unfinished_shards"] == [
        {"index": 1, "job_id": "j", "state": "running"}
    ]


def test_collect_partial_with_all_shards_done_equals_plain_attach(
    tmp_path, monkeypatch
):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)

    partial, _, partial_env = _attach_shards(
        tmp_path, request, payload["manifest_path"], collect_partial=True
    )
    plain, _, _ = _attach_shards(tmp_path, request, payload["manifest_path"])

    assert partial == plain
    assert "unfinished_shards" not in partial_env


def test_collect_partial_with_no_shard_done_reports_every_unit_lost(
    tmp_path, monkeypatch
):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    _states(monkeypatch, {s["job_id"]: "running" for s in payload["shards"]})

    corners, _, environment = _attach_shards(
        tmp_path, request, payload["manifest_path"], collect_partial=True
    )

    assert len(_lost(corners)) == 10
    assert len(environment["unfinished_shards"]) == 3


def test_collect_partial_never_launches_an_unlaunched_shard(tmp_path, monkeypatch):
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    document = json.loads(open(payload["manifest_path"]).read())
    document["shards"][0]["state"] = "submitted"
    open(payload["manifest_path"], "w").write(json.dumps(document))
    launches = len(runner.argvs_matching("launch"))

    _, _, environment = _attach_shards(
        tmp_path, request, payload["manifest_path"], collect_partial=True
    )

    assert environment["unfinished_shards"][0]["state"] == "unlaunched"
    assert len(runner.argvs_matching("launch")) == launches


def test_collect_partial_attaches_from_a_copied_map_in_an_empty_dir(
    tmp_path, monkeypatch
):
    """Cross-host attach: only the copied `batch-shards.json` is present."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    fresh = tmp_path / "other-host"
    fresh.mkdir()
    copied = fresh / sb.BATCH_SHARDS_FILENAME
    shutil.copy(payload["manifest_path"], copied)

    corners, _, environment = _attach_shards(
        tmp_path, request, str(copied), artifacts_dir=str(fresh)
    )

    assert len(corners) == 10
    assert _lost(corners) == []
    assert len(environment["fleet"]) == 3


def test_collect_partial_is_refused_without_a_shard_map():
    with pytest.raises(sim.SimError) as err:
        sim._apply_attach({}, None, "batch", 1, collect_partial=True)
    assert err.value.code == "collect_partial_requires_attach"
    with pytest.raises(sim.SimError):
        sim._apply_attach({}, "klt-sim-job", "batch", 1, collect_partial=True)


# --- `--attach <shard map>` basename refusal (issue #8503) -------------------

_OTHER_BASENAMES = ["member.batch-shards.json", "Batch-Shards.json", "shards.json"]


@pytest.mark.parametrize("basename", _OTHER_BASENAMES)
def test_attach_refuses_a_shard_map_under_another_basename(
    tmp_path, monkeypatch, basename
):
    """Issue #8503: a shard map whose basename is not exactly
    `batch-shards.json` is refused with a code of its own (it used to be
    reported as a fingerprint mismatch) and a message naming the required
    basename, the offending one and the fix."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _ceiling_request(tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir()
    wrong = archive / basename
    wrong.write_text(json.dumps({"hosts": 3, "fingerprint": "fp-async"}))

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, str(wrong))

    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_FILENAME_CODE
    assert message.startswith(f"--attach {wrong}: ")
    assert sb.BATCH_SHARDS_FILENAME in message
    assert f"(got {basename!r})" in message
    assert f"copy or rename it to {archive / sb.BATCH_SHARDS_FILENAME}" in message
    assert "job id" in message


def test_attach_basename_refusal_precedes_reading_the_map(tmp_path, monkeypatch):
    """A parent directory that does not exist gets the same filename refusal,
    not the "unreadable" one: the file is never opened."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _ceiling_request(tmp_path)
    missing = tmp_path / "does-not-exist" / "member.batch-shards.json"

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, str(missing))

    assert err.value.code == sb.BATCH_SHARD_FILENAME_CODE
    assert str(missing) in str(err.value)


def test_attach_keeps_the_unreadable_refusal_for_a_correctly_named_map(
    tmp_path, monkeypatch
):
    """The control: the same bytes under the fixed name get past the basename
    check and fail on content with the code they always had."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request = _ceiling_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    named = artifacts / sb.BATCH_SHARDS_FILENAME
    named.write_text("{}", encoding="utf-8")

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, request, str(named))

    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert f"shard map {named} is unreadable" in str(err.value)


# --- `--attach <shard map>` of a `hosts > 1` run (issue #5777) ---------------


def _submit_hosts2(tmp_path, units=4):
    """A `--submit-only --hosts 2` run: the map records `hosts: 2`."""
    request = _ceiling_request(tmp_path)
    payload = sba.submit_only(
        request=request,
        corner_points=_corner_points(units),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-async",
        hosts=2,
    )
    return request, payload


def test_attach_shard_map_of_a_hosts_2_run_merges_every_shard(tmp_path, monkeypatch):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_hosts2(tmp_path)
    assert json.loads(open(payload["manifest_path"]).read())["hosts"] == 2

    corners, _, environment = _attach_shards(
        tmp_path, request, payload["manifest_path"], units=4
    )

    assert len(corners) == 4
    assert _lost(corners) == []
    assert len(environment["fleet"]) == 2


def test_collect_partial_works_on_a_hosts_2_shard_map(tmp_path, monkeypatch):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_hosts2(tmp_path)
    jobs = [s["job_id"] for s in payload["shards"]]
    _states(monkeypatch, {jobs[1]: "running"})

    corners, _, environment = _attach_shards(
        tmp_path, request, payload["manifest_path"], units=4, collect_partial=True
    )

    assert len(corners) == 4
    assert len(_lost(corners)) == 2
    assert [u["job_id"] for u in environment["unfinished_shards"]] == [jobs[1]]


def test_attach_hosts_2_shard_map_refused_for_a_different_request(
    tmp_path, monkeypatch
):
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_hosts2(tmp_path)
    other = {**request, "remote": {"hosts": 3}}

    with pytest.raises(sim.SimError) as err:
        _attach_shards(tmp_path, other, payload["manifest_path"], units=4)

    assert "differing request field(s): remote" in str(err.value)


def test_apply_attach_gates_hosts_only_for_a_bare_job_id():
    kwargs: dict = {}
    sim._apply_attach(kwargs, "out/batch-shards.json", "batch", 2, collect_partial=True)
    assert kwargs == {
        "attach_job_id": "out/batch-shards.json",
        "collect_partial": True,
    }
    with pytest.raises(sim.SimError, match="single job .*hosts = 1.*shard map"):
        sim._apply_attach({}, "klt-sim-job", "batch", 2)
    with pytest.raises(sim.SimError, match="backend 'local'.*--backend batch"):
        sim._apply_attach({}, "out/batch-shards.json", "local", 2)


def test_single_unit_attach_with_host_batch_default_names_effective_backend(
    tmp_path, monkeypatch
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    del request["backend"]
    path = _write_request(tmp_path, request)
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")

    with pytest.raises(sim.SimError, match="backend 'local'.*--backend batch") as error:
        sim.run_sim(str(path), attach_job_id="klt-sim-old")
    assert "shard" not in str(error.value)
    assert not runner.calls

    report = sim.run_sim(str(path), backend="batch", attach_job_id="klt-sim-old")
    assert report["environment"]["remote"]["job_id"] == "klt-sim-old"
    assert runner.argvs_matching("launch") == []


def test_run_sim_hosts_2_attach_goes_to_the_map_not_a_fresh_fleet(
    tmp_path, monkeypatch
):
    """The attach must reach the backend (which reads the map), never
    `_run_batch_fleet`, which would submit every shard afresh."""
    seen: dict = {}

    def _backend(*, corner_points, **kwargs):
        seen["attach_job_id"] = kwargs.get("attach_job_id")
        seen["collect_partial"] = kwargs.get("collect_partial")
        corners = [
            {
                "corner_id": p.corner_id,
                "status": "pass",
                "measurements": [],
                "diagnostics": [],
            }
            for p in corner_points
        ]
        return corners, "46", {"provider": "aws-batch-fleet"}

    def _no_fleet(**kwargs):
        raise AssertionError("--attach must not submit a fresh fleet")

    monkeypatch.setitem(sim._BACKENDS, "batch", _backend)
    monkeypatch.setattr(sim, "_run_batch_fleet", _no_fleet)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.6, 1.8, 2.0]}, "temperature_c": [27]},
    )
    path = _write_request(tmp_path, request)
    shard_map = str(tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME)

    report = sim.run_sim(
        str(path),
        artifacts_dir=str(tmp_path / "artifacts"),
        hosts=2,
        attach_job_id=shard_map,
        collect_partial=True,
    )

    assert seen == {"attach_job_id": shard_map, "collect_partial": True}
    assert len(report["corners"]) == 3
