"""``--batch-set`` aggregate codes for capacity refusals that stay in a member's
returned report (issue #12109), through the CLI against the fake deck fleet and
clock."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_member
from klayout_tools.cli import main
from klayout_tools.sim_set_text import print_set_text
from test_sim_batch import _CAP_REFUSAL, _status
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request, _staged_ids
from test_sim_decks_split_capacity import _fleet
from test_sim_set_stall_retry import SET_SCHEMA_PATH
from test_sim_set_unsupported_withdrawal import UNKNOWN_VERB

_BOTH = ["batch_concurrency_cap", "batch_no_capacity"]


class _Resumed:
    """A three-deck member whose first run left every shard submitted, about to
    be resumed. ``refusals`` maps a deck id to the stderr its launches get."""

    def __init__(self, tmp_path, monkeypatch, capsys, *, withdrawal: bool) -> None:
        self.tmp_path = tmp_path
        self.capsys = capsys
        self.withdrawal = withdrawal
        self.restore_capacity = False
        self.refusals = dict.fromkeys(("d0", "d1", "d2"), _NO_CAPACITY)
        self.cancelled: list[str] = []
        self.withdrawals: list[str] = []
        self.commands: list[tuple[str, str]] = []
        poll = sb.poll_status
        self.fleet, _clock = _fleet(monkeypatch)
        # The real poll, so the set observes a launched job reach ``done``.
        monkeypatch.setattr(sb, "poll_status", poll)
        read = self.fleet.read

        def transport(argv, timeout_s):
            if argv[1] == "cancel-queued":
                return self._cancel(argv[2])
            if argv[-2].endswith("/status.json"):
                if argv[-2].split("/")[-2] in self.cancelled:
                    return fake_completed(_status("cancelled"))
            return read(argv, timeout_s)

        def launch(job, attempt):
            self.commands.append(("launch", job))
            message = self.refusals.get(self._deck(job))
            if not message:
                self.fleet.statuses[job] = {"state": "done", "exit_code": "0"}
            return message

        monkeypatch.setattr(sb, "_run_subprocess", transport)
        monkeypatch.setattr(sim_set_member, "CAPACITY_RETRY_BACKOFF_S", 0)
        self.fleet.launcher.refuse = launch
        request = _request(tmp_path, count=3, max_units_per_job=1, capacity_wait_s=6)
        self.path = write_request(tmp_path, request)
        (tmp_path / "batch-fleet.env").write_text(
            "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
        )

        _, first = self.run(retries=0)
        assert first["refused_codes"] == ["batch_no_capacity"]
        assert len(first["requests"][0]["job_ids"]) == 3
        assert list(self.launched().values()) == ["d0", "d1", "d2"]
        self.original = {
            self._deck(job): job for job in first["requests"][0]["job_ids"]
        }
        self.refusals = {"d1": _NO_CAPACITY, "d2": _CAP_REFUSAL}

    def _deck(self, job: str) -> str:
        (deck,) = _staged_ids(self.fleet.specs[job])
        return deck

    def _cancel(self, job: str):
        self.withdrawals.append(job)
        if not self.withdrawal:
            return fake_completed(returncode=2, stderr=UNKNOWN_VERB)
        self.cancelled.append(job)
        self.commands.append(("cancelled", job))
        if self.restore_capacity:
            self.refusals.pop(self._deck(job), None)
        return fake_completed(json.dumps({"job_id": job, "state": "cancelled"}))

    def run(self, *, retries: int, resume: bool = False) -> tuple[int, dict]:
        self.capsys.readouterr()
        code = main(
            ["sim", "--batch-set", str(self.path), "-o", str(self.tmp_path / "out")]
            + ["--capacity-retries", str(retries), "--format", "json"]
            + (["--resume"] if resume else [])
        )
        captured = self.capsys.readouterr()
        self.err = captured.err
        envelope = json.loads(captured.out)
        jsonschema.validate(envelope, json.loads(SET_SCHEMA_PATH.read_text()))
        return code, envelope

    def member(self, entry: dict) -> tuple[dict, dict]:
        """The member's report and its set-manifest record."""
        assert entry["error"] is None, entry
        report = json.loads(Path(entry["report"]).read_text())
        manifest = json.loads(
            (self.tmp_path / "out" / sim_set.MANIFEST_FILENAME).read_text()
        )
        return report, manifest["requests"][0]

    def launched(self) -> dict[str, str]:
        """Jobs given a paid launch command across both invocations, each with the
        deck it carries, in deck order."""
        jobs = sorted(self.fleet.launcher.attempts, key=self._deck)
        return {job: self._deck(job) for job in jobs}


def _assert_stopped_on_both_refusals(run: _Resumed, code: int, envelope: dict):
    """One attempt: exit 4, both codes, and the member keeps what it has."""
    (entry,) = envelope["requests"]
    assert code == entry["exit_code"] == 4 and entry["error"] is None
    assert envelope["refused_codes"] == _BOTH and envelope["refused"] == 1
    assert entry["refused_codes"] == _BOTH
    assert "capacity_retries" not in entry
    report, manifest = run.member(entry)
    assert [unit["status"] for unit in report["units"]] == ["pass", "error", "error"]
    assert [unit["diagnostics"][0]["code"] for unit in report["units"][1:]] == [
        "batch_no_capacity",
        "batch_concurrency_cap",
    ]
    launched = run.launched()
    assert list(launched.values()) == ["d0", "d1", "d2"]
    assert sorted(entry["job_ids"]) == sorted(launched)
    assert sorted(manifest["job_ids"]) == sorted(launched)
    assert manifest["attempts"] == 1


def test_unsupported_withdrawal_reports_both_codes_and_stops(
    tmp_path, monkeypatch, capsys
):
    run = _Resumed(tmp_path, monkeypatch, capsys, withdrawal=False)

    code, envelope = run.run(retries=1, resume=True)

    _assert_stopped_on_both_refusals(run, code, envelope)
    assert len(run.withdrawals) == 1 and run.cancelled == []
    assert "does not support cancel-queued" in run.err
    assert "not re-submitting" in run.err


def test_zero_retries_makes_one_attempt_and_reports_both_codes(
    tmp_path, monkeypatch, capsys
):
    run = _Resumed(tmp_path, monkeypatch, capsys, withdrawal=True)

    code, envelope = run.run(retries=0, resume=True)

    _assert_stopped_on_both_refusals(run, code, envelope)
    assert run.withdrawals == []


@pytest.mark.parametrize("restored", [True, False], ids=["restored", "still-full"])
def test_retry_runs_only_the_unfinished_decks_within_the_limit(
    tmp_path, monkeypatch, capsys, restored
):
    run = _Resumed(tmp_path, monkeypatch, capsys, withdrawal=True)
    run.restore_capacity = restored

    code, envelope = run.run(retries=1, resume=True)

    (entry,) = envelope["requests"]
    report, manifest = run.member(entry)
    assert entry["capacity_retries"] == 1 and manifest["attempts"] == 2
    # The finished deck is not launched again; each other deck gets one
    # replacement, only after its queued job was withdrawn.
    launched = run.launched()
    assert list(launched.values()) == ["d0", "d1", "d1", "d2", "d2"]
    assert set(run.cancelled) == {run.original["d1"], run.original["d2"]}
    for job, deck in launched.items():
        if job != run.original[deck]:
            withdrawal = run.commands.index(("cancelled", run.original[deck]))
            assert withdrawal < run.commands.index(("launch", job))
    if restored:
        assert code == 0 and entry["status"] == "pass"
        assert [unit["status"] for unit in report["units"]] == ["pass"] * 3
        assert envelope["refused_codes"] == [] and "refused_codes" not in entry
    else:
        assert code == 4 and envelope["refused_codes"] == _BOTH
        assert [unit["status"] for unit in report["units"]] == [
            "pass",
            "error",
            "error",
        ]


def test_resume_collects_original_job_that_finished_after_refusal(
    tmp_path, monkeypatch, capsys
):
    run = _Resumed(tmp_path, monkeypatch, capsys, withdrawal=True)
    finished = run.original["d1"]
    attempts = run.fleet.launcher.attempts[finished]
    run.fleet.statuses[finished] = {"state": "done", "exit_code": "0"}
    run.restore_capacity = True
    code, envelope = run.run(retries=1, resume=True)

    (entry,) = envelope["requests"]
    report, manifest = run.member(entry)
    assert code == 0 and report["passed"] == 3 and manifest["attempts"] == 2
    assert [job for job, deck in run.launched().items() if deck == "d1"] == [finished]
    assert run.fleet.launcher.attempts[finished] == attempts
    assert run.cancelled == [run.original["d2"]]
    assert finished in entry["job_ids"] and envelope["refused_codes"] == []


def test_original_job_starting_during_withdrawal_stops_replacement(
    tmp_path, monkeypatch, capsys
):
    run = _Resumed(tmp_path, monkeypatch, capsys, withdrawal=True)
    queued = {run.original["d1"], run.original["d2"]}
    cancel = run._cancel

    def finish_sibling(job):
        reply = cancel(job)
        (sibling,) = queued - {job}
        run.fleet.statuses[sibling] = {"state": "done", "exit_code": "0"}
        return reply

    monkeypatch.setattr(run, "_cancel", finish_sibling)
    code, envelope = run.run(retries=1, resume=True)

    (entry,) = envelope["requests"]
    assert code == 1 and entry["error"]["code"] == "batch_cancel_failed"
    (finished,) = queued - set(run.cancelled)
    assert finished in entry["job_ids"] and len(run.withdrawals) == 1
    assert set(run.fleet.specs) == set(run.original.values())


def test_retry_replaces_withdrawn_jobs_when_no_result_was_retained(
    tmp_path, monkeypatch, capsys
):
    run = _Resumed(tmp_path, monkeypatch, capsys, withdrawal=True)
    run.refusals["d0"] = _NO_CAPACITY
    run.restore_capacity = True
    code, envelope = run.run(retries=1, resume=True)

    (entry,) = envelope["requests"]
    report, manifest = run.member(entry)
    assert code == 0 and report["passed"] == 3 and manifest["attempts"] == 2
    assert set(run.cancelled) == set(run.original.values())
    assert len(entry["job_ids"]) == 3 and set(entry["job_ids"]).isdisjoint(
        run.cancelled
    )


def test_text_mode_names_the_codes_of_an_entry_without_an_error(capsys):
    entry = {
        "request": "a.json",
        "status": "error",
        "job_ids": [],
        "error": None,
        "refused_codes": _BOTH,
    }

    print_set_text(
        {
            "status": "error",
            "request_count": 1,
            "submitted": 0,
            "refused": 1,
            "max_in_flight": 1,
            "requests": [entry],
        }
    )

    assert (
        "a.json  [error]  refused_codes=batch_concurrency_cap,batch_no_capacity\n"
        in capsys.readouterr().out
    )
