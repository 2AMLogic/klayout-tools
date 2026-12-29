"""A resumable shard map says whether its submitter is still alive (issue
#12049): ``--resume``, ``--submit-only`` and ``--attach`` on corner maps and
split-deck maps, end to end through ``run_sim`` against a fake bucket."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest

from helpers.batch_owner_fakes import FakeRecords, Gate, held_run, wait_for
from helpers.subprocess_fakes import fake_completed
from klayout_tools import output_lock, output_lock_identity, sim, sim_batch_owner
from klayout_tools import sim_batch as sb
from test_sim_batch import _launches
from test_sim_batch_resume_harvest_run import _harvest_run_fixture
from test_sim_decks import write_request
from test_sim_decks_batch_split import _MultiFleet, _request
from test_sim_decks_split_submit import (
    _install,
    _no_host_fleet_config,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures(
    "bare_name_ngspice_resolution", "_no_host_fleet_config"
)

_MAP = sb.BATCH_SHARDS_FILENAME
_HAS_BOOT_ID = os.path.exists(output_lock_identity.BOOT_ID_PATH)


@pytest.fixture(autouse=True)
def _quick_heartbeat(monkeypatch):
    monkeypatch.setattr(sim_batch_owner, "HEARTBEAT_INTERVAL_S", 0.02)
    monkeypatch.delenv(sim_batch_owner.TAKE_OVER_ENV, raising=False)


def _records_bucket(monkeypatch) -> FakeRecords:
    bucket = FakeRecords(sb._run_subprocess)
    monkeypatch.setattr(sb, "_run_subprocess", bucket)
    return bucket


def _copy_map(source, directory):
    """Another host's ``-o``: an empty directory holding only the map."""
    directory.mkdir(exist_ok=True)
    shutil.copy(source / _MAP, directory / _MAP)
    return directory


def _submitter(report) -> dict:
    return report["environment"]["remote"]["submitter"]


def _all_passed(report) -> bool:
    return all(corner["status"] == "pass" for corner in report["corners"])


def _corner_fleet(tmp_path, monkeypatch, *, fail_second_shard=False):
    runner, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=fail_second_shard
    )
    return runner, run, artifacts, _records_bucket(monkeypatch)


def _hold_launches(monkeypatch) -> Gate:
    """Both shards' launchers wait, as on capacity: no shard changes state."""
    gate = Gate(sb._run_subprocess, lambda argv, _timeout: "--apply" in argv, 2)
    monkeypatch.setattr(sb, "_run_subprocess", gate)
    return gate


def test_live_submitter_refuses_a_resume_from_a_copied_map(tmp_path, monkeypatch):
    runner, run, artifacts, bucket = _corner_fleet(tmp_path, monkeypatch)
    gate = _hold_launches(monkeypatch)

    with held_run(gate, run) as owner:
        copy = _copy_map(artifacts, tmp_path / "copy")
        shard_map = (artifacts / _MAP).read_bytes()
        (first,) = bucket.records()
        assert first["state"] == "running"
        assert json.loads(shard_map)["owner_record"] in next(iter(bucket.objects))
        wait_for(lambda: bucket.records()[0]["last_seen"] > first["last_seen"])
        assert (artifacts / _MAP).read_bytes() == shard_map  # no shard moved
        launched = len(_launches(runner))

        with pytest.raises(sim.SimError) as err:
            run(outdir=copy, resume=True)

        assert err.value.code == "batch_submitter_live"
        message = str(err.value)
        assert first["invocation_id"] in message
        assert first["host"] in message and "last seen" in message
        assert len(_launches(runner)) == launched
        assert len(bucket.records()) == 1  # the refused run wrote no record
        for partial in (True, False):
            other = _copy_map(copy, tmp_path / f"attach-{partial}")
            report = run(
                outdir=other,
                attach_job_id=str(other / _MAP),
                collect_partial=partial,
            )
            assert _all_passed(report)
            found = _submitter(report)
            assert found["liveness"] == "live"
            assert found["invocation_id"] == first["invocation_id"]
            assert found["last_seen"] >= first["last_seen"]
        assert len(_launches(runner)) == launched

    assert _all_passed(owner.result())
    assert [r["state"] for r in bucket.records()] == ["exited"]
    after = run(outdir=copy, resume=True)
    assert _all_passed(after)
    assert _submitter(after)["liveness"] == "exited"


def test_attach_leaves_an_unlaunched_shard_to_a_live_submitter(tmp_path, monkeypatch):
    runner, run, artifacts, bucket = _corner_fleet(tmp_path, monkeypatch)
    gate = _hold_launches(monkeypatch)

    with held_run(gate, run):
        copy = _copy_map(artifacts, tmp_path / "copy")
        document = json.loads((copy / _MAP).read_text())
        document["shards"][1].update(state="submitted", launch_started_at=None)
        document["shards"][1].pop("launch_outcome_unknown", None)
        (copy / _MAP).write_text(json.dumps(document))
        launched = len(_launches(runner))

        report = run(outdir=copy, attach_job_id=str(copy / _MAP))

        assert len(_launches(runner)) == launched
        codes = [[d["code"] for d in c["diagnostics"]] for c in report["corners"]]
        assert ["lost_shard"] in codes and [] in codes
        remote = report["environment"]["remote"]
        assert [s["state"] for s in remote["unfinished_shards"]] == ["unlaunched"]
        assert remote["submitter"]["liveness"] == "live"

    (copy / _MAP).write_text(json.dumps(document))  # once the owner is gone
    after = run(outdir=copy, attach_job_id=str(copy / _MAP))
    assert _all_passed(after)
    assert _submitter(after)["liveness"] == "exited"


@pytest.mark.parametrize(
    ("recovery", "liveness"),
    [
        ("stale", "stale"),
        ("take_over", "live"),
        pytest.param(
            "same_outdir",
            "exited",
            marks=pytest.mark.skipif(not _HAS_BOOT_ID, reason="needs a boot id"),
        ),
    ],
)
def test_a_killed_submitter_does_not_block_recovery(
    tmp_path, monkeypatch, recovery, liveness
):
    _, run, artifacts, bucket = _corner_fleet(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run()
    copy = _copy_map(artifacts, tmp_path / "copy")
    killed = bucket.rewrite(state="running")  # it never released its record
    with pytest.raises(sim.SimError) as err:
        run(outdir=copy, resume=True)
    assert err.value.code == "batch_submitter_live"

    outdir = copy
    if recovery == "stale":
        bucket.rewrite(age_s=sim_batch_owner.STALE_AFTER_S + 1)
    elif recovery == "take_over":
        monkeypatch.setenv("KLT_BATCH_TAKE_OVER", killed["invocation_id"])
    else:
        outdir = artifacts  # the interrupted run's own -o, on its own host
    report = run(outdir=outdir, resume=True)

    assert _all_passed(report)
    found = _submitter(report)
    assert (found["liveness"], found["invocation_id"]) == (
        liveness,
        killed["invocation_id"],
    )


def test_of_two_resumes_starting_together_the_later_look_refuses(tmp_path, monkeypatch):
    runner, run, artifacts, bucket = _corner_fleet(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run()
    copy = _copy_map(artifacts, tmp_path / "copy")
    ((key, body),) = bucket.objects.items()
    rival = {**json.loads(body), "invocation_id": "r" * 32, "locks": []}

    def rival_announces(own_key):
        bucket.after_put = None
        bucket.objects[key.rsplit("/", 1)[0] + "/rival.json"] = json.dumps(
            {**rival, "state": "running", "last_seen": sim_batch_owner._now()}
        )

    bucket.after_put = rival_announces
    launched = len(_launches(runner))

    with pytest.raises(sim.SimError) as err:
        run(outdir=copy, resume=True)

    assert err.value.code == "batch_submitter_live"
    assert "r" * 32 in str(err.value)
    assert len(_launches(runner)) == launched
    others = [r for r in bucket.records() if r["invocation_id"] != "r" * 32]
    assert [r["state"] for r in others] == ["exited", "exited"]


def test_a_map_without_an_owner_resumes_and_attaches_as_before(
    tmp_path, monkeypatch, capsys
):
    _, run, artifacts, bucket = _corner_fleet(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run()
    document = json.loads((artifacts / _MAP).read_text())
    del document["owner_record"]  # as an earlier client wrote it
    (artifacts / _MAP).write_text(json.dumps(document))
    bucket.objects.clear()
    attach = _copy_map(artifacts, tmp_path / "attach")
    capsys.readouterr()

    attached = run(outdir=attach, attach_job_id=str(attach / _MAP))
    assert _submitter(attached)["liveness"] == "unknown"
    assert bucket.objects == {}  # an attach writes no record and adds no token
    assert not (attach / _MAP).exists() or "owner_record" not in json.loads(
        (attach / _MAP).read_text()
    )
    resumed = run(resume=True)

    assert _all_passed(resumed)
    assert _submitter(resumed)["liveness"] == "unknown"
    assert "cannot tell whether the submitter" not in capsys.readouterr().err


@pytest.mark.parametrize("operation", ["list", "get"])
def test_an_unreadable_record_is_unknown(tmp_path, monkeypatch, capsys, operation):
    _, run, artifacts, bucket = _corner_fleet(
        tmp_path, monkeypatch, fail_second_shard=True
    )
    run()
    copy = _copy_map(artifacts, tmp_path / "copy")
    bucket.rewrite(state="running")
    bucket.failing = {operation}
    capsys.readouterr()

    report = run(outdir=copy, resume=True)

    assert _all_passed(report)
    assert _submitter(report)["liveness"] == "unknown"
    assert "cannot tell whether the submitter" in capsys.readouterr().err


def test_an_unwritable_record_does_not_fail_the_run(tmp_path, monkeypatch, capsys):
    _, run, _, bucket = _corner_fleet(tmp_path, monkeypatch)
    bucket.failing = {"put"}

    report = run()

    assert _all_passed(report)
    assert "submitter" not in report["environment"]["remote"]  # a fresh run
    assert capsys.readouterr().err.count("could not write the submitter") == 1


# --------------------------------------------------------------------------- #
# split deck lists
# --------------------------------------------------------------------------- #


def _deck_run(tmp_path, request, outdir, **kwargs):
    path = write_request(tmp_path, request)
    return sim.run_sim(str(path), backend="batch", artifacts_dir=str(outdir), **kwargs)


def _held_deck_owner(tmp_path, monkeypatch, **owner_kwargs):
    """A split deck run held at its three launches, and a runner for others."""
    fleet, calls = _install(monkeypatch)
    assert isinstance(fleet, _MultiFleet)
    bucket = _records_bucket(monkeypatch)
    gate = Gate(sb.launch_job, lambda *_: True, 3)
    monkeypatch.setattr(sb, "launch_job", gate)
    request = _request(tmp_path)

    def split(outdir, **kwargs):
        return _deck_run(tmp_path, request, outdir, max_units_per_job=2, **kwargs)

    owner = held_run(gate, lambda: split(tmp_path / "out", **owner_kwargs))
    return owner, split, bucket, calls


@pytest.mark.parametrize(
    ("owner_kwargs", "again"),
    [({}, {"resume": True}), ({"submit_only": True}, {"submit_only": True})],
    ids=["resume", "submit_only"],
)
def test_split_deck_map_refuses_a_launcher_beside_a_live_owner(
    tmp_path, monkeypatch, owner_kwargs, again
):
    held, split, bucket, calls = _held_deck_owner(tmp_path, monkeypatch, **owner_kwargs)

    with held:
        (first,) = bucket.records()
        wait_for(lambda: bucket.records()[0]["last_seen"] > first["last_seen"])
        copy = _copy_map(tmp_path / "out", tmp_path / "copy")
        calls.clear()

        with pytest.raises(sim.SimError) as err:
            split(copy, **again)

        assert err.value.code == "batch_submitter_live"
        assert first["invocation_id"] in str(err.value)
        assert "last seen" in str(err.value)
        assert not {"submit", "launch"} & set(calls)

    assert [r["state"] for r in bucket.records()] == ["exited"]


@pytest.mark.parametrize("partial", [True, False], ids=["partial", "blocking"])
def test_split_deck_attach_reports_a_live_owner(tmp_path, monkeypatch, partial):
    held, split, bucket, _ = _held_deck_owner(tmp_path, monkeypatch)

    with held as owner:
        (first,) = bucket.records()
        copy = _copy_map(tmp_path / "out", tmp_path / "copy")

        report = split(copy, attach_job_id=str(copy / _MAP), collect_partial=partial)

        found = _submitter(report)
        assert found["liveness"] == "live"
        assert found["invocation_id"] == first["invocation_id"]
        assert len(bucket.records()) == 1  # an attach writes no record

    assert owner.result()["status"] == "pass"


def test_split_deck_submit_releases_its_record_and_can_be_retried(
    tmp_path, monkeypatch
):
    _install(monkeypatch)
    bucket = _records_bucket(monkeypatch)
    request = _request(tmp_path)
    out = tmp_path / "out"

    def submit():
        return _deck_run(tmp_path, request, out, max_units_per_job=2, submit_only=True)

    submit()
    assert [r["state"] for r in bucket.records()] == ["exited"]
    document = json.loads((out / _MAP).read_text())
    assert document["owner_record"] in next(iter(bucket.objects))

    submit()

    assert [r["state"] for r in bucket.records()] == ["exited", "exited"]
    assert (
        json.loads((out / _MAP).read_text())["owner_record"]
        == (document["owner_record"])
    )


def test_a_heartbeat_write_does_not_queue_for_a_spawn_slot(monkeypatch):
    """Every slot held, as by a run's own launches: the write still goes out,
    every other command waits its turn."""
    slot = threading.BoundedSemaphore(1)
    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", slot)
    spawned: list[list[str]] = []
    monkeypatch.setattr(sb.launch_process, "run", lambda argv, *_: spawned.append(argv))
    write = ["aws", "s3api", "put-object", "--key", "jobs/_owners/t/i.json"]
    other = ["aws", "s3api", "put-object", "--key", "jobs/j/request.json"]

    with slot:
        sb._run_subprocess(write, 1.0)
        waiting = threading.Thread(target=sb._run_subprocess, args=(other, 1.0))
        waiting.start()
        waiting.join(0.05)
        assert spawned == [write]
    waiting.join(5)

    assert spawned == [write, other]


def test_a_live_submit_only_refuses_a_retry_from_a_copied_map(tmp_path, monkeypatch):
    """The corner form of ``--submit-only``, whose map is opened by the plan."""
    runner, run, artifacts, bucket = _corner_fleet(tmp_path, monkeypatch)
    gate = Gate(sb._run_subprocess, lambda argv, _timeout: "--apply" in argv, 1)
    monkeypatch.setattr(sb, "_run_subprocess", gate)

    with held_run(gate, lambda: run(submit_only=True)) as owner:
        copy = _copy_map(artifacts, tmp_path / "copy")
        with pytest.raises(sim.SimError) as err:
            run(outdir=copy, submit_only=True)
        assert err.value.code == "batch_submitter_live"
        (record,) = bucket.records()
        assert record["operation"] == "run"

    assert owner.result()["sharded"] is True
    assert [r["state"] for r in bucket.records()] == ["exited"]
    launched = len(_launches(runner))
    run(outdir=copy, submit_only=True)
    assert len(bucket.records()) == 2
    assert len(_launches(runner)) == launched


def test_lock_identities_are_withheld_where_they_prove_nothing(tmp_path, monkeypatch):
    """Inherited ownership, a lock file that cannot be read, or no boot id: a
    held lock must not read as proof that an earlier run has ended."""
    held = output_lock_identity.held_lock_identities
    with output_lock.hold_output_dir(tmp_path):
        assert len(held()) == int(_HAS_BOOT_ID)
        with monkeypatch.context() as inherited:
            inherited.setenv(output_lock.INHERIT_ENV, str(tmp_path / "parent"))
            assert held() == []
        with monkeypatch.context() as moved:
            moved.setenv(output_lock.LOCK_DIR_ENV, str(tmp_path / "no-registry"))
            assert held() == []
        missing = str(tmp_path / "boot_id")
        monkeypatch.setattr(output_lock_identity, "BOOT_ID_PATH", missing)
        assert held() == []


_TOKEN = "0" * 32
_BUCKET_CONFIG = SimpleNamespace(
    aws_binary="aws", region=None, profile="p", bucket="b", jobs_prefix="jobs"
)


@pytest.mark.parametrize(
    ("replies", "detail"),
    [
        (["{}"], "no submitter record was found"),
        (["not json"], "a submitter record could not be read"),
        (
            ['{"Contents": [{"Key": "k"}]}', "{}"],
            "a submitter record could not be read",
        ),
        ([OSError("no aws")], "a submitter record could not be read"),
        ([subprocess.TimeoutExpired("aws", 1)], "a submitter record could not be read"),
    ],
    ids=["empty", "bad-listing", "bad-record", "no-cli", "timeout"],
)
def test_a_bucket_that_answers_badly_reads_as_unknown(monkeypatch, replies, detail):
    def transport(_argv, _timeout):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return fake_completed(reply)

    monkeypatch.setattr(sb, "_run_subprocess", transport)

    found = sim_batch_owner.observe(_BUCKET_CONFIG, _TOKEN)

    assert (found.liveness, found.detail) == ("unknown", detail)


def test_an_interrupt_while_reading_records_still_stops_the_run(monkeypatch):
    def transport(_argv, _timeout):
        raise sb.BatchClientInterrupted("stop", job_id="", signum=2)

    monkeypatch.setattr(sb, "_run_subprocess", transport)

    with pytest.raises(sb.BatchClientInterrupted):
        sim_batch_owner.observe(_BUCKET_CONFIG, _TOKEN)
