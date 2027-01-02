"""``klt sim --cancel <dir>/set-manifest.json`` (issue #12616): which jobs of a
stopped ``--batch-set`` are cancelled, what is reported and recorded, and what
a repeat does.

The refusals made before any cancel are in test_sim_set_cancel_refusals.py.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.cancel_map_fakes import install, refused
from helpers.cancel_set_fakes import (
    cancel,
    receipt,
    records,
    without_records,
    write_set,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_cancel
from klayout_tools.cli import main
from klayout_tools.sim_batch_contract import (
    BATCH_JOB_INTERRUPTED_CODE,
    BatchClientInterrupted,
)
from klayout_tools.sim_batch_observer import current_job_observer
from klayout_tools.sim_set_runtime import _Manifest, _MemberScheduler
from test_sim_batch import FAKE_BUCKET


def _outcomes(payload):
    return {job["job_id"]: job["outcome"] for job in payload["jobs"]}


@pytest.mark.parametrize("argument", ["./set-manifest.json", "set-manifest.json"])
def test_every_recorded_job_is_cancelled_once(tmp_path, monkeypatch, capsys, argument):
    """A retried member, one left running and one never submitted: the first
    member's receipt names only its second job."""
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A", "B"], ["C"], []], ["error", "running", "pending"])
    before = json.loads(path.read_text())
    monkeypatch.chdir(path.parent)

    code, payload = cancel(argument, capsys)

    assert code == 0
    assert runner.cancelled == ["A", "B", "C"]
    assert [call[1] for call in runner.calls] == ["cancel"] * 3  # nothing launched
    assert [
        (job["index"], job["request"], job["member_status"], job["outcome"])
        for job in payload["jobs"]
    ] == [
        (0, before["requests"][0]["request"], "error", "cancelled"),
        (0, before["requests"][0]["request"], "error", "cancelled"),
        (1, before["requests"][1]["request"], "running", "cancelled"),
    ]
    assert payload["schema_version"] == 1
    assert payload["manifest_path"] == argument
    assert payload["status"] == "complete"
    assert (payload["attempted"], payload["unresolved"]) == (3, 0)
    assert payload["unresolved_job_ids"] == payload["unrecorded_job_ids"] == []
    assert payload["skipped"] == []
    assert payload["jobs"][0]["job_uri"] == f"s3://{FAKE_BUCKET}/jobs/A"
    assert records(path) == dict.fromkeys("ABC", "cancelled")
    # Only `cancel` was added, in the set's own layout, with no bucket name.
    assert without_records(path) == before
    assert path.read_text().startswith('{\n  "schema_version": 1,\n  "requests": [')
    assert FAKE_BUCKET not in path.read_text()


def test_a_manifest_an_interrupted_set_wrote_is_read(tmp_path, monkeypatch, capsys):
    """The real writer: a member whose first job was reclaimed and whose retry
    was interrupted lists both jobs, and its receipt names the second."""
    runner = install(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "amp.request.json").write_text("{}")
    jobs = iter(["j-old", "j-new"])

    def run(path, *, artifacts_dir, **kwargs):
        job = next(jobs)
        current_job_observer().on_job(job)
        Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
        Path(artifacts_dir, sb.BATCH_RECEIPT_FILENAME).write_text(
            json.dumps(receipt(job))
        )
        if job == "j-new":
            raise KeyboardInterrupt
        diagnostic = {"code": BATCH_JOB_INTERRUPTED_CODE, "message": "reclaimed"}
        return {
            "status": "error",
            "units": [{"id": "u0", "status": "error", "diagnostics": [diagnostic]}],
            "environment": {"remote": {"job_id": job}},
        }

    sim_set.run_sim_set(
        ["amp.request.json"],
        outdir="out",
        run=run,
        retry_interrupted=1,
        sleep=lambda seconds: None,
    )
    (member,) = json.loads((tmp_path / "out/set-manifest.json").read_text())["requests"]
    assert (member["status"], member["error_code"]) == ("error", "set_interrupted")
    assert (member["job_id"], member["job_ids"]) == (None, ["j-old", "j-new"])
    capsys.readouterr()

    code, payload = cancel("out/set-manifest.json", capsys)

    assert code == 0
    assert runner.cancelled == ["j-old", "j-new"]
    assert {job["request"] for job in payload["jobs"]} == {"amp.request.json"}


def _finished_queued_and_live(runner):
    """A finished, B queued with nothing to cancel, C cancellable."""
    runner.cancel_answers = {
        "A": refused("job A already finished ('done') — its outcome stands"),
        "B": refused("job B has no instance — nothing to cancel"),
    }
    runner.states = {"B": "pending"}


def test_a_refused_job_does_not_stop_the_rest_and_a_repeat_retries_it(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    _finished_queued_and_live(runner)
    path = write_set(tmp_path, [["A", "B"], ["C"], []])
    before = json.loads(path.read_text())

    code, payload = cancel(path, capsys)

    assert code == 4
    assert runner.cancelled == ["A", "B", "C"]
    assert _outcomes(payload) == {
        "A": "finished",
        "B": "nothing_to_cancel",
        "C": "cancelled",
    }
    assert payload["status"] == "incomplete"
    assert payload["unresolved_job_ids"] == ["B"]
    queued = payload["jobs"][1]
    assert (queued["resolved"], queued["status_state"]) == (False, "pending")
    assert "queued but not launched" in queued["hint"]
    assert records(path) == _outcomes(payload)

    # A repeat sends only the unsettled job, and reports the others as recorded.
    runner.cancelled.clear()
    code, payload = cancel(path, capsys)
    assert code == 4
    assert runner.cancelled == ["B"]
    assert [job["attempted"] for job in payload["jobs"]] == [False, True, False]
    assert [job["resolved"] for job in payload["jobs"]] == [True, False, True]
    assert payload["jobs"][1]["previous_outcome"] == "nothing_to_cancel"
    assert payload["jobs"][0]["outcome"] == "finished"

    # Once it settles, a further repeat sends nothing.
    del runner.cancel_answers["B"]
    runner.cancelled.clear()
    assert cancel(path, capsys)[0] == 0
    assert runner.cancelled == ["B"]
    runner.cancelled.clear()
    code, payload = cancel(path, capsys)
    assert (code, payload["status"], payload["attempted"]) == (0, "complete", 0)
    assert runner.cancelled == []
    assert set(_outcomes(payload)) == {"A", "B", "C"}
    assert without_records(path) == before


def test_each_way_a_cancel_ends_is_reported_and_recorded(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    runner.cancel_answers = {
        "denied": refused(f"could not mark denied cancelled in s3://{FAKE_BUCKET}/x"),
        "slow": subprocess.TimeoutExpired("cancel", 900),
        "killed": fake_completed(returncode=-9),
        "idle": refused("job idle has no instance — nothing to cancel"),
        "stuck": fake_completed("", stderr="WARNING: could not terminate i-0abc"),
    }
    runner.states = {"idle": "done"}
    jobs = ["ok", "denied", "slow", "killed", "idle", "stuck"]
    path = write_set(tmp_path, [jobs[:3], jobs[3:]])

    code, payload = cancel(path, capsys)

    expected = {
        "ok": "cancelled",
        "denied": "failed",
        "slow": "unknown",
        "killed": "unknown",
        "idle": "nothing_to_cancel",
        "stuck": "unterminated",
    }
    assert code == 4
    assert runner.cancelled == jobs  # each once: nothing is retried in a run
    assert _outcomes(payload) == records(path) == expected
    assert payload["unresolved_job_ids"] == ["denied", "slow", "killed", "stuck"]
    by_job = {job["job_id"]: job for job in payload["jobs"]}
    assert "<bucket>" in by_job["denied"]["detail"]
    assert by_job["idle"]["status_state"] == "done"
    assert by_job["stuck"]["unterminated_instances"] == ["i-0abc"]
    assert [by_job[job]["index"] for job in jobs] == [0, 0, 0, 1, 1, 1]
    assert FAKE_BUCKET not in path.read_text()


def test_an_interrupted_cancel_keeps_what_it_learned(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A", "B"], ["C"]])
    runner.cancel_answers["B"] = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        cancel(path, capsys)

    assert records(path) == {"A": "cancelled", "B": "unknown"}

    del runner.cancel_answers["B"]
    runner.cancelled.clear()
    code, payload = cancel(path, capsys)
    assert code == 0
    assert runner.cancelled == ["B", "C"]
    assert payload["jobs"][1]["previous_outcome"] == "unknown"


def test_a_record_that_cannot_be_written_is_reported(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])
    before = path.read_text()

    def full(path, document):
        raise OSError("No space left on device")

    monkeypatch.setattr(sim_set_cancel, "_publish", full)

    code, payload = cancel(path, capsys)

    assert code == 4
    assert runner.cancelled == ["A", "B"]
    assert payload["status"] == "incomplete"
    assert payload["unrecorded_job_ids"] == ["A", "B"]
    assert payload["unresolved_job_ids"] == []
    assert _outcomes(payload) == {"A": "cancelled", "B": "cancelled"}
    assert "No space left" in payload["jobs"][0]["record_error"]
    assert path.read_text() == before


def test_a_failed_write_leaves_no_temporary_file(tmp_path, monkeypatch, capsys):
    install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])

    def fail(source, target):
        raise OSError("Read-only file system")

    monkeypatch.setattr(sim_set_cancel.os, "replace", fail)

    code, payload = cancel(path, capsys)

    assert code == 4
    assert "Read-only file system" in payload["jobs"][0]["record_error"]
    assert sorted(item.name for item in path.parent.iterdir()) == [
        "req0",
        "set-manifest.json",
    ]


@pytest.mark.parametrize("change", ["rerun", "removed", "other request"])
def test_a_manifest_rewritten_during_a_cancel_is_not_overwritten(
    tmp_path, monkeypatch, capsys, change
):
    """A new run of the set replaces the manifest and lists new jobs."""
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"], ["C"]])

    def edit():
        document = json.loads(path.read_text())
        member = document["requests"][1]
        if change == "rerun":
            member.update(job_id=None, job_ids=[], status="pending")
        elif change == "removed":
            del document["requests"][1:]
        else:
            member["request"] = "other.request.json"
        path.write_text(json.dumps(document))
        return fake_completed("cancelled job A")

    runner.cancel_answers["A"] = edit

    code, payload = cancel(path, capsys)

    assert code == 4
    assert "B" not in runner.cancelled
    late = payload["jobs"][1]
    assert (late["attempted"], late["outcome"]) == (False, "failed")
    assert "no longer lists this job" in late["record_error"]
    assert "B" in payload["unrecorded_job_ids"]
    assert "B" not in records(path)
    assert records(path)["A"] == "cancelled"


def test_a_job_two_members_list_is_sent_once(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["A", "B"]])

    code, payload = cancel(path, capsys)

    assert code == 0
    assert runner.cancelled == ["A", "B"]
    assert [(job["job_id"], job["index"]) for job in payload["jobs"]] == [
        ("A", 0),
        ("B", 1),
    ]
    (skipped,) = payload["skipped"]
    assert (skipped["job_id"], skipped["index"]) == ("A", 1)
    assert skipped["reason"] == "listed by member 0"


def test_a_single_job_id_the_list_has_not_caught_up_with_is_cancelled(
    tmp_path, monkeypatch, capsys
):
    """The set writes ``job_ids`` and ``job_id`` in two steps."""
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])
    document = json.loads(path.read_text())
    document["requests"][0].update(job_id="B")
    path.write_text(json.dumps(document))

    assert cancel(path, capsys)[0] == 0
    assert runner.cancelled == ["A", "B"]


def test_a_set_that_submitted_nothing_succeeds(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [[], []], ["pending", "pending"])
    before = path.read_text()

    code, payload = cancel(path, capsys)

    assert (code, payload["status"], payload["jobs"]) == (0, "complete", [])
    assert runner.cancelled == []
    assert path.read_text() == before


def test_the_request_can_supply_the_destination(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    monkeypatch.delenv(sb.REGION_ENV)
    path = write_set(tmp_path, [["A"]])
    request = tmp_path / "member.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "amp.spice",
                "analysis": {"type": "op"},
                "batch": {"region": "us-east-1"},
            }
        )
    )

    code, payload = cancel(path, capsys, request=request)

    assert (code, payload["region"]) == (0, "us-east-1")
    assert runner.calls[0][-2:] == ["--region", "us-east-1"]


def test_text_output_names_each_job_its_member_and_its_outcome(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    _finished_queued_and_live(runner)
    runner.cancel_answers["D"] = fake_completed(
        "", stderr="WARNING: could not terminate i-0abc"
    )
    path = write_set(tmp_path, [["A", "B"], ["C", "D"], ["A"]], ["error", "running"])
    first, second = (
        member["request"] for member in json.loads(path.read_text())["requests"][:2]
    )

    assert main(["sim", "--cancel", str(path)]) == 4
    out = capsys.readouterr().out

    assert f"set manifest: {path}" in out
    assert f"finished: A  (member 0 {first}, error)" in out
    assert f"nothing_to_cancel: B  (member 0 {first}, error)" in out
    assert "  hint: job is pending" in out
    assert f"cancelled: C  (member 1 {second}, running)" in out
    assert "  warning: WARNING: could not terminate i-0abc" in out
    assert "ask for an authorized cancel" in out
    assert "skipped: A  (member 2 " in out
    assert ": listed by member 0" in out
    assert "status: incomplete -- 4 attempted, 2 unresolved, 0 not recorded" in out
    assert "still need attention: B, D. Repeating this command" in out

    assert main(["sim", "--cancel", str(path)]) == 4
    out = capsys.readouterr().out
    assert f"finished: A  (member 0 {first}, error, recorded by an earlier run)" in out
    assert "  previous outcome: unterminated" in out

    runner.cancel_answers.clear()
    assert main(["sim", "--cancel", str(path)]) == 0
    out = capsys.readouterr().out
    assert "status: complete -- 2 attempted, 0 unresolved" in out
    assert "still need attention" not in out


def test_a_stopped_set_names_the_command_that_cancels_its_jobs(tmp_path, capsys):
    path = tmp_path / "my out" / "set-manifest.json"
    manifest = _Manifest(str(path), ["a.json"], [str(path.parent / "a")])
    manifest.append_job(0, "j-1")
    scheduler = _MemberScheduler(["a.json"], manifest, None, 1.0, lambda *_: {})
    stop = BatchClientInterrupted("client terminated by SIGTERM", job_id="", signum=15)

    scheduler._flush_interrupted(stop)

    assert capsys.readouterr().err == (
        "klt sim: client terminated by SIGTERM; jobs of unfinished members: j-1 "
        "(check klt sim --job-status, withdraw every job of the set with klt sim "
        f"--cancel '{path}')\n"
    )


def test_the_store_is_checked_again_before_each_job(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])

    def change_store():
        (tmp_path / "batch-fleet.env").write_text("BATCH_JOB_BUCKET=other-store\n")
        return fake_completed()

    runner.cancel_answers["A"] = change_store

    code, payload = cancel(path, capsys)

    assert code == 4
    assert runner.cancelled == ["A"]
    late = payload["jobs"][1]
    assert (late["attempted"], late["outcome"]) == (False, "failed")
    assert "cannot cancel" in late["detail"]
    assert records(path) == {"A": "cancelled", "B": "failed"}
