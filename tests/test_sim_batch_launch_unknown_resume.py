"""A later run never repeats a paid launch that timed out unconfirmed (#10665).

Resume, the ``--batch-set`` retry and an interrupted client keep the original
job ID until evidence confirms the launch. Every fleet call is faked.
"""

import json
import re

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_record
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _shard_resume_fixture,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_batch_launch_recovery import _corner_request
from test_sim_batch_launch_timeout import timed_out
from test_sim_decks_batch_split import _request

_UNREADABLE = fake_completed(returncode=1, stderr="Access denied")


class _Fleet:
    """Answer each job's status reads from ``states`` for as long as it is set
    (unreadable otherwise), and time out the paid launch of ``timeouts``."""

    def __init__(self, runner, forward):
        self.runner, self.forward = runner, forward
        self.states: dict[str, str] = {}
        self.timeouts: set[str] = set()
        self.listed: list[str] = []
        self.on_status = lambda job_id: None

    def __call__(self, argv, timeout_s):
        joined = " ".join(argv)
        status = re.search(r"/(klt-sim-\d+)/status\.json", joined)
        if status:
            self.runner.calls.append(list(argv))
            self.on_status(status[1])
            state = self.states.get(status[1])
            if state is None:
                return _UNREADABLE
            return fake_completed(_status(state, job_id=status[1]))
        if "status --json" in joined:
            self.runner.calls.append(list(argv))
            rows = [instance(f"i-{job}", job, AT) for job in self.listed]
            return fake_completed(json.dumps(inventory(*rows)))
        if "--apply" in argv and argv[3] in self.timeouts:
            self.runner.calls.append(list(argv))
            raise timed_out()
        return self.forward(argv, timeout_s)

    def launched(self):
        return sorted(argv[3] for argv in self.runner.argvs_matching("--apply"))


def _number_jobs(monkeypatch):
    jobs = iter(f"klt-sim-{n}" for n in range(1, 20))
    monkeypatch.setattr(sb, "new_job_id", lambda: next(jobs))


def _shards(path):
    return json.loads(path.read_text())["shards"]


def _unconfirmed_corner_shard(tmp_path, monkeypatch):
    """Two corner shards: the first collected, the second's paid launch timed
    out with nothing to confirm it."""
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    cloud = _Fleet(runner, sb._run_subprocess)
    monkeypatch.setattr(sb, "_run_subprocess", cloud)
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    _number_jobs(monkeypatch)
    # Concurrent shards take the two IDs in either order; time out whichever is
    # launched for the second slice by timing out ``klt-sim-2``.
    cloud.states["klt-sim-1"] = "done"
    cloud.timeouts.add("klt-sim-2")
    recorded_at_probe = []

    def on_status(job_id):
        if job_id == "klt-sim-2" and not recorded_at_probe:
            rows = {row["job_id"]: row for row in _shards(manifest_path)}
            recorded_at_probe.append(rows[job_id].get("launch_outcome_unknown"))

    cloud.on_status = on_status
    fleet()
    # The doubt is on disk before the first probe, which can be interrupted.
    assert recorded_at_probe == [True]
    assert cloud.launched() == ["klt-sim-1", "klt-sim-2"]
    return cloud, fleet, manifest_path


def _row(manifest_path, job_id):
    (row,) = [row for row in _shards(manifest_path) if row["job_id"] == job_id]
    return row


def test_resume_never_replaces_an_unconfirmed_corner_shard(tmp_path, monkeypatch):
    cloud, fleet, manifest_path = _unconfirmed_corner_shard(tmp_path, monkeypatch)

    # Neither the inventory nor the status says anything, however often asked.
    for _ in range(3):
        corners, _, _ = fleet(resume=True)
        assert [c["status"] for c in corners].count("pass") == 2
        row = _row(manifest_path, "klt-sim-2")
        assert (row["state"], row["launch_outcome_unknown"]) == ("launching", True)
        assert not row.get("unstarted_waited_at")
        assert cloud.launched() == ["klt-sim-1", "klt-sim-2"]

    cloud.states["klt-sim-2"] = "done"
    corners, _, env = fleet(resume=True)
    assert all(corner["status"] == "pass" for corner in corners)
    assert "klt-sim-2" in [shard["job_id"] for shard in env["fleet"]]
    row = _row(manifest_path, "klt-sim-2")
    assert row["state"] == "collected" and not row["launch_outcome_unknown"]
    assert cloud.launched() == ["klt-sim-1", "klt-sim-2"]


def test_an_unconfirmed_shard_names_the_way_out(tmp_path, monkeypatch):
    """``--resume`` alone never gives up an unconfirmed shard job: its lost
    units name the cancel that does, and say to resume again (#11999)."""
    cloud, fleet, manifest_path = _unconfirmed_corner_shard(tmp_path, monkeypatch)

    corners, _, _ = fleet(resume=True)

    lost = [c for c in corners if c["status"] == "error"]
    assert len(lost) == 2
    (message,) = {d["message"] for c in lost for d in c["diagnostics"]}
    assert message.startswith(
        "shard lost: The recorded paid launch is still unconfirmed. Job klt-sim-2 "
        "may still start."
    )
    assert "--resume keeps this job and launches nothing for it" in message
    assert (
        "run `klt sim <request> --cancel klt-sim-2` (replace <request> with the "
        "original request file path), then repeat --resume, which submits its "
        "units as a new job" in message
    )
    assert "without --resume" not in message
    assert cloud.launched() == ["klt-sim-1", "klt-sim-2"]


def test_resume_keeps_a_listed_corner_shard_with_unreadable_status(
    tmp_path, monkeypatch
):
    cloud, fleet, manifest_path = _unconfirmed_corner_shard(tmp_path, monkeypatch)
    cloud.listed = ["klt-sim-2"]
    cloud.runner.calls.clear()
    # The poll of the listed job gives up at once rather than waiting it out.
    request = {
        "netlist": "body.spice",
        "batch": {
            "bucket": "fake-bucket",
            "provision_script_path": str(tmp_path / "batch-fleet-provision.sh"),
            "poll_interval_s": 0.0,
        },
    }

    def poll(config, job_id, **kwargs):
        raise sb.BatchError("status unreadable", code="batch_poll_timeout")

    monkeypatch.setattr(sb, "poll_status", poll)
    for _ in range(2):
        fleet(resume=True)
        row = _row(manifest_path, "klt-sim-2")
        assert (row["job_id"], row["state"]) == ("klt-sim-2", "launched"), request
        assert cloud.launched() == []
    assert cloud.runner.argvs_matching("status --json")


def _deck_report(deck_id):
    unit = {"id": deck_id, "status": "pass", "engine_version": None}
    return {
        "report.json": json.dumps({"mode": "decks", "status": "pass", "units": [unit]})
    }


@pytest.mark.parametrize("submit_only", [False, True])
def test_deck_receipt_keeps_timed_out_job_past_startup_grace(
    tmp_path, monkeypatch, capsys, submit_only
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    cloud = _Fleet(runner, sb._run_subprocess)
    monkeypatch.setattr(sb, "_run_subprocess", cloud)
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    _number_jobs(monkeypatch)
    job_id = "klt-sim-1"
    cloud.timeouts.add(job_id)
    runner.outputs_by_job[job_id] = _deck_report("d0")
    path = _write_request(tmp_path, _request(tmp_path, count=1))
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]

    assert main([*args, "--submit-only"] if submit_only else args) == 1
    assert _stderr_json(capsys)["error"]["job_id"] == job_id
    receipt_path = outdir / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(receipt_path.read_text())
    assert receipt["launch_state"] == "launching"
    assert receipt["launch_outcome_unknown"] is True
    # Unlike an interrupted client, a paid timeout cannot age into a retry.
    receipt["launch_started_at"] = "2020-01-01T00:00:00+00:00"
    receipt_path.write_text(json.dumps(receipt))
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id: False)
    assert main([*args, "--resume"]) == 1
    error = _stderr_json(capsys)["error"]
    assert (error["code"], error["job_id"]) == ("batch_launch_unknown", job_id)
    assert cloud.launched() == [job_id]

    monkeypatch.setattr(sb, "job_exists", lambda config, job_id: True)
    cloud.states[job_id] = "done"
    assert main([*args, "--resume"]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] == 1
    assert cloud.launched() == [job_id]


def _split_member(tmp_path, monkeypatch):
    """Two decks, one per job: ``d0``'s launch times out unconfirmed and
    ``d1``'s job is interrupted, so the set retries the member."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    cloud = _Fleet(runner, sb._run_subprocess)
    monkeypatch.setattr(sb, "_run_subprocess", cloud)
    monkeypatch.setattr(sb.time, "sleep", lambda seconds: None)
    _number_jobs(monkeypatch)
    submit = sb.submit_job

    def remember_decks(config, job_id, spec, **kwargs):
        body = next(item.content for item in spec.inputs if item.name == "request.json")
        (deck,) = json.loads(body)["decks"]
        runner.outputs_by_job[job_id] = _deck_report(deck["id"])
        if deck["id"] == "d0" and not cloud.timeouts:
            cloud.timeouts.add(job_id)
        else:
            first_d1 = "interrupted" not in cloud.states.values()
            cloud.states[job_id] = "interrupted" if first_d1 else "done"
        return submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", remember_decks)
    knobs = {"interrupted_grace_s": 0.01, "poll_interval_s": 0.0}
    request = _request(tmp_path, count=2, max_units_per_job=1, **knobs)
    path = _write_request(tmp_path, request)
    return cloud, path, request


def test_member_retry_and_resume_keep_the_unconfirmed_deck_job(
    tmp_path, monkeypatch, capsys
):
    cloud, path, _ = _split_member(tmp_path, monkeypatch)
    outdir = tmp_path / "out"
    batch_set = ["sim", "--batch-set", str(path), "--retry-interrupted", "1"]

    assert main([*batch_set, "-o", str(outdir), "--format", "json"]) != 0
    (member,) = json.loads(capsys.readouterr().out)["requests"]
    assert member["interrupted_retries"] == 1
    # One paid call for d0; only the interrupted deck was replaced.
    launched = cloud.launched()
    assert len(launched) == 3 and len(set(launched)) == 3
    (unknown,) = cloud.timeouts
    assert launched.count(unknown) == 1

    assert unknown in member["job_ids"]
    retried = json.loads(open(member["report"]).read())
    (d0,) = [unit for unit in retried["units"] if unit["id"] == "d0"]
    assert d0["diagnostics"][0]["code"] == "batch_launch_unknown"
    (map_path,) = outdir.rglob(sb.BATCH_SHARDS_FILENAME)
    row = _row(map_path, unknown)
    assert (row["state"], row["launch_outcome_unknown"]) == ("launching", True)

    resume = ["sim", str(path), "-o", str(map_path.parent), "--resume"]
    assert main([*resume, "--format", "json"]) == 4  # an errored unit
    report = json.loads(capsys.readouterr().out)
    (d0,) = [unit for unit in report["units"] if unit["id"] == "d0"]
    assert d0["diagnostics"][0]["code"] == "batch_launch_unknown"
    assert _row(map_path, unknown)["state"] == "launching"
    assert cloud.launched().count(unknown) == 1

    cloud.states[unknown] = "done"
    assert main([*resume, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]
    assert _row(map_path, unknown)["state"] == "collected"
    assert cloud.launched().count(unknown) == 1


def test_changed_inputs_do_not_replace_an_unconfirmed_deck_job(
    tmp_path, monkeypatch, capsys
):
    cloud, path, request = _split_member(tmp_path, monkeypatch)
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]
    assert main(args) != 0
    capsys.readouterr()
    before = cloud.launched()
    (unknown,) = cloud.timeouts

    deck = tmp_path / request["decks"][0]["deck"]
    deck.write_text(deck.read_text() + "* edited\n")
    assert main([*args, "--resume"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown"
    assert "changed since their paid launch" in error["message"]
    assert unknown in error["message"]
    assert cloud.launched() == before


@pytest.mark.parametrize("probe", ["status --json", "status.json"])
def test_interrupting_a_probe_leaves_the_launch_unknown(
    tmp_path, monkeypatch, capsys, probe
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    cloud = _Fleet(runner, sb._run_subprocess)
    interrupts = [KeyboardInterrupt()]

    def interrupted(argv, timeout_s):
        if interrupts and probe in " ".join(argv):
            raise interrupts.pop()
        return cloud(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", interrupted)
    monkeypatch.setattr(sb.time, "sleep", lambda seconds: None)
    _number_jobs(monkeypatch)
    cloud.timeouts.add("klt-sim-1")
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    outdir = tmp_path / "out"
    args = ["sim", str(path), "-o", str(outdir), "--format", "json"]

    try:
        code = main(args)
    except KeyboardInterrupt:
        code = None
    assert code != 0 and not interrupts
    capsys.readouterr()
    receipt = json.loads((outdir / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["launch_outcome_unknown"] is True
    assert "launch_ended_at" not in receipt

    assert main([*args, "--resume"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_launch_unknown" and error["job_id"] == "klt-sim-1"
    assert cloud.launched() == ["klt-sim-1"]


def _two_shard_resume(tmp_path, monkeypatch):
    """A two-host CLI request against a fleet that counts paid launches."""
    monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)
    path, fleet = _corner_request(tmp_path, monkeypatch, two_hosts=True)
    args = ["sim", str(path), "-o", str(tmp_path / "out"), "--format", "json"]
    return args, fleet, tmp_path / "out" / sb.BATCH_SHARDS_FILENAME


def _launches(fleet):
    return len(fleet.argvs_matching("--apply"))


def _job_ids(manifest_path):
    return [row["job_id"] for row in _shards(manifest_path)]


def test_harvest_never_replaces_an_unconfirmed_shard_with_no_contract(
    tmp_path, monkeypatch, capsys
):
    args, fleet, manifest_path = _two_shard_resume(tmp_path, monkeypatch)
    fleet.launch_outcomes = [timed_out(), timed_out()]
    assert main(args) != 0
    job_ids = _job_ids(manifest_path)
    assert _launches(fleet) == 2

    fleet.expired = set(job_ids)
    for _ in range(2):
        assert main([*args, "--resume"]) != 0
        assert _launches(fleet) == 2
        assert _job_ids(manifest_path) == job_ids
    capsys.readouterr()


def test_harvest_never_replaces_a_listed_shard_with_no_contract(
    tmp_path, monkeypatch, capsys
):
    args, fleet, manifest_path = _two_shard_resume(tmp_path, monkeypatch)
    assert main([*args, "--submit-only"]) == 0
    job_ids = _job_ids(manifest_path)
    assert _launches(fleet) == 2

    fleet.expired, fleet.up = set(job_ids), set(job_ids)
    fleet.status_reads = [_UNREADABLE] * 40
    assert main([*args, "--resume"]) != 0
    assert _launches(fleet) == 2
    assert _job_ids(manifest_path) == job_ids
    capsys.readouterr()
