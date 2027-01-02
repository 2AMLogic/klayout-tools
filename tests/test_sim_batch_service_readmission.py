"""Replaying a request may reserve budget again. The current limits apply."""

from __future__ import annotations

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import open_ids, readied, refused, write_request
from helpers.spot_launch_fake import fixture
from klayout_tools import sim
from test_sim_batch_service_replay import INTERNAL, change_the_netlist, left_open, split

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


def _unstarted(worker, path, outdir):
    original = worker.read
    worker.read = lambda job_id: INTERNAL
    sim.run_sim(str(path), artifacts_dir=str(outdir))
    worker.read = original
    assert not readied(worker)
    assert len(open_ids(outdir)) == 2
    for stored in worker.requests.values():
        stored.document.update(state="expired", end_reason="expired")


@pytest.mark.parametrize("other", ["expired", "missing", "live"])
@pytest.mark.parametrize("changed", [True, False])
def test_a_replay_that_can_reserve_budget_waits_for_its_slot(
    worker, tmp_path, other, changed
):
    path, outdir = split(worker, tmp_path), tmp_path / "out"
    _unstarted(worker, path, outdir)
    first, second = worker.creates
    if other == "missing":
        worker.requests.clear()
    if other == "live":
        # The later job already has a hold. The first replay must wait for it.
        worker.create(second)
    if changed:
        change_the_netlist(tmp_path)

    def held():
        return {
            key
            for key, row in worker.requests.items()
            if row.document["state"] in ("staging", "queued", "active")
        }

    original = worker.create

    def one_at_a_time(body):
        if held() - {body["job_id"]}:
            return 402, fixture("error-budget-exceeded")
        return original(body)

    worker.create = one_at_a_time

    report = sim.run_sim(str(path), artifacts_dir=str(outdir), max_concurrent_jobs=1)

    assert report["passed"] == 2 and not open_ids(outdir)
    if changed:
        assert not set(readied(worker)).intersection(
            [first["job_id"], second["job_id"]]
        )
        assert first in worker.creates[2:]
    else:
        order = [second, first] if other == "live" else [first, second]
        assert readied(worker) == [body["job_id"] for body in order]
        assert not worker.called("DELETE")
        assert all(body in (first, second) for body in worker.creates)


@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize("mode", ["lower", "enforce", "warn"])
def test_replay_cannot_buy_a_job_above_todays_ceiling(
    worker, tmp_path, monkeypatch, missing, mode
):
    batch = {"poll_interval_s": 0.0}
    if mode == "enforce":
        batch["job_timeout_s"] = 4000
    elif mode == "lower":
        batch["job_ceiling_check"] = "enforce"
    path, outdir = write_request(tmp_path, batch=batch), tmp_path / "out"
    stored = left_open(worker, path, outdir, state="expired", end_reason="expired")
    if missing:
        worker.requests.clear()
    if mode == "enforce":
        path = write_request(tmp_path, batch={**batch, "job_ceiling_check": "enforce"})
    else:
        monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "150")

    assert refused(path, outdir).code == "batch_job_ceiling_exceeded"
    assert worker.creates == [stored.body] and not readied(worker)
    assert open_ids(outdir) == [stored.body["job_id"]]


def test_a_lower_ceiling_does_not_hide_or_reprice_a_finished_job(
    worker, tmp_path, monkeypatch, capsys
):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    worker.script("outputs", *INTERNAL)
    refused(path, outdir)
    capsys.readouterr()
    monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "150")

    report = sim.run_sim(str(path), artifacts_dir=str(outdir))

    assert report["passed"] == 1 and len(readied(worker)) == 1
    assert report["environment"]["remote"]["service"]["max_seconds"] == 240
    notice = capsys.readouterr().err
    assert "killed at 150s" not in notice
    assert "240s" in notice


def test_an_unstaged_job_above_the_new_bound_is_not_marked_ready(
    worker, tmp_path, monkeypatch
):
    path, outdir = write_request(tmp_path), tmp_path / "out"
    stored = left_open(worker, path, outdir)
    monkeypatch.setenv("KLT_BATCH_MAX_JOB_SECONDS", "150")
    assert refused(path, outdir).code == "batch_job_ceiling_exceeded"
    assert worker.creates == [stored.body] and not readied(worker)
    assert open_ids(outdir) == [stored.body["job_id"]]
