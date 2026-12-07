"""``klt sim --batch-set --retry-interrupted`` (issue #9310): a member whose
Spot instance the fleet reclaimed mid-run -- its units come back
``batch_job_interrupted`` once the client has waited out
``batch.interrupted_grace_s`` -- is resumed on its own, bounded, instead of
ending the set with a terminal error that forced a whole-set re-run. No real
fleet: ``run`` is a fake answering from a scripted outcome per call. The
real ``run_sim`` resume over a fake fleet is exercised by
``tests/test_sim_set_interrupted_retry_fleet.py``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from klayout_tools import sim, sim_set
from klayout_tools.sim_batch_contract import BATCH_JOB_INTERRUPTED_CODE

SET_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "sim-set-report.schema.json"
)


def _write_set(tmp_path: Path, count: int) -> list[str]:
    paths = []
    for i in range(count):
        path = tmp_path / f"req{i}.request.json"
        path.write_text("{}")
        paths.append(str(path))
    return paths


def _report(
    code: str | None = None, job_id: str = "klt-sim-x", rows: str = "units"
) -> dict[str, Any]:
    """A member report: ``pass``, or every unit ``error`` with one ``code``
    diagnostic the way an unrun-unit report carries it. A corner report
    lists its units under ``corners``, a deck or command report under
    ``units``."""
    unit: dict[str, Any] = {"id": "u0", "diagnostics": []}
    if code:
        unit["status"] = "error"
        unit["diagnostics"].append({"code": code, "message": f"job {job_id}: {code}"})
    else:
        unit["status"] = "pass"
    return {
        "status": "error" if code else "pass",
        rows: [unit],
        "environment": {"remote": {"job_id": job_id, "state": code or "done"}},
    }


def _interrupted(job_id: str = "klt-sim-old") -> dict[str, Any]:
    return _report(BATCH_JOB_INTERRUPTED_CODE, job_id)


def _scripted(scripts: dict[str, list[Any]], calls: list[dict[str, Any]]):
    """A fake ``run``: each request answers from its own list of outcomes in
    order, repeating the last one; an exception outcome is raised."""

    def run(path, **kwargs):
        calls.append({"path": path, **kwargs})
        outcomes = scripts[path]
        outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return run


def _set(**kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("sleep", lambda seconds: None)
    return sim_set.run_sim_set(**kwargs)


def test_interrupted_member_is_resumed_on_its_own_until_it_finishes(tmp_path, capsys):
    paths = _write_set(tmp_path, 2)
    out = tmp_path / "out"
    calls: list[dict[str, Any]] = []
    sleeps: list[float] = []
    run = _scripted(
        {
            paths[0]: [_interrupted(), _report(job_id="klt-sim-new")],
            paths[1]: [_report()],
        },
        calls,
    )

    report = _set(
        request_paths=paths,
        outdir=str(out),
        run=run,
        retry_interrupted=2,
        sleep=sleeps.append,
    )

    first = [c for c in calls if c["path"] == paths[0]]
    assert len(first) == 2
    assert "resume" not in first[0]  # a fresh member runs as today
    assert first[1]["resume"] is True  # the retry is the member's own --resume
    assert first[1]["backend"] == "batch"
    assert first[1]["artifacts_dir"] == first[0]["artifacts_dir"] == str(out / "req0")
    assert "attach_job_id" not in first[1] and "collect_partial" not in first[1]
    assert sleeps == [5.0]
    assert [c["path"] for c in calls].count(paths[1]) == 1  # the sibling is untouched
    assert report["status"] == "pass"
    entry, sibling = report["requests"]
    assert entry["status"] == "pass" and entry["error"] is None
    assert entry["job_id"] == "klt-sim-new"
    assert entry["interrupted_retries"] == 1
    assert "interrupted_retries" not in sibling
    assert json.loads(Path(entry["report"]).read_text())["status"] == "pass"
    manifest = json.loads((out / "set-manifest.json").read_text())["requests"]
    assert [m["attempts"] for m in manifest] == [2, 1]
    # The resume is announced on stderr; stdout still carries only the report.
    assert capsys.readouterr().err.splitlines() == [
        f"klt sim: {paths[0]}: job interrupted (Spot reclaimed); resuming member "
        "(retry 1 of 2) in 5s"
    ]
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))


@pytest.mark.parametrize("rows", ["corners", "units"])
def test_the_diagnostic_is_read_from_either_report_form(tmp_path, rows):
    """A corner sweep -- the reported scenario -- lists its units under
    ``corners[]``; a deck or command request under ``units[]``. The retry
    looks for ``batch_job_interrupted`` in both."""
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    run = _scripted(
        {paths[0]: [_report(BATCH_JOB_INTERRUPTED_CODE, rows=rows), _report()]},
        calls,
    )

    report = _set(request_paths=paths, run=run, retry_interrupted=1)

    assert len(calls) == 2 and calls[1]["resume"] is True
    assert report["status"] == "pass"
    assert report["requests"][0]["interrupted_retries"] == 1


def test_off_by_default_makes_one_call_and_the_envelope_is_unchanged(tmp_path):
    paths = _write_set(tmp_path, 1)
    envelopes = []
    for kwargs in ({}, {"retry_interrupted": 0}):
        calls: list[dict[str, Any]] = []
        sleeps: list[float] = []
        run = _scripted({paths[0]: [_interrupted()]}, calls)
        report = _set(request_paths=paths, run=run, sleep=sleeps.append, **kwargs)
        assert len(calls) == 1 and sleeps == []
        envelopes.append(report)
    entry = envelopes[0]["requests"][0]
    assert entry["status"] == "error" and entry["exit_code"] == 4
    assert "interrupted_retries" not in entry
    assert json.dumps(envelopes[0]) == json.dumps(envelopes[1])


def test_retries_are_bounded_with_doubling_backoff(tmp_path):
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    sleeps: list[float] = []
    run = _scripted({paths[0]: [_interrupted()]}, calls)

    report = _set(
        request_paths=paths, run=run, retry_interrupted=2, sleep=sleeps.append
    )

    assert [c.get("resume") for c in calls] == [None, True, True]
    assert sleeps == [5.0, 10.0]
    entry = report["requests"][0]
    assert report["status"] == "error" and report["refused"] == 1
    assert entry["status"] == "error" and entry["exit_code"] == 4
    assert entry["interrupted_retries"] == 2
    assert entry["error"] is None  # reported through its own report, as today
    # Still resumable: the member's last interrupted report is what is on disk.
    on_disk = json.loads(Path(entry["report"]).read_text())
    assert on_disk["units"][0]["diagnostics"][0]["code"] == BATCH_JOB_INTERRUPTED_CODE
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))


@pytest.mark.parametrize(
    "code", ["batch_poll_timeout", "batch_job_failed", "lost_shard"]
)
def test_no_other_error_code_is_retried(tmp_path, code):
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    sleeps: list[float] = []
    run = _scripted({paths[0]: [_report(code)]}, calls)

    report = _set(
        request_paths=paths, run=run, retry_interrupted=3, sleep=sleeps.append
    )

    assert len(calls) == 1 and sleeps == []
    assert report["requests"][0]["status"] == "error"
    assert "interrupted_retries" not in report["requests"][0]


def test_a_client_interrupt_is_not_retried_even_with_an_interrupted_unit(tmp_path):
    """Ctrl-C/SIGTERM stopped the client: the member carries ``interrupted``
    and the operator re-runs the set; the set never resumes it on its own."""
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    sleeps: list[float] = []
    stopped = _interrupted()
    stopped["environment"]["interrupted"] = True
    run = _scripted({paths[0]: [stopped]}, calls)

    report = _set(
        request_paths=paths, run=run, retry_interrupted=3, sleep=sleeps.append
    )

    assert len(calls) == 1 and sleeps == []
    entry = report["requests"][0]
    assert entry["interrupted"] is True
    assert "interrupted_retries" not in entry


def test_a_set_interrupted_entry_is_never_retried(tmp_path):
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    run = _scripted({paths[0]: [KeyboardInterrupt()]}, calls)

    report = _set(request_paths=paths, run=run, retry_interrupted=3)

    assert len(calls) == 1
    assert report["requests"][0]["error"]["code"] == sim_set.SET_INTERRUPTED_CODE
    assert "interrupted_retries" not in report["requests"][0]


def test_a_capacity_refusal_during_the_resume_keeps_resuming(tmp_path):
    """A resume that the fleet refuses for capacity goes through the ordinary
    ``--capacity-retries`` backoff and the next run is still a resume; the
    two budgets are counted separately."""
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    sleeps: list[float] = []
    run = _scripted(
        {
            paths[0]: [
                _interrupted(),
                sim.SimError("full", code="batch_no_capacity"),
                _report(),
            ]
        },
        calls,
    )

    report = _set(
        request_paths=paths,
        run=run,
        retry_interrupted=1,
        capacity_retries=1,
        sleep=sleeps.append,
    )

    assert len(calls) == 3
    assert "resume" not in calls[0]
    assert calls[1]["resume"] is True and calls[2]["resume"] is True
    assert sleeps == [5.0, 5.0]
    assert report["requests"][0]["status"] == "pass"
    assert report["requests"][0]["interrupted_retries"] == 1


def test_the_resume_drops_a_collect_partial_attach(tmp_path):
    """``--collect-partial`` attaches a member with a shard map instead of
    running it; a retry is a resume, and the two attach forms are never
    mixed."""
    paths = _write_set(tmp_path, 1)
    out = tmp_path / "out"
    shard_map = out / "req0" / "batch-shards.json"
    shard_map.parent.mkdir(parents=True)
    shard_map.write_text("{}")
    calls: list[dict[str, Any]] = []
    run = _scripted({paths[0]: [_interrupted(), _report()]}, calls)

    report = _set(
        request_paths=paths,
        outdir=str(out),
        run=run,
        retry_interrupted=1,
        collect_partial=True,
    )

    first, second = calls
    assert first["attach_job_id"] == str(shard_map)
    assert first["collect_partial"] is True
    assert second["resume"] is True
    assert "attach_job_id" not in second and "collect_partial" not in second
    assert report["requests"][0]["status"] == "pass"


def test_a_failed_resume_is_an_ordinary_error_entry(tmp_path):
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    run = _scripted(
        {
            paths[0]: [
                _interrupted(),
                sim.SimError("shard map mismatch", code="resume_fingerprint_mismatch"),
            ]
        },
        calls,
    )

    report = _set(request_paths=paths, run=run, retry_interrupted=3)

    assert len(calls) == 2
    entry = report["requests"][0]
    assert entry["status"] == "error" and entry["exit_code"] == 1
    assert entry["error"]["code"] == "resume_fingerprint_mismatch"
    assert entry["interrupted_retries"] == 1
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))


def test_the_user_resume_flag_still_reaches_every_run(tmp_path):
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    run = _scripted({paths[0]: [_interrupted(), _report()]}, calls)

    report = _set(request_paths=paths, run=run, retry_interrupted=1, resume=True)

    assert [c["resume"] for c in calls] == [True, True]
    assert report["requests"][0]["status"] == "pass"


@pytest.mark.parametrize("value", [-1, -5, True])
def test_a_negative_or_boolean_retry_interrupted_is_refused(tmp_path, value):
    with pytest.raises(sim.SimError, match="--retry-interrupted must be >= 0"):
        sim_set.run_sim_set(["a.json"], retry_interrupted=value)


def test_cli_forwards_retry_interrupted_and_refuses_it_without_a_set(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main, sim_cmd

    paths = _write_set(tmp_path, 1)
    seen: dict[str, Any] = {}

    def fake_run_set(request_paths, **kwargs):
        seen.update(kwargs)
        return {
            "schema_version": 1,
            "status": "pass",
            "request_count": 1,
            "max_in_flight": 1,
            "submitted": 0,
            "refused": 0,
            "refused_codes": [],
            "requests": [
                {
                    "index": 0,
                    "request": paths[0],
                    "status": "pass",
                    "exit_code": 0,
                    "job_id": None,
                    "job_ids": [],
                    "report": None,
                    "error": None,
                }
            ],
        }

    monkeypatch.setattr(sim_cmd, "run_sim_set", fake_run_set)

    assert (
        main(
            [
                "sim",
                "--batch-set",
                *paths,
                "--retry-interrupted",
                "3",
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert seen["retry_interrupted"] == 3
    assert main(["sim", "--batch-set", *paths, "--format", "json"]) == 0
    assert seen["retry_interrupted"] == 0
    capsys.readouterr()
    # A single request has no set to retry a member of: a usage error, not a
    # silently ignored flag.
    assert main(["sim", paths[0], "--retry-interrupted", "1", "--format", "json"]) == 2
    assert "retry-interrupted" in capsys.readouterr().err


def test_cli_text_output_names_the_retries(tmp_path, monkeypatch, capsys):
    from klayout_tools.cli import main

    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    run = _scripted({paths[0]: [_interrupted(), _report()]}, calls)
    monkeypatch.setattr(
        sim_set.run_sim_set,
        "__kwdefaults__",
        {
            **sim_set.run_sim_set.__kwdefaults__,
            "run": run,
            "sleep": lambda seconds: None,
        },
    )

    assert main(["sim", "--batch-set", *paths, "--retry-interrupted", "1"]) == 0

    assert (
        f"{paths[0]}  [pass]  job=klt-sim-x  interrupted_retries=1"
        in capsys.readouterr().out
    )


def test_the_schema_types_interrupted_retries_as_a_positive_integer():
    schema = json.loads(SET_SCHEMA_PATH.read_text())
    entry = schema["properties"]["requests"]["items"]["properties"][
        "interrupted_retries"
    ]
    assert entry["type"] == "integer" and entry["minimum"] == 1
    assert (
        "interrupted_retries"
        not in schema["properties"]["requests"]["items"]["required"]
    )


def test_a_report_without_unit_rows_runs_once(tmp_path):
    """Reading the member's report never raises: one with no ``corners`` or
    ``units`` rows is a finished member, not an error entry."""
    paths = _write_set(tmp_path, 1)
    calls: list[dict[str, Any]] = []
    run = _scripted(
        {paths[0]: [{"status": "pass", "environment": {"remote": {"job_id": "j"}}}]},
        calls,
    )

    report = _set(request_paths=paths, run=run, retry_interrupted=3)

    assert len(calls) == 1
    assert report["requests"][0]["status"] == "pass"
    assert report["requests"][0]["error"] is None
