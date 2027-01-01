"""Blocking corner resume after a confirmed capacity refusal (#12400)."""

import json

import pytest

from helpers.subprocess_fakes import (
    fake_completed,
    inputs_upload_of,
    job_upload_of,
    uploaded_request_of,
)
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _FakeClock,
    _graded_report_document,
    _launches,
    _sim_report,
)
from test_sim_batch_capacity_provenance import _on_clock
from test_sim_batch_launch_recovery import _corner_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


_REFUSAL = fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)


def _sharded_request(tmp_path, monkeypatch, *, hosts, temperatures):
    path, fleet = _corner_request(tmp_path, monkeypatch)

    def shard_reports(argv, timeout_s):
        if captured := uploaded_request_of(argv):
            document, job = captured
            if points := document.get("_explicit_points"):
                ids = [
                    point.corner_id for point in sim._corner_points_from_wire(points)
                ]
                report = _graded_report_document(json.loads(_sim_report(ids)))
                fleet.outputs_by_job[job] = {"report.json": json.dumps(report)}
        return fleet(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", shard_reports)
    request = json.loads(path.read_text())
    request["corners"]["temperature_c"] = temperatures
    request["remote"] = {"hosts": hosts}
    # Serial dispatch lets each test refuse a specific shard by index.
    request["batch"]["max_concurrent_jobs"] = 1
    path.write_text(json.dumps(request))
    out = tmp_path / "out"
    args = [
        "sim",
        str(path),
        "-o",
        str(out),
        "--format",
        "json",
        "--capacity-retries",
        "0",
    ]
    return args, out / sb.BATCH_SHARDS_FILENAME, fleet


@pytest.mark.parametrize(
    ("hosts", "refused_index"),
    [(2, 1), (1, 0)],
    ids=["completed-sibling-moves-index", "one-outstanding-after-cap-split"],
)
def test_resume_waits_for_capacity_on_the_staged_job(
    tmp_path, monkeypatch, capsys, hosts, refused_index
):
    args, manifest, fleet = _sharded_request(
        tmp_path, monkeypatch, hosts=hosts, temperatures=[27, 125]
    )
    args += ["--max-units-per-job", "1"]
    clock = _FakeClock()
    _on_clock(monkeypatch, clock)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda _: clock.sleep)
    fleet.launch_outcomes = [None, None]
    fleet.launch_outcomes[refused_index] = _REFUSAL
    assert main(args) == 4
    capsys.readouterr()
    rows = json.loads(manifest.read_text())["shards"]
    staged, done = rows[refused_index], rows[1 - refused_index]
    assert (staged["state"], done["state"]) == ("submitted", "collected")
    assert not staged.get("launch_outcome_unknown")
    job = staged["job_id"]
    expected = [(row["units"][0], row["job_id"]) for row in rows]

    resume = [*args, "--resume", "--wait-for-capacity", "60"]
    fleet.calls.clear()
    fleet.launch_outcomes = [_REFUSAL] * 10
    assert main(resume) == 4
    err = capsys.readouterr().err
    assert any(
        job in line and "batch_no_capacity" in line and "60s exhausted" in line
        for line in err.splitlines()
    )
    assert clock.now == pytest.approx(60)
    attempts = [argv[3] for argv in _launches(fleet)]
    assert len(attempts) >= 2 and set(attempts) == {job}
    rows = json.loads(manifest.read_text())["shards"]
    assert [(r["job_id"], r["state"]) for r in rows] == [
        (job, "submitted"),
        (done["job_id"], "collected"),
    ]

    fleet.launch_outcomes = [_REFUSAL]  # capacity returns on the next attempt
    assert main(resume) == 0
    report = json.loads(capsys.readouterr().out)
    assert [argv[3] for argv in _launches(fleet)[len(attempts) :]] == [job, job]
    assert not any(
        inputs_upload_of(argv) or job_upload_of(argv) for argv in fleet.calls
    )
    assert [(c["corner_id"], c["job_id"]) for c in report["corners"]] == expected
    assert [c["status"] for c in report["corners"]] == ["pass", "pass"]


def test_resume_splits_a_staged_group_that_exceeds_the_new_unit_cap(
    tmp_path, monkeypatch, capsys
):
    args, manifest, fleet = _sharded_request(
        tmp_path, monkeypatch, hosts=2, temperatures=[0, 1, 2, 3]
    )
    fleet.launch_outcomes = [None, _REFUSAL]
    assert main(args) == 4
    capsys.readouterr()
    done, staged = json.loads(manifest.read_text())["shards"]
    assert (done["state"], staged["state"]) == ("collected", "submitted")

    fleet.calls.clear()
    assert main([*args, "--resume", "--max-units-per-job", "1"]) == 0
    corners = json.loads(capsys.readouterr().out)["corners"]
    fresh = [argv[3] for argv in _launches(fleet)]
    assert len(set(fresh)) == len(fresh) == 2
    assert {done["job_id"], staged["job_id"]}.isdisjoint(fresh)
    assert [(c["corner_id"], c["job_id"]) for c in corners] == list(
        zip(done["units"] + staged["units"], [done["job_id"]] * 2 + fresh, strict=True)
    )
