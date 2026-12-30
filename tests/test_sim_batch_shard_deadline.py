"""The paid dispatch cutoff across uploads, admissions and retry passes (#12243)."""

import json

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.sim_errors import SimError
from test_sim_batch import _FakeClock
from test_sim_batch_capacity_budget import _shard_map
from test_sim_batch_capacity_retry import _fleet as corner_fleet
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_capacity import _fleet as deck_fleet


def test_uncapped_corner_upload_cannot_restart_the_launch_budget(tmp_path, monkeypatch):
    clock = _FakeClock()
    submit = sb.submit_job

    def slow_upload(*args, **kwargs):
        submit(*args, **kwargs)
        clock.now = 61.0

    monkeypatch.setattr(sb, "submit_job", slow_upload)
    runner, _, (corners, _, _) = corner_fleet(
        tmp_path, monkeypatch, hosts=2, max_concurrent=None, wait_s=60, clock=clock
    )

    assert not runner.argvs_matching("launch", "--apply")
    assert all(
        c["diagnostics"][0]["cause_code"] == "batch_launch_budget_expired"
        for c in corners
    )
    assert all(row["state"] == "submitted" for row in _shard_map(tmp_path).values())


@pytest.mark.parametrize(
    ("submit_only", "cap", "retries", "launch_at"),
    [
        (True, None, 0, None),
        (False, None, 0, None),
        (False, 1, 0, 61),
        (False, None, 1, 66),
    ],
    ids=["submit-only", "blocking", "capped", "retry-pass"],
)
def test_deadline_at_dispatch_after_upload(
    tmp_path, monkeypatch, submit_only, cap, retries, launch_at
):
    fleet, clock = deck_fleet(monkeypatch)
    submit = sb.submit_job
    paid = []

    def slow_upload(*args, **kwargs):
        submit(*args, **kwargs)
        clock.now = max(clock.now, 61.0)

    def record(job, attempt):
        paid.append((job, clock.now))

    monkeypatch.setattr(sb, "submit_job", slow_upload)
    fleet.launcher.refuse = record
    request = _request(tmp_path, count=2, capacity_wait_s=60, capacity_retries=retries)
    if cap is not None:
        request["batch"]["max_concurrent_jobs"] = cap
    if submit_only:
        with pytest.raises(SimError) as err:
            _run(tmp_path, request, max_units_per_job=1, submit_only=True)
        assert err.value.code == "batch_launch_budget_expired"
    else:
        report = _run(tmp_path, request, max_units_per_job=1)
        assert report["status"] == ("error" if launch_at is None else "pass")
    rows = json.loads((tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).read_text())[
        "shards"
    ]
    if launch_at is None:
        assert paid == [] and all(row["state"] == "submitted" for row in rows)
    else:
        assert sorted(paid) == sorted((row["job_id"], launch_at) for row in rows)
