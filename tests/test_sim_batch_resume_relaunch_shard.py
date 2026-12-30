"""``--resume`` launches a never-started ``launching`` shard under its own
job id (issue #11574).

A shard left ``launching`` with a known launch outcome -- written by a client
older than #10673, or by a launch that failed other than by a timeout or a
refusal -- used to be waited out once, stamped ``unstarted_waited_at``, and
submitted again under a new job id by the next ``--resume``. It now follows
the rule of a single-job receipt (#10567): once neither the fleet's inventory
nor a ``status.json`` says its launch landed, after the window in which it
still could, the recorded job is launched again by the same ``--resume`` and
collected. Every test here goes through ``run_sim`` against the fake S3
transport: nothing calls the cloud. A paid launch that timed out is never
launched again; that contract lives in test_sim_batch_launch_unknown_resume.py.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_record as record
from klayout_tools.cli import main
from test_sim_batch import (
    _graded_report_document,
    _launches,
    _sim_report,
)
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_batch_launch_recovery import _corner_request
from test_sim_batch_resume_running_shard import (
    THROTTLED,
    UNREADABLE,
    _abandoned,
    _codes,
    _Fleet,
    _unit,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: Long enough ago that no launch can still land.
LONG_AGO = "2020-01-01T00:00:00+00:00"
STAMP = "unstarted_waited_at"
#: A frozen clock for the rule's age, so a window left is exact.
NOW = datetime(2026, 1, 1, tzinfo=UTC)
#: The launch of a shard whose window is still open began this long ago.
BEGAN_S = 100.0


def _launching(tmp_path, monkeypatch, *, units=4):
    """A first run launched both shards and gave up polling. The first
    shard's entry is rewritten as a launch whose outcome is known and whose
    job never published a ``status.json``."""
    fleet = _Fleet(tmp_path, monkeypatch, units=units, hosts=2)
    _abandoned(fleet)
    job = fleet.job(_unit(0))
    fleet.set_launching(job)
    fleet.scripts[job] = [UNREADABLE]
    return fleet, job


def _edit(fleet, job, **fields):
    document = fleet.read_map()
    for entry in document["shards"]:
        if entry["job_id"] == job:
            entry.update(fields)
    fleet.map_path.write_text(json.dumps(document))


def _began_ago(monkeypatch, fleet, job, seconds=BEGAN_S):
    """``job``'s launch began ``seconds`` ago on a frozen clock."""
    monkeypatch.setattr(record, "_utc_now", lambda: NOW)
    _edit(fleet, job, launch_started_at=(NOW - timedelta(seconds=seconds)).isoformat())


def _seconds_waited(fleet):
    """The whole seconds the client slept: ``_abortable_sleep``'s slices."""
    return fleet.runner.sleeps.count(1.0)


def _land_once_relaunched(monkeypatch, fleet, job, slept_before=None):
    """Let ``job``'s launch land: from its launch command on, the job's
    ``status.json`` answers ``done``. ``slept_before`` collects the seconds
    the client had slept when that command arrived."""
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        result = inner(argv, timeout_s)
        if "launch" in argv and "--apply" in argv and job in argv:
            if slept_before is not None:
                slept_before.append(_seconds_waited(fleet))
            fleet.scripts[job] = ["done"]
        return result

    monkeypatch.setattr(sb, "_run_subprocess", transport)


def _readable_inventory(monkeypatch, *rows):
    """A fleet inventory that reads, listing ``rows`` (none by default)."""
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory(*rows)))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)


def _lost(report):
    """The ``lost_shard`` diagnostic every unrun unit of a shard carries."""
    found = [
        d
        for c in report["corners"]
        for d in c["diagnostics"]
        if d["code"] == "lost_shard"
    ]
    assert len({d["message"] for d in found}) == 1
    return found[0]


def test_one_resume_relaunches_a_never_started_shard_under_its_recorded_id(
    tmp_path, monkeypatch, capsys
):
    """The job has a ``job.json``, no ``status.json`` and no instance, and
    its launch began long ago: the resume launches it under the id the map
    records, uploads nothing again, and collects its units."""
    fleet, job = _launching(tmp_path, monkeypatch)
    _edit(fleet, job, launch_started_at=LONG_AGO)
    _land_once_relaunched(monkeypatch, fleet, job)
    launches = len(_launches(fleet.runner))

    report = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in report["corners"])
    assert [argv[3] for argv in _launches(fleet.runner)[launches:]] == [job]
    assert len(fleet.submitted) == 2
    assert not fleet.map_path.exists()
    assert (
        f"batch job {job} had been submitted but never launched; launched it"
        in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("inventory", "window_s"),
    [(False, sb._BATCH_PROVISION_SLACK_S), (True, sb._LAUNCHING_UNSTARTED_LIMIT_S)],
    ids=["inventory-unreadable", "not-listed"],
)
def test_nothing_is_launched_before_the_launch_can_no_longer_land(
    tmp_path, monkeypatch, capsys, inventory, window_s
):
    """The launch began 100 s ago. With an inventory that does not list the
    job the resume waits 600 s from its start; with one that cannot be read
    only age is left, and it waits 1800 s. Then it launches the job."""
    fleet, job = _launching(tmp_path, monkeypatch)
    if inventory:
        _readable_inventory(monkeypatch)
    _began_ago(monkeypatch, fleet, job)
    waited = []
    _land_once_relaunched(monkeypatch, fleet, job, waited)

    report = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in report["corners"])
    assert waited == [window_s - BEGAN_S]
    assert (
        f"its launch began {BEGAN_S:g}s ago and has no recorded outcome; "
        f"waiting up to {window_s - BEGAN_S:g}s for it before launching it again"
        in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    "evidence", ["listed", "status-during-the-wait", "statusless", "allocation"]
)
def test_nothing_is_launched_while_evidence_says_the_launch_may_have_landed(
    tmp_path, monkeypatch, evidence
):
    """An instance in the inventory, a ``status.json`` that appears during the
    wait or that carries no state, and a recorded allocation each say the
    launch landed: the shard is recorded ``launched`` under its job and
    polled, never launched again. A stateless status is refused by the poll
    as for any other job, and an entry that is only listed, or confirmed by
    the map, keeps its 600 s bound (#9100)."""
    fleet, job = _launching(tmp_path, monkeypatch)
    _began_ago(monkeypatch, fleet, job)
    launches = len(_launches(fleet.runner))
    if evidence == "listed":
        _readable_inventory(monkeypatch, instance("i-0", job, AT))
    elif evidence == "status-during-the-wait":
        # Three reads by the harvest, then one per probe of the wait.
        fleet.scripts[job] = [UNREADABLE] * 4 + ["running"]
    elif evidence == "statusless":
        answer = fleet._status
        monkeypatch.setattr(
            fleet,
            "_status",
            lambda asked: fake_completed("{}") if asked == job else answer(asked),
        )
    else:
        _edit(fleet, job, allocation_confirmed=True)

    report = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == launches
    assert _codes(report) == (
        {"lost_shard"} if evidence == "statusless" else {"batch_poll_timeout"}
    )
    entry = fleet.entry(job)
    assert (entry["state"], entry["job_id"]) == ("launched", job)


def test_a_status_that_cannot_be_read_authorizes_no_launch(tmp_path, monkeypatch):
    """Throttled reads are not a missing ``status.json``: after a second look
    the shard is reported lost with the reason, and the entry is left as it
    was for a later ``--resume``."""
    fleet, job = _launching(tmp_path, monkeypatch)
    _edit(fleet, job, launch_started_at=LONG_AGO)
    fleet.scripts[job] = [THROTTLED]
    launches = len(_launches(fleet.runner))

    report = fleet.run(resume=True)

    assert len(_launches(fleet.runner)) == launches
    assert _codes(report) == {"lost_shard"}
    message = _lost(report)["message"]
    assert f"cannot tell whether batch job {job} was launched, so it was not" in message
    assert "SlowDown" in message
    entry = fleet.entry(job)
    assert (entry["state"], entry["job_id"]) == ("launching", job)


def test_a_refused_relaunch_keeps_the_shard_recoverable_under_the_same_id(
    tmp_path, monkeypatch
):
    """A launch refused for capacity returns the shard to ``submitted`` under
    its recorded id, the refusal is the shard's diagnostic, and the next
    resume launches that same job. One unit per shard, so the plan that
    resume draws keeps the shard and its job."""
    fleet, job = _launching(tmp_path, monkeypatch, units=2)
    _edit(fleet, job, launch_started_at=LONG_AGO)
    fleet.runner.queue(
        "launch --job",
        fake_completed(returncode=75, stderr="No capacity in any of the Spot pools"),
    )
    launches = len(_launches(fleet.runner))

    report = fleet.run(resume=True, capacity_retries=0)

    assert _lost(report)["cause_code"] == "batch_no_capacity"
    assert "No capacity" in _lost(report)["message"]
    entry = fleet.entry(job)
    assert (entry["state"], entry["job_id"]) == ("submitted", job)
    assert not entry.get(record.OUTCOME_UNKNOWN)
    assert len(_launches(fleet.runner)) == launches + 1

    _land_once_relaunched(monkeypatch, fleet, job)
    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert [argv[3] for argv in _launches(fleet.runner)[launches:]] == [job, job]
    assert len(fleet.submitted) == 2


def test_a_repeated_paid_launch_is_marked_before_its_command_runs(
    tmp_path, monkeypatch
):
    """The second launch of a ``launching`` entry records the doubt and its
    own start first, so a client killed during it leaves an entry no later
    ``--resume`` launches again (#10665)."""
    fleet, job = _launching(tmp_path, monkeypatch)
    _edit(fleet, job, launch_started_at=LONG_AGO)
    seen = []
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        if "launch" in argv and "--apply" in argv and job in argv:
            seen.append(fleet.entry(job))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)

    fleet.run(resume=True)

    (at_launch,) = seen
    assert at_launch["state"] == "launching"
    assert at_launch[record.OUTCOME_UNKNOWN] is True
    assert at_launch["launch_started_at"] != LONG_AGO
    assert fleet.entry(job)["launch_started_at"] == at_launch["launch_started_at"]


def test_a_relaunch_that_fails_keeps_a_new_window_of_its_own(tmp_path, monkeypatch):
    """A launch command that fails other than by a timeout or a refusal
    leaves the entry ``launching`` without the doubt, started when that
    command did: the next resume waits a full window again, then relaunches."""
    fleet, job = _launching(tmp_path, monkeypatch)
    _edit(fleet, job, launch_started_at=LONG_AGO)
    fleet.runner.queue(
        "launch --job", fake_completed(returncode=1, stderr="Connection reset")
    )
    launches = len(_launches(fleet.runner))

    first = fleet.run(resume=True)

    assert "lost_shard" in _codes(first)
    entry = fleet.entry(job)
    assert (entry["state"], entry["job_id"]) == ("launching", job)
    assert not entry.get(record.OUTCOME_UNKNOWN)
    assert entry["launch_started_at"] != LONG_AGO
    # The clock now says that attempt has just begun.
    monkeypatch.setattr(
        record, "_utc_now", lambda: datetime.fromisoformat(entry["launch_started_at"])
    )
    waited = []
    _land_once_relaunched(monkeypatch, fleet, job, waited)

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert [argv[3] for argv in _launches(fleet.runner)[launches:]] == [job, job]
    assert waited == [sb._BATCH_PROVISION_SLACK_S]
    assert len(fleet.submitted) == 2


@pytest.mark.parametrize("collect_partial", [False, True])
def test_attach_launches_nothing_for_a_launching_shard(
    tmp_path, monkeypatch, collect_partial
):
    """``--attach`` and ``--collect-partial`` follow the recorded job only."""
    fleet, job = _launching(tmp_path, monkeypatch)
    _edit(fleet, job, launch_started_at=LONG_AGO)
    launches = len(_launches(fleet.runner))

    fleet.run(attach_job_id=str(fleet.map_path), collect_partial=collect_partial)

    assert len(_launches(fleet.runner)) == launches
    assert fleet.entry(job)["state"] == "launching"


def test_a_batch_set_member_relaunches_its_never_started_shard(
    tmp_path, monkeypatch, capsys
):
    """The same recovery inside ``klt sim --batch-set --resume``."""
    path, fleet = _corner_request(tmp_path, monkeypatch, two_hosts=True)
    inner = sb._run_subprocess

    def shard_reports(argv, timeout_s):
        # Each job's own report covers its shard's corner alone.
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            (point,) = document["_explicit_points"]
            report = _sim_report(corner_ids=(f"tt_1.800_{point['temperature_c']}",))
            fleet.outputs_by_job[job_id] = {
                "report.json": json.dumps(_graded_report_document(json.loads(report)))
            }
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", shard_reports)
    set_dir = tmp_path / "set"
    member_dir = set_dir / "request"
    submit = ["sim", str(path), "-o", str(member_dir), "--format", "json"]
    assert main([*submit, "--submit-only"]) == 0
    capsys.readouterr()
    map_path = member_dir / sb.BATCH_SHARDS_FILENAME
    document = json.loads(map_path.read_text())
    stuck, finished = (shard["job_id"] for shard in document["shards"])
    for shard in document["shards"]:
        if shard["job_id"] == stuck:
            # A launch whose outcome is known, that never got an instance.
            shard.update(
                state="launching",
                launched_at=None,
                allocation_confirmed=None,
                launch_started_at=LONG_AGO,
            )
    map_path.write_text(json.dumps(document))
    fleet.paid.remove(stuck)  # its launch never landed: no status.json
    launches = len(fleet.argvs_matching("--apply"))

    code = main(
        [
            "sim",
            "--batch-set",
            str(path),
            "-o",
            str(set_dir),
            "--resume",
            "--format",
            "json",
        ]
    )

    assert code == 0
    (member,) = json.loads(capsys.readouterr().out)["requests"]
    assert member["status"] == "pass"
    assert [argv[3] for argv in fleet.argvs_matching("--apply")[launches:]] == [stuck]
    assert fleet.submitted == {stuck, finished}
    assert not map_path.exists()


def test_a_stamped_shard_from_an_earlier_client_keeps_its_job_id(tmp_path, monkeypatch):
    """Before #11574 a resume stamped a ``launching`` shard it had waited out
    and the next one submitted its units under a new id. A stamp an earlier
    client left is now ignored: the shard keeps its job id, and once its
    launch can no longer land the job is launched again under it."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    late = fleet.job(_unit(2))
    fleet.set_launching(late)
    document = fleet.read_map()
    for entry in document["shards"]:
        if entry["job_id"] == late:
            entry.update(
                launch_started_at="2020-01-01T00:00:00+00:00",
                unstarted_waited_at="2026-12-01T00:00:00+00:00",
            )
    fleet.map_path.write_text(json.dumps(document))
    launches = len(_launches(fleet.runner))
    fleet.scripts[late] = [UNREADABLE]

    fleet.run(resume=True)

    assert [argv[3] for argv in _launches(fleet.runner)[launches:]] == [late]
    assert len(fleet.submitted) == 2
    observed = fleet.entry(late)
    assert (observed["state"], observed["unstarted_waited_at"]) == ("launched", None)
    assert observed["launched_at"]
    # The relaunch is paid for: every later resume polls the job, whatever it reads.
    for _ in range(2):
        assert _codes(fleet.run(resume=True)) == {"batch_poll_timeout"}
        assert len(_launches(fleet.runner)) == launches + 1
        assert len(fleet.submitted) == 2

    fleet.scripts[late] = ["done"]
    last = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in last["corners"])
    assert not fleet.map_path.exists()


def test_submitting_again_does_not_launch_a_shard_a_resume_could_not_read(
    tmp_path, monkeypatch
):
    """A resume that could not read a ``launching`` shard's status launches
    nothing and leaves it ``launching`` (issue #11574). ``--submit-only`` runs
    no harvest and launches nothing for it either: it keeps its job id, as for
    any ``launching`` shard (issue #4686), and reports that launch unconfirmed
    instead of a submitted grid (issue #12300)."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    late = fleet.job(_unit(2))
    fleet.set_launching(late)
    fleet.scripts = {fleet.job(_unit(0)): ["running"], late: [THROTTLED]}
    assert "lost_shard" in _codes(fleet.run(resume=True))
    assert fleet.entry(late)["state"] == "launching"
    launches = len(_launches(fleet.runner))

    with pytest.raises(sim.SimError, match=late):
        fleet.run(submit_only=True)

    assert fleet.entry(late)["state"] == "launching"
    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2
