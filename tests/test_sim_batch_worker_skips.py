"""CLI resume with worker-skipped and orphaned shards."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("raised", [False, True], ids=["unchanged", "raised"])
@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
@pytest.mark.parametrize(
    "code,first_skipped,option",
    [
        ("timeout_budget_unreachable", 26, "timeout_s"),
        ("timeout_budget_unreachable", 24, "timeout_s"),
        ("budget_exceeded", 24, "wall_clock_budget_s"),
        ("budget_exceeded", 26, "wall_clock_budget_s"),
    ],
)
def test_resume_wholly_skipped_shards(
    tmp_path, monkeypatch, code, first_skipped, option, raised, legacy
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1  # workers patch the same process
    spec["options"][option] = 60
    request.write_text(json.dumps(spec))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--hosts", "2", "-o", str(local), "--resume"]
    grade = fleet.grade
    attempted = []

    def grade_with_limit(*, point, measurements_spec, netlist_path, **kwargs):
        attempted.append(point.corner_id)
        submitted = json.loads(
            Path(netlist_path).with_name("request.json").read_bytes()
        )
        if submitted["options"][option] == 60 and point.temperature_c >= first_skipped:
            return sim._unrun_corner_report(point, measurements_spec, code), None
        return grade(
            point=point,
            measurements_spec=measurements_spec,
            netlist_path=netlist_path,
            **kwargs,
        )

    monkeypatch.setattr(fleet, "grade", grade_with_limit)
    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first_run:
        if legacy and code == "timeout_budget_unreachable":
            # The old client counted a probe skip as a completed corner and
            # replaced the shard map with a completion record.
            finish = sim.sim_batch_complete.finish

            def complete_despite_skips(*args, **kwargs):
                kwargs["outstanding"] = 0
                return finish(*args, **kwargs)

            first_run.setattr(sim.sim_batch_complete, "finish", complete_despite_skips)
        assert main(argv) == 4
    first = json.loads((local / "report.json").read_bytes())["corners"]
    if legacy and code == "timeout_budget_unreachable":
        (local / "checkpoint.json").unlink(missing_ok=True)
    skipped = [c["corner_id"] for c in first if c["diagnostics"][0]["code"] == code]
    assert skipped == [
        c["corner_id"] for c in first if c["temperature_c"] >= first_skipped
    ]
    assert len(fleet.argvs_matching("launch", "--apply")) == 2
    if legacy and code == "budget_exceeded":
        # Earlier clients included budget skips in the checkpoint.
        shard_map = json.loads((local / "batch-shards.json").read_bytes())
        # The init marker is what makes the loader admit these entries.
        (local / "checkpoint.json").write_text(
            json.dumps(
                {
                    "fingerprint": shard_map["fingerprint"],
                    INIT_KEYED: True,
                    "completed": {c["corner_id"]: c for c in first},
                }
            )
        )

    attempted.clear()
    if raised:
        spec["options"][option] = 999 if option == "timeout_s" else 6000
        request.write_text(json.dumps(spec))
        fleet.default = fake_completed(_status("done"))
    assert main(argv) == (0 if raised else 4)
    resumed = json.loads((local / "report.json").read_bytes())
    assert sorted(attempted) == (sorted(skipped) if raised else [])
    # A retained shard map gives each wholly skipped shard one replacement job.
    # An older completion record has no map, so its units split over both hosts.
    from_record = legacy and code == "timeout_budget_unreachable"
    retries = 2 if from_record else len(skipped) // 2
    launches = 2 + (retries if raised else 0)
    assert len(fleet.argvs_matching("launch", "--apply")) == launches
    assert resumed["passed"] == (4 if raised else 4 - len(skipped))
    assert [c["corner_id"] for c in resumed["corners"]] == [
        c["corner_id"] for c in first
    ]
    for old, new in zip(first, resumed["corners"], strict=True):
        if not raised or old["corner_id"] not in skipped:
            assert old == new

    # The retry supersedes any older record: one more resume pays for nothing.
    attempted.clear()
    assert main(argv) == (0 if raised else 4)
    assert attempted == []
    assert len(fleet.argvs_matching("launch", "--apply")) == launches
    again = json.loads((local / "report.json").read_bytes())["corners"]
    assert again == resumed["corners"]


@pytest.mark.parametrize("also_probe_skipped", [False, True])
def test_wholly_orphaned_shard_can_retry_with_same_request(
    tmp_path, monkeypatch, also_probe_skipped
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1
    request.write_text(json.dumps(spec))
    argv = [
        "sim",
        str(request),
        "--resume",
        "--hosts",
        "2",
        "-o",
        str(tmp_path / "client"),
    ]
    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first:

        def orphan(*, point, measurements_spec, **kwargs):
            corner = sim._unrun_corner_report(point, measurements_spec, "orphaned")
            if also_probe_skipped:
                probe = sim._unrun_corner_report(
                    point, measurements_spec, "timeout_budget_unreachable"
                )
                corner["diagnostics"].extend(probe["diagnostics"])
            return corner, None

        first.setattr(fleet, "grade", orphan)
        assert main(argv) == 4
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert len(fleet.grades) == 4
    assert len(fleet.argvs_matching("launch", "--apply")) == 4


@pytest.mark.parametrize("named", [True, False], ids=["named", "unnamed"])
def test_single_job_retry_rewrites_an_older_record(tmp_path, monkeypatch, named):
    """One corner to retry launches one job and leaves no shard map, so the
    record must be rewritten even when it never named its request."""
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1
    spec["options"]["timeout_s"] = 60
    request.write_text(json.dumps(spec))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--hosts", "2", "-o", str(local), "--resume"]
    grade = fleet.grade

    def grade_with_limit(*, point, measurements_spec, netlist_path, **kwargs):
        submitted = json.loads(
            Path(netlist_path).with_name("request.json").read_bytes()
        )
        if submitted["options"]["timeout_s"] == 60 and point.temperature_c == 27:
            code = "timeout_budget_unreachable"
            return sim._unrun_corner_report(point, measurements_spec, code), None
        return grade(
            point=point,
            measurements_spec=measurements_spec,
            netlist_path=netlist_path,
            **kwargs,
        )

    monkeypatch.setattr(fleet, "grade", grade_with_limit)
    fleet.default = fake_completed(_status("done", exit_code="4"))
    with monkeypatch.context() as first_run:
        finish = sim.sim_batch_complete.finish

        def complete_despite_skips(*args, **kwargs):
            kwargs["outstanding"] = 0
            return finish(*args, **kwargs)

        first_run.setattr(sim.sim_batch_complete, "finish", complete_despite_skips)
        assert main(argv) == 4
    (local / "checkpoint.json").unlink(missing_ok=True)
    record = local / "batch-complete.json"
    old = json.loads(record.read_bytes())
    if not named:
        del old["request_sha256"]
        record.write_text(json.dumps(old))

    spec["options"]["timeout_s"] = 999
    request.write_text(json.dumps(spec))
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert len(fleet.argvs_matching("launch", "--apply")) == 3
    assert not (local / "batch-shards.json").exists()
    new = json.loads(record.read_bytes())
    assert ("request_sha256" in new) is named
    assert [c["status"] for c in new["corners"]] == ["pass"] * 4

    assert main(argv) == 0
    assert len(fleet.argvs_matching("launch", "--apply")) == 3
