"""CLI resume of older completion records: which job produced each skip (#10610)."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_complete, sim_batch_reuse, sim_batch_shards
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_unsharded_resume import (  # noqa: F401 -- fixtures
    edit_options,
    legacy_unsharded_probe_record,
    partial_unsharded_resume,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_CODE = "timeout_budget_unreachable"


def _setup(tmp_path, monkeypatch):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=range(24, 28), keep=False, backend="local"
    )
    fleet.keep_report = True
    spec = json.loads(request.read_bytes())
    spec["batch"]["max_concurrent_jobs"] = 1  # workers patch the same process
    spec["options"]["timeout_s"] = 60
    request.write_text(json.dumps(spec))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--hosts", "2", "-o", str(local), "--resume"]
    fleet.default = fake_completed(_status("done", exit_code="4"))
    return fleet, request, local, argv


def _skip_at_60s(fleet, monkeypatch, temps, limits=(60,)):
    """Probe-skip ``temps`` in any job whose submitted timeout is in ``limits``."""
    grade = fleet.grade

    def limited(*, point, measurements_spec, netlist_path, **kwargs):
        inputs = Path(netlist_path).with_name("request.json")
        submitted = json.loads(inputs.read_bytes())
        timeout = submitted["options"]["timeout_s"]
        if timeout in limits and point.temperature_c in temps:
            return sim._unrun_corner_report(point, measurements_spec, _CODE), None
        return grade(
            point=point,
            measurements_spec=measurements_spec,
            netlist_path=netlist_path,
            **kwargs,
        )

    monkeypatch.setattr(fleet, "grade", limited)


def _as_old_client(patch):
    patch.setattr(sim, "_split_unrun", lambda corners: (0, []))
    patch.setattr(sim_batch_shards, "stopped_by_limit", lambda corner: False)


def _launches(fleet):
    return len(fleet.argvs_matching("launch", "--apply"))


def _record(local):
    return json.loads((local / sim_batch_complete.COMPLETE_FILENAME).read_bytes())


def test_unattributed_skips_are_reported_before_any_launch(
    tmp_path, monkeypatch, capsys
):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    _skip_at_60s(fleet, monkeypatch, (24, 25))
    with monkeypatch.context() as old:
        _as_old_client(old)
        assert main(argv) == 4
    record = _record(local)
    (local / "checkpoint.json").unlink(missing_ok=True)
    # Neither the fleet block nor a run history names the job that skipped them.
    record["remote"]["fleet"] = record["remote"]["fleet"][1:]
    record["history"] = None
    (local / sim_batch_complete.COMPLETE_FILENAME).write_text(json.dumps(record))
    (local / "batch-run-history.json").unlink(missing_ok=True)

    capsys.readouterr()
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert record["corners"][0]["corner_id"] in err
    assert "batch-complete.json" in err
    assert _launches(fleet) == 2

    # The remedy the error names runs only the skipped units.
    (local / sim_batch_complete.COMPLETE_FILENAME).unlink()
    edit_options(request, timeout_s=999)
    fleet.default = fake_completed(_status("done"))
    fleet.grades.clear()
    assert main(argv) == 0
    assert sorted(fleet.grades) == [c["corner_id"] for c in record["corners"][:2]]


@pytest.mark.parametrize("raised", [False, True], ids=["unchanged", "raised"])
def test_run_history_names_the_job_the_fleet_block_dropped(
    tmp_path, monkeypatch, raised
):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    _skip_at_60s(fleet, monkeypatch, (24, 25))
    with monkeypatch.context() as old:
        _as_old_client(old)
        assert main(argv) == 4
    record = _record(local)
    (local / "checkpoint.json").unlink(missing_ok=True)
    record["remote"]["fleet"] = record["remote"]["fleet"][1:]
    assert len(record["history"]["jobs"]) == 2
    (local / sim_batch_complete.COMPLETE_FILENAME).write_text(json.dumps(record))

    if raised:
        edit_options(request, timeout_s=999)
        fleet.default = fake_completed(_status("done"))
    assert main(argv) == (0 if raised else 4)
    assert _launches(fleet) == (4 if raised else 2)


def test_finished_shard_is_not_read_to_retry_the_other(tmp_path, monkeypatch):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    _skip_at_60s(fleet, monkeypatch, (26, 27))
    with monkeypatch.context() as old:
        _as_old_client(old)
        assert main(argv) == 4
    (local / "checkpoint.json").unlink(missing_ok=True)
    passed = _record(local)["remote"]["fleet"][0]["job_id"]
    (fleet.root / passed / "inputs" / "request.json").unlink()

    edit_options(request, timeout_s=120)
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert _launches(fleet) == 4


def test_recovery_hint_names_the_retained_record(tmp_path, monkeypatch, capsys):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    _skip_at_60s(fleet, monkeypatch, range(24, 28))
    with monkeypatch.context() as old:
        _as_old_client(old)
        assert main(argv) == 4
    (local / "checkpoint.json").unlink(missing_ok=True)

    capsys.readouterr()
    assert main(argv) == 4
    remote = json.loads((local / "report.json").read_bytes())["environment"]["remote"]
    state = Path(remote["shard_map"])
    assert state.name == sim_batch_complete.COMPLETE_FILENAME
    assert (local / state.name).is_file()
    assert sim_batch_complete.COMPLETE_FILENAME in capsys.readouterr().err
    assert _launches(fleet) == 2


def _skip_retry(fleet, request, monkeypatch, local, code):
    """Raise the legacy 120 s limit to 999 s; the replacement is skipped too."""
    edit_options(request, timeout_s=999)

    def skip(*, point, measurements_spec, **kwargs):
        return sim._unrun_corner_report(point, measurements_spec, code), None

    argv = ["sim", str(request), "--resume", "-o", str(local)]
    with monkeypatch.context() as retry:
        retry.setattr(fleet, "grade", skip)
        assert main(argv) == 4
    assert _launches(fleet) == 3
    return argv


@pytest.mark.parametrize(
    "change",
    [{}, {"wall_clock_budget_s": 6000}, {"timeout_s": 900}],
    ids=["unchanged", "budget", "lowered-timeout"],
)
def test_skipped_single_job_retry_holds_its_own_limit(
    legacy_unsharded_probe_record,  # noqa: F811
    monkeypatch,
    change,
):
    fleet, request, local, _ = legacy_unsharded_probe_record
    argv = _skip_retry(fleet, request, monkeypatch, local, _CODE)
    retry_job = list(fleet.contracts)[-1]

    edit_options(request, **change)
    assert main(argv) == 4
    assert _launches(fleet) == 3
    report = json.loads((local / "report.json").read_bytes())
    jobs = [job["job_id"] for job in report["environment"]["remote"]["fleet"]]
    assert jobs[-1] == retry_job

    edit_options(request, timeout_s=2000)
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert _launches(fleet) == 4


def test_orphaned_single_job_retry_is_not_reattached(
    legacy_unsharded_probe_record,  # noqa: F811
    monkeypatch,
):
    fleet, request, local, _ = legacy_unsharded_probe_record
    argv = _skip_retry(fleet, request, monkeypatch, local, "orphaned")

    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert _launches(fleet) == 4


def test_wholly_orphaned_unsharded_job_is_replaced(tmp_path, monkeypatch):
    """No older record involved: the receipt alone must not pin the orphan."""
    fleet, request, local, _ = _setup(tmp_path, monkeypatch)
    argv = ["sim", str(request), "-o", str(local), "--resume"]

    def orphan(*, point, measurements_spec, **kwargs):
        return sim._unrun_corner_report(point, measurements_spec, "orphaned"), None

    with monkeypatch.context() as first:
        first.setattr(fleet, "grade", orphan)
        assert main(argv) == 4
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert _launches(fleet) == 2


@pytest.mark.parametrize("skipped_again", [False, True], ids=["passes", "skips"])
def test_rewritten_record_keeps_the_worker_evidence_of_recovered_corners(
    legacy_unsharded_probe_record,  # noqa: F811
    monkeypatch,
    skipped_again,
):
    """What ran the recovered corners survives the rewrite (#10653, #11663)."""
    fleet, request, local, record = legacy_unsharded_probe_record
    units = [corner["corner_id"] for corner in record["corners"]]
    ran = units[:3]
    init = {"source": "home", "lines": None, "sha256": "sha256:" + "a" * 64}
    library = "sha256:" + "b" * 64
    # The entry for the skipped unit must not outlive the rewrite.
    record.update(
        sim_batch_reuse.recorded_init_payload(dict.fromkeys(units, init), set(units))
    )
    record.update(
        sim_batch_reuse.recorded_payload(dict.fromkeys(units, library), set(units))
    )
    path = local / sim_batch_complete.COMPLETE_FILENAME
    path.write_text(json.dumps(record))
    (local / "checkpoint.json").unlink(missing_ok=True)

    if skipped_again:
        _skip_retry(fleet, request, monkeypatch, local, _CODE)
    else:
        edit_options(request, timeout_s=999)
        fleet.default = fake_completed(_status("done"))
        assert main(["sim", str(request), "--resume", "-o", str(local)]) == 0

    rewritten = _record(local)
    inits = sim_batch_reuse.recorded_ngspice_init(rewritten)
    libraries = sim_batch_reuse.recorded_libraries(rewritten)
    assert {unit: inits.get(unit) for unit in ran} == dict.fromkeys(ran, init)
    assert {unit: libraries.get(unit) for unit in ran} == dict.fromkeys(ran, library)
    assert inits.get(units[3]) != init
    assert libraries.get(units[3]) != library


def test_record_decides_the_units_a_retry_map_does_not_list(tmp_path, monkeypatch):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    edit_options(request, timeout_s=120)

    def skip(*, point, measurements_spec, **kwargs):
        return sim._unrun_corner_report(point, measurements_spec, _CODE), None

    with monkeypatch.context() as old:
        _as_old_client(old)
        old.setattr(fleet, "grade", skip)
        assert main(argv) == 4
    record = _record(local)
    units = [corner["corner_id"] for corner in record["corners"]]
    (local / "checkpoint.json").unlink(missing_ok=True)
    # As if an earlier, shorter limit had skipped the first shard.
    first = record["remote"]["fleet"][0]["job_id"]
    edit_options(fleet.root / first / "inputs" / "request.json", timeout_s=60)

    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 4
    assert sorted(fleet.grades) == sorted(units[:2])
    assert _launches(fleet) == 4
    assert (local / "batch-shards.json").is_file()

    # The retry map lists only the first two units; the record holds the rest.
    fleet.grades.clear()
    assert main(argv) == 4
    assert not fleet.grades
    assert _launches(fleet) == 4
    corners = json.loads((local / "report.json").read_bytes())["corners"]
    assert [c["status"] for c in corners] == ["pass", "pass", "error", "error"]

    edit_options(request, timeout_s=999)
    assert main(argv) == 0
    assert sorted(fleet.grades) == sorted(units[2:])
    assert _launches(fleet) == 6


def _rounds(local):
    report = json.loads((local / "report.json").read_bytes())
    run = report["environment"]["remote"]["run"]
    return run["observed_rounds"], run["rounds"], run["history_coverage"]


@pytest.mark.parametrize("skipped_again", [False, True], ids=["passes", "skips-first"])
def test_retry_of_an_older_record_is_counted_as_a_round(
    tmp_path, monkeypatch, skipped_again
):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    _skip_at_60s(fleet, monkeypatch, range(24, 28), limits=(60, 120))
    with monkeypatch.context() as old:
        _as_old_client(old)
        assert main(argv) == 4
    (local / "checkpoint.json").unlink(missing_ok=True)
    assert _rounds(local) == (1, 1, "from_start")

    fleet.default = fake_completed(_status("done"))
    rounds = 2
    if skipped_again:
        # One job each time, so the record (not a shard map) carries the history.
        argv = ["sim", str(request), "--resume", "-o", str(local)]
        edit_options(request, timeout_s=120)
        assert main(argv) == 4
        assert _rounds(local) == (2, 2, "from_start")
        rounds = 3

    edit_options(request, timeout_s=999)
    for _ in range(2):  # the second pass re-reports the finished record
        assert main(argv) == 0
        assert _rounds(local) == (rounds, rounds, "from_start")
        assert _launches(fleet) == 4
    history = _record(local)["history"]
    assert history["observed_rounds"] == rounds
    assert len(history["jobs"]) == 4


def test_retry_of_a_record_without_history_is_partial(tmp_path, monkeypatch):
    fleet, request, local, argv = _setup(tmp_path, monkeypatch)
    _skip_at_60s(fleet, monkeypatch, range(24, 28))
    with monkeypatch.context() as old:
        _as_old_client(old)
        assert main(argv) == 4
    record = _record(local)
    record["history"] = None
    (local / sim_batch_complete.COMPLETE_FILENAME).write_text(json.dumps(record))
    (local / "checkpoint.json").unlink(missing_ok=True)

    edit_options(request, timeout_s=999)
    fleet.default = fake_completed(_status("done"))
    assert main(argv) == 0
    assert _rounds(local) == (1, None, "partial")
