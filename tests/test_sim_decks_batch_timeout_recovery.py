"""Issue #9412: a deck-list batch job killed at the fleet's whole-job ceiling
reports the decks that finished instead of discarding them.

``status.json`` says ``state: "timeout"``, the job command's ``>
report.json`` redirect left an empty (or no) file, and the client used to
report every deck as an unrun ``batch_job_timeout`` unit with ``duration_s:
null`` -- decks that had finished minutes earlier included. Each of those
decks did leave a completion record (``<unit>/unit.json``, written
atomically by ``run_deck_unit``) in the output tree the harness uploads, and
the client now recovers from it.

The fake fleet is ``test_sim_decks._FakeFleet``'s with one change: its
``collect`` runs the real worker for the job's decks -- so every
``unit.json`` is the one ``run_deck_unit`` writes -- then damages trees per
scenario and publishes no deck report. No test here invokes the real ``aws``
CLI, touches S3, or makes a network call.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import test_sim_decks
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools import sim_decks_recovery as rec
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from test_sim_decks import batch_deck_request, write_request
from test_sim_decks_attach_mismatch import _collected_trees, _tree
from test_sim_decks_batch_split import _install, _MultiFleet, _run, _staged_ids

_TIMED_OUT = {"state": "timeout", "exit_code": "124", "detail": "job exceeded 3600s"}
_FAILED = {"state": "failed", "exit_code": "137", "detail": "oom-killed"}
_DONE = {"state": "done", "exit_code": "0"}
_FALLBACK = "batch_job_timeout"
_BANNER = b"ngspice-46 stub banner\n"
_RAW = bytes(range(256)) + bytes(range(44))  # the stub engine's 300-byte output
_RECOVERY = rec.UNIT_RECOVERY_KEY


class _KilledFleet(_MultiFleet):
    """Jobs killed at the ceiling: ``collect`` runs the real worker for the
    job's decks, applies ``damage[unit id]`` to each produced tree, adds a
    unit tree the request does not declare, then publishes ``report`` --
    ``"missing"`` (the harness never let ``klt sim`` write one), ``"empty"``
    (the redirect created the file), ``"deck"`` (a complete one after all) or
    ``"foreign"`` (a deck report naming other decks)."""

    def __init__(self, damage=None, report="missing", status=None):
        super().__init__(dict(status or _TIMED_OUT))
        self.damage = damage or {}
        self.report = report

    def collect(self, config, job_id, local_dir, **kwargs):
        job_dir = Path(local_dir, "job")  # per job: shards collect concurrently
        job_dir.mkdir(parents=True, exist_ok=True)
        worker = None
        for item in self.specs[job_id].inputs:
            if item.local_path is not None:
                (job_dir / item.name).write_bytes(Path(item.local_path).read_bytes())
            else:
                worker = json.loads(item.content)
                (job_dir / item.name).write_text(item.content, encoding="utf-8")
        artifacts = Path(local_dir) / sb.BATCH_ARTIFACTS_DIRNAME
        report = sd.run_deck_request(
            worker,
            request_dir=str(job_dir),
            backend="local",
            artifacts_dir=str(artifacts),
        )
        for deck in worker["decks"]:
            for damage in self.damage.get(deck["id"], ()):
                damage(artifacts / deck["id"])
        _collected_trees(artifacts, ["stray"])
        path = Path(local_dir) / sb.BATCH_REPORT_FILENAME
        if self.report == "empty":
            path.write_bytes(b"")
        elif self.report == "deck":
            path.write_text(json.dumps(report), encoding="utf-8")
        elif self.report == "foreign":
            others = [{**u, "id": f"other_{u['id']}"} for u in report["units"]]
            path.write_text(json.dumps({**report, "units": others}), encoding="utf-8")


def _request(tmp_path: Path, ids=("done", "boom", "cut")) -> dict:
    """Decks ``done`` (exit 0, one output), ``boom`` (engine exit 3 after
    writing its output) and ``cut`` (cut off before its record), in that
    order; ``slow`` runs past its own ``timeout_s`` and any other id is a
    second passing deck."""
    request = batch_deck_request(tmp_path)
    (tmp_path / "fine.spice").write_text(
        "* stub-output: out/measure.raw 300\n", encoding="utf-8"
    )
    (tmp_path / "boom.spice").write_text(
        "* stub-output: out/measure.raw 300\n* stub-exit: 3\n"
        "* stub-emit-stderr-text: boom\\n\n",
        encoding="utf-8",
    )
    (tmp_path / "slow.spice").write_text("* stub-sleep: 30\n", encoding="utf-8")
    decks = {
        "done": ("fine.spice", 30),
        "boom": ("boom.spice", 30),
        "cut": ("fine.spice", 30),
        "slow": ("slow.spice", 0.3),
    }
    request["decks"] = [
        {
            "id": unit_id,
            "deck": decks.get(unit_id, ("fine.spice", 30))[0],
            "outputs": ["out/measure.raw"],
            "timeout_s": decks.get(unit_id, ("fine.spice", 30))[1],
        }
        for unit_id in ids
    ]
    return request


def _drop(name: str):
    def damage(unit_dir: Path):
        (unit_dir / name).unlink()

    return damage


def _rewrite(edit):
    """Damage that re-writes ``unit.json`` after ``edit(record)``."""

    def damage(unit_dir: Path):
        path = unit_dir / "unit.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        edit(record)
        path.write_text(json.dumps(record), encoding="utf-8")

    return damage


def _cut_off(unit_dir: Path):
    """The tree of a unit the kill caught mid-run: no record, a partial
    stream, no output."""
    (unit_dir / "unit.json").unlink()
    (unit_dir / "out" / "measure.raw").unlink()
    (unit_dir / "stdout.bin").write_bytes(b"ngspice-46 stu")


_BAD_EVIDENCE = {
    "no-record": _drop("unit.json"),
    "truncated-record": lambda d: (d / "unit.json").write_text("{"),
    "not-an-object": lambda d: (d / "unit.json").write_text("[]"),
    "unsupported-version": _rewrite(lambda r: r.update(record_version=99)),
    "other-unit": _rewrite(lambda r: r["result"].update(id="boom")),
    "unknown-status": _rewrite(lambda r: r["result"].update(status="finished")),
    "hash-table-drift": _rewrite(lambda r: r["output_sha256"].pop("out/measure.raw")),
    "partition-drift": _rewrite(
        lambda r: r["result"].update(missing_outputs=["out/measure.raw"])
    ),
    "missing-stream": _drop("stderr.bin"),
    "edited-stream": lambda d: (d / "stdout.bin").write_bytes(b"edited"),
    "missing-output": _drop("out/measure.raw"),
    "corrupt-output": lambda d: (d / "out" / "measure.raw").write_bytes(b"0" * 300),
}


def _recovered(report: dict, unit: dict, outdir: Path) -> None:
    """The entry is the uploaded record's result, verbatim, and its paths
    resolve to the collected files under ``outdir``."""
    recorded = json.loads((outdir / unit["id"] / "unit.json").read_text())["result"]
    assert unit == recorded
    assert isinstance(unit["duration_s"], float) and unit["duration_s"] >= 0
    assert (outdir / unit["stdout"]).is_file() and (outdir / unit["stderr"]).is_file()
    assert all((outdir / unit["id"] / name).is_file() for name in unit["outputs"])


def test_blocking_run_reports_finished_decks_from_their_records(tmp_path, monkeypatch):
    """The issue's shape: three decks, one killed job. The decks that wrote
    a record keep their verdict, duration and streams; the cut-off deck and
    nothing else takes the ``batch_job_timeout`` fallback."""
    _install(monkeypatch, _KilledFleet({"cut": [_cut_off]}))
    outdir = tmp_path / "out"
    _collected_trees(outdir, ["done", "boom", "cut"])  # an earlier run's trees
    report = _run(tmp_path, _request(tmp_path))

    assert [u["id"] for u in report["units"]] == ["done", "boom", "cut"]
    assert (report["status"], report["unit_count"]) == ("error", 3)
    assert (report["passed"], report["errored"], report["timed_out"]) == (1, 2, 0)
    remote = report["environment"]["remote"]
    assert (remote["state"], remote["exit_code"]) == ("timeout", "124")
    assert remote["client_collected_at"] is None
    assert "job_ceiling" in remote
    recovery = remote[_RECOVERY]
    assert recovery["code"] == _FALLBACK
    assert (recovery["recovered_ids"], recovery["unrecovered_ids"]) == (
        ["done", "boom"],
        ["cut"],
    )
    assert (
        "2 of 3 unit(s) are reported from the completion records"
        in (recovery["message"])
    )
    done, boom, cut = report["units"]
    assert (done["status"], done["exit_code"], done["diagnostics"]) == ("pass", 0, [])
    assert (boom["status"], boom["exit_code"]) == ("error", 3)
    assert boom["diagnostics"]
    assert "boom" in (outdir / boom["stderr"]).read_bytes().decode()
    for unit in (done, boom):
        _recovered(report, unit, outdir)
    assert (outdir / done["stdout"]).read_bytes() == _BANNER
    assert (outdir / "done" / "out" / "measure.raw").read_bytes() == _RAW
    assert (cut["status"], cut["duration_s"]) == ("error", None)
    assert cut["diagnostics"][0]["code"] == _FALLBACK
    message = cut["diagnostics"][0]["message"]
    assert "finished 'timeout' (job exceeded 3600s; job command exited 124)" in message
    # The cut-off deck keeps the fallback verdict over its cut transcript,
    # flagged partial and named in the diagnostic; nothing else is installed.
    assert (cut["stdout_partial"], cut["stderr_partial"]) == (True, True)
    assert "output: stdout.bin, stderr.bin -- completion was not verified" in message
    assert (outdir / cut["stdout"]).read_bytes() == b"ngspice-46 stu"
    assert _tree(outdir / "cut") == {"stdout.bin": b"ngspice-46 stu", "stderr.bin": b""}
    assert not (outdir / "stray").exists()


@pytest.mark.parametrize("report", ["missing", "empty"])
def test_a_missing_or_an_empty_report_file_recovers_the_same(
    tmp_path, monkeypatch, report
):
    fleet = _KilledFleet(report=report)
    _install(monkeypatch, fleet)
    units = _run(tmp_path, _request(tmp_path))["units"]
    assert [u["status"] for u in units] == ["pass", "error", "pass"]


def _verdicts(units: list[dict]) -> list[tuple]:
    """What a collection reports per deck, without what is each job's own:
    the measured duration and the job id a fallback message names."""
    return [
        (
            unit["id"],
            unit["status"],
            unit["exit_code"],
            unit["outputs"],
            [diagnostic["code"] for diagnostic in unit["diagnostics"]],
        )
        for unit in units
    ]


def _recovery_of(report: dict) -> dict:
    """The recovery record without its message, which names the job."""
    recovery = report["environment"]["remote"][_RECOVERY]
    return {key: value for key, value in recovery.items() if key != "message"}


def test_attach_recovers_the_same_evidence_as_a_blocking_run(tmp_path, monkeypatch):
    fleet = _KilledFleet({"cut": [_cut_off]})
    calls = test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    request = _request(tmp_path)
    blocking = _run(tmp_path, request)
    submitted = _run(tmp_path, request, submit_only=True)
    calls.clear()

    attached = _run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert _verdicts(attached["units"]) == _verdicts(blocking["units"])
    assert _recovery_of(attached) == _recovery_of(blocking)
    assert attached["environment"]["remote"]["state"] == "timeout"
    assert "job_ceiling" in blocking["environment"]["remote"]
    assert "job_ceiling" not in attached["environment"]["remote"]


@pytest.mark.parametrize(
    ("ids", "statuses", "counts"),
    [
        ("done boom", ["pass", "error"], (1, 1, 0)),
        ("done second", ["pass", "pass"], (2, 0, 0)),
        ("done slow", ["pass", "timeout"], (1, 0, 1)),
    ],
)
def test_every_valid_record_still_leaves_the_job_failure_the_outcome(
    tmp_path, monkeypatch, ids, statuses, counts
):
    """The job missed final report publication: every deck verifies, yet the
    report is a failure -- ``status``, the exit code and ``remote.state``
    all say the job was killed. A deck's own unit timeout is a recorded
    verdict too: it is reported as ``timeout`` with the time it was given."""
    fleet = _KilledFleet()
    _install(monkeypatch, fleet)
    request = _request(tmp_path, ids.split())
    report = _run(tmp_path, request)
    assert [u["status"] for u in report["units"]] == statuses
    assert (report["passed"], report["errored"], report["timed_out"]) == counts
    assert report["status"] == "error"
    remote = report["environment"]["remote"]
    assert remote["state"] == "timeout"
    assert remote[_RECOVERY]["unrecovered_ids"] == []
    assert (
        "the job's failure is still the run's outcome" in remote[_RECOVERY]["message"]
    )
    slow = report["units"][-1]
    if slow["status"] == "timeout":
        assert slow["timed_out"] and slow["exit_code"] is None
        assert 0.3 <= slow["duration_s"] < 5
        assert [d["code"] for d in slow["diagnostics"]] == ["timeout"]
        assert slow["missing_outputs"] == ["out/measure.raw"]
    path = write_request(tmp_path, request)
    argv = ["sim", str(path), "--backend", "batch", "--format", "json"]
    assert main(argv) == 4


@pytest.mark.parametrize("damage", _BAD_EVIDENCE.values(), ids=_BAD_EVIDENCE.keys())
def test_a_unit_without_valid_evidence_falls_back_on_its_own(
    tmp_path, monkeypatch, damage
):
    """Each kind of bad evidence costs only its own unit: the deck beside it
    is still recovered, and nothing of the damaged tree is installed as a
    result -- only its streams come back, flagged partial."""
    fleet = _KilledFleet({"done": [damage], "cut": [_cut_off]})
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path))
    done, boom, _cut = report["units"]
    assert (done["status"], done["duration_s"]) == ("error", None)
    assert done["diagnostics"][0]["code"] == _FALLBACK
    installed = tmp_path / "out" / "done"
    assert {p.name for p in installed.iterdir()} <= {"stdout.bin", "stderr.bin"}
    assert done["stdout_partial"]
    assert (boom["status"], boom["exit_code"]) == ("error", 3)
    assert isinstance(boom["duration_s"], float)
    recovery = report["environment"]["remote"][_RECOVERY]
    assert (recovery["recovered_ids"], recovery["unrecovered_ids"]) == (
        ["boom"],
        ["done", "cut"],
    )


def test_an_older_runner_without_records_keeps_the_all_units_fallback(
    tmp_path, monkeypatch
):
    """No record to report from: every unit a ``batch_job_timeout`` with no
    duration, its transcript beside it flagged partial -- the verdict such a
    job always produced, now with the evidence the upload held."""
    no_records = {unit_id: [_drop("unit.json")] for unit_id in ("done", "boom", "cut")}
    fleet = _KilledFleet(no_records)
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path))
    assert (report["status"], report["passed"], report["errored"]) == ("error", 0, 3)
    remote = report["environment"]["remote"]
    assert remote["state"] == "timeout" and remote[_RECOVERY]["recovered_ids"] == []
    for unit in report["units"]:
        assert unit["duration_s"] is None
        assert unit["diagnostics"][0]["code"] == _FALLBACK
        assert (unit["stdout_partial"], unit["stderr_partial"]) == (True, True)


def test_a_failed_job_is_not_recovered_from_unit_records(tmp_path, monkeypatch):
    """Recovery from records is the ceiling kill's: a job that failed keeps
    the ``batch_job_failed`` verdict on every deck even where unit records
    came back -- their streams may be flagged partial, never a verdict."""
    fleet = _KilledFleet(status=_FAILED)
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path))
    assert report["errored"] == 3
    assert report["environment"]["remote"][_RECOVERY]["recovered_ids"] == []
    assert {u["diagnostics"][0]["code"] for u in report["units"]} == {
        "batch_job_failed"
    }


def test_a_collected_deck_report_still_takes_precedence(tmp_path, monkeypatch):
    """The worker did publish its report before the kill: the report is used
    as is (it says ``pass``), with no recovery record beside it."""
    fleet = _KilledFleet(report="deck")
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path, ["done", "second"]))
    remote = report["environment"]["remote"]
    assert report["status"] == "pass"
    assert remote["state"] == "timeout" and _RECOVERY not in remote
    assert isinstance(report["environment"]["max_workers"], int)


def test_a_poll_that_expires_before_the_terminal_state_collects_nothing(
    tmp_path, monkeypatch
):
    fleet = _KilledFleet()
    _install(monkeypatch, fleet)
    collected = []
    monkeypatch.setattr(sb, "collect_outputs", lambda *a, **k: collected.append(a))

    def expired(config, job_id, **kwargs):
        raise sb.BatchPollTimeout("no terminal state", last_state="running")

    monkeypatch.setattr(sb, "poll_status", expired)
    report = _run(tmp_path, _request(tmp_path))
    assert collected == []
    assert {u["diagnostics"][0]["code"] for u in report["units"]} == {
        "batch_poll_timeout"
    }


def test_terminal_shards_recover_like_a_single_job(tmp_path, monkeypatch):
    fleet = _KilledFleet({"cut": [_cut_off]})
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    blocking = _run(tmp_path, request, max_units_per_job=1)
    assert len(fleet.specs) == 3
    remote = blocking["environment"]["remote"]
    assert remote["split"] and [s["state"] for s in remote["shards"]] == ["failed"] * 3
    assert [u["status"] for u in blocking["units"]] == ["pass", "error", "error"]
    cut_streams = {"cut": ["stdout.bin", "stderr.bin"]}
    assert remote["shards"][0][_RECOVERY]["recovered_ids"] == ["done"]
    assert remote["shards"][2][_RECOVERY]["partial_streams"] == cut_streams

    shard_map = str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    attached = _run(tmp_path, request, attach_job_id=shard_map, max_units_per_job=1)

    assert _verdicts(attached["units"]) == _verdicts(blocking["units"])
    attached_shards = attached["environment"]["remote"]["shards"]
    assert [s["state"] for s in attached_shards] == ["failed"] * 3
    assert attached_shards[0][_RECOVERY]["recovered_ids"] == ["done"]
    assert attached_shards[2][_RECOVERY]["partial_streams"] == cut_streams


def test_a_merged_run_stays_failed_when_a_recovered_shard_shows_no_error(
    tmp_path, monkeypatch
):
    """Two shards, each killed after its only deck verified: the merged
    report has two passing units and is still ``error``."""
    fleet = _KilledFleet()
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path, ["done", "second"]), max_units_per_job=1)
    assert [u["status"] for u in report["units"]] == ["pass", "pass"]
    assert (report["passed"], report["status"]) == (2, "error")
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["failed", "failed"]
    assert all(_RECOVERY in shard for shard in shards)


@pytest.mark.parametrize("refusal", ["before-the-poll", "in-the-report"])
def test_an_attach_mismatch_leaves_the_callers_unit_trees_alone(
    tmp_path, monkeypatch, refusal
):
    """Recovery never gets ahead of the attach checks: a job submitted from
    another deck list is refused before it is polled, and a downloaded
    report naming other decks is refused after -- both with every unit tree
    under ``-o`` exactly as it was, although valid unit records came back."""
    foreign = refusal == "in-the-report"
    fleet = _KilledFleet(report="foreign" if foreign else "missing")
    calls = test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    request = _request(tmp_path)
    submitted = _run(tmp_path, request, submit_only=True)
    calls.clear()
    # The job was submitted from `request`: one more declared deck is caught
    # by the submitted request, the foreign report by the downloaded one.
    declared = (
        request if foreign else _request(tmp_path, ["done", "boom", "cut", "extra"])
    )
    outdir = tmp_path / "out"
    _collected_trees(outdir, ["done", "boom", "cut"])
    before = _tree(outdir)

    with pytest.raises(SimError) as err:
        _run(tmp_path, declared, attach_job_id=submitted["job_id"])

    assert err.value.code == "attach_request_mismatch"
    assert calls == (["poll", "collect"] if foreign else [])
    assert _tree(outdir) == before


def test_resume_after_a_recovered_timeout_reruns_only_what_has_no_pass_record(
    tmp_path, monkeypatch
):
    """The installed record is the resume key: a later ``--resume`` skips the
    recovered passing deck, and re-runs the engine error and the cut-off
    deck, whose records are not a pass."""
    fleet = _KilledFleet({"cut": [_cut_off]})
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    _run(tmp_path, request)
    finished = _MultiFleet(dict(_DONE))
    _install(monkeypatch, finished)
    report = _run(tmp_path, request, resume=True)
    assert [_staged_ids(spec) for spec in finished.specs.values()] == [["boom", "cut"]]
    assert [u["resumed"] for u in report["units"]] == [True, False, False]


def test_a_resumed_run_keeps_the_recovered_jobs_failure_as_its_status(
    tmp_path, monkeypatch
):
    """``--resume`` folds the job's report into the whole request and
    recounts: a job killed after every deck it held verified is still that
    run's failure, not a pass the recount derives from the decks alone."""
    fleet = _KilledFleet()
    _install(monkeypatch, fleet)
    report = _run(tmp_path, _request(tmp_path, ["done", "second"]), resume=True)
    assert [u["resumed"] for u in report["units"]] == [False, False]
    assert report["passed"] == 2 and report["status"] == "error"
    assert report["environment"]["remote"]["state"] == "timeout"
    assert report["environment"]["resume"]["resumed_units"] == 0
