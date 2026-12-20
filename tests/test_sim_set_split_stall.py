"""Split-deck shard dispatch and withdrawal under a batch-set launch budget."""

import json
import threading

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_observer, sim_set, sim_set_runtime
from klayout_tools.cli import main
from test_sim_decks import write_request, write_stub_engine
from test_sim_decks_batch_split import _install, _MultiFleet, _request
from test_sim_set_stall_retry import BUDGET_S, _fast_scan, _shards


@pytest.mark.parametrize(
    "refusal, fail_second_cancel",
    [("batch_no_capacity", False), ("batch_concurrency_cap", True)],
)
def test_split_capacity_report_withdraws_pending_shards_before_admission(
    tmp_path, monkeypatch, refusal, fail_second_cancel
):
    held = _fast_scan(monkeypatch)
    events = []
    refused = []
    cancelled = []
    poll = sb.poll_status

    class Fleet(_MultiFleet):
        def submit(self, config, job_id, spec, **kwargs):
            events.append(("submit", job_id))
            super().submit(config, job_id, spec, **kwargs)

        def launch(self, config, job_id, **kwargs):
            if len(refused) < 2:
                assert held.wait(5)
                refused.append(job_id)
                raise sb.BatchError("fleet at capacity", code=refusal)

    fleet = Fleet()
    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "poll_status", poll)

    def transport(argv, timeout):
        if argv[1] == "cancel":
            job_id = argv[2]
            events.append(("cancel", job_id))
            if fail_second_cancel and cancelled:
                return fake_completed(returncode=1, stderr="withdrawal refused")
            cancelled.append(job_id)
            return fake_completed()
        if argv[-2].endswith("/status.json"):
            job_id = argv[-2].split("/")[-2]
            if job_id in refused:
                events.append(("confirm", job_id))
                return fake_completed('{"state": "pending"}')
            return fake_completed(json.dumps(fleet.status))
        return deck_fleet_read(argv, fleet.specs)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    write_stub_engine(tmp_path)
    split = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    paths = [
        str(write_request(tmp_path, split, "split.json")),
        str(write_request(tmp_path, _request(tmp_path, count=1), "next.json")),
    ]
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
    )
    sleeps = []
    envelope = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        capacity_wait_s=BUDGET_S,
        max_in_flight=1,
        capacity_retries=1,
        sleep=sleeps.append,
    )

    first, second = envelope["requests"]
    assert len(refused) == 2
    assert events[:6] == [
        (op, job) for op in ("submit", "confirm", "cancel") for job in refused
    ]
    if fail_second_cancel:
        assert cancelled == refused[:1] and len(events) == 6
        assert first["job_ids"] == refused[1:] and "capacity_retries" not in first
        assert _shards(first) == {refused[0]: "cancelled", refused[1]: "pending"}
        assert second["error"]["code"] == "not_launched" and not second["job_ids"]
        assert sleeps == []
    else:
        assert cancelled == refused and sleeps == [sim_set.CAPACITY_RETRY_BACKOFF_S]
        assert first["capacity_retries"] == 1 and len(first["job_ids"]) == 2
        assert second["status"] == first["status"] == "pass"
        assert events[6:] == [
            ("submit", job) for job in first["job_ids"] + second["job_ids"]
        ]
        assert all(_shards(first)[job] == "cancelled" for job in refused)


@pytest.mark.parametrize(
    "retries, blocked_at", [(0, "launch"), (1, "launch"), (1, "staged")]
)
def test_queued_split_shard_never_submits_after_set_returns(
    tmp_path, monkeypatch, capsys, retries, blocked_at
):
    release = threading.Event()
    finished = threading.Event()
    uploads = []
    launches = []
    run_one = sim_set._run_one
    notify_staged = sim_batch_observer.notify_staged

    def staged(job_id):
        notify_staged(job_id)
        if blocked_at == "staged":
            assert release.wait(5)

    def member(*args, **kwargs):
        try:
            return run_one(*args, **kwargs)
        finally:
            finished.set()

    def transport(argv, timeout):
        if argv[1] == "launch":
            launches.append(argv[3])
            assert release.wait(5)
            return fake_completed(returncode=75, stderr="capacity refused")
        if "--only-show-errors" in argv:
            if argv[-2].endswith("/job.json"):
                uploads.append(argv[-2].split("/")[-2])
            return fake_completed()
        return deck_fleet_read(argv, {})

    monkeypatch.setattr(sim_batch_observer, "notify_staged", staged)
    monkeypatch.setattr(sim_set, "_run_one", member)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.005)
    monkeypatch.setattr(sim_set_runtime, "STALL_RETRY_GRACE_S", BUDGET_S)
    monkeypatch.setattr(sb, "_run_subprocess", transport)
    write_stub_engine(tmp_path)
    split = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    path = write_request(tmp_path, split)
    out = tmp_path / "out"
    try:
        code = main(
            [
                "sim",
                "--batch-set",
                str(path),
                "-o",
                str(out),
                "--format",
                "json",
                "--wait-for-capacity",
                str(BUDGET_S),
                "--capacity-retries",
                str(retries),
            ]
        )
        (entry,) = json.loads(capsys.readouterr().out)["requests"]
        assert code == 4 and entry["error"]["code"] == "not_launched"
        assert len(entry["job_ids"]) == 1 and "capacity_retries" not in entry
    finally:
        release.set()
        assert finished.wait(5)
    assert uploads == entry["job_ids"]
    assert launches == (uploads if blocked_at == "launch" else [])
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == uploads
