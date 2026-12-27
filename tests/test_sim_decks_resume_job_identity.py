"""What ``--resume`` of a ``batch`` deck list has to establish about a recorded
job before it submits anything or reports a result (issue #10669): where the
job was submitted, whether it got an instance, that a record of it survives and
that its report answers for every deck. No cloud call is made."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from klayout_tools import cli, sim, sim_batch_async, sim_batch_shard_map
from klayout_tools import sim_batch as sb
from klayout_tools.sim_decks_jobs import EARLIER_JOBS_FILENAME
from test_sim_decks import write_request
from test_sim_decks_batch_split import _staged_ids
from test_sim_decks_resume_running_job import (
    IDS,
    _map,
    _receipt,
    _request,
    _run,
    _statuses,
    install_fleet,
)

SPLITS = pytest.mark.parametrize(
    "batch", [{}, {"max_units_per_job": 2}], ids=["one-job", "two-jobs"]
)
RECORDS = (
    sb.BATCH_RECEIPT_FILENAME,
    sb.BATCH_SHARDS_FILENAME,
    EARLIER_JOBS_FILENAME,
)


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


@SPLITS
@pytest.mark.parametrize("field", ["jobs_prefix", "bucket"])
def test_a_job_submitted_somewhere_else_is_not_replaced(
    tmp_path, fleet, monkeypatch, batch, field
):
    """Under another prefix or bucket every object of a running job is missing."""
    path = _request(tmp_path, **batch)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    original = path.read_text()
    request = json.loads(original)
    request["batch"][field] = "elsewhere"
    write_request(tmp_path, request)
    differs = "jobs_prefix" if field == "jobs_prefix" else "bucket_sha256"
    with monkeypatch.context() as moved:
        moved.setattr(sb, "job_exists", lambda config, job_id: False)
        with pytest.raises(sim.SimError, match=rf"may still return.*{differs} differ"):
            _run(path)
    assert fleet.new_jobs() == []

    path.write_text(original)
    fleet.decks = {}
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []


@SPLITS
def test_a_legacy_job_missing_from_a_new_bucket_blocks_resume(
    tmp_path, fleet, monkeypatch, batch
):
    path = _request(tmp_path, **batch)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    record = _map(path) if batch else tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME
    document = json.loads(record.read_text())
    for entry in (document, *document.get("shards", ())):
        entry.pop("location", None)
        entry.pop("bucket_sha256", None)
        entry.pop("deck_inputs", None)
    record.write_text(json.dumps(document))
    request = json.loads(path.read_text())
    request["batch"]["bucket"] = "elsewhere"
    write_request(tmp_path, request)
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id: False)
    with pytest.raises(sim.SimError, match="record does not say where"):
        _run(path)
    assert fleet.new_jobs() == []


def test_a_kept_job_record_keeps_the_location(tmp_path, fleet):
    path = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    (tmp_path / "d3.spice").write_text("* d3, edited\n")
    _run(path)
    history = json.loads((tmp_path / "out" / EARLIER_JOBS_FILENAME).read_text())
    assert [row["entry"]["location"]["jobs_prefix"] for row in history["jobs"]]


def test_a_confirmed_allocation_is_not_an_unstarted_launch(
    tmp_path, fleet, monkeypatch
):
    path = _request(tmp_path)

    def die(config, job_id, *, on_phase, **kwargs):
        on_phase("launching")
        raise KeyboardInterrupt

    with monkeypatch.context() as killed:
        killed.setattr(sb, "launch_job", die)
        with pytest.raises(KeyboardInterrupt):
            _run(path, resume=False)
    receipt_path = tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME
    receipt = _receipt(path)
    receipt["launch_started_at"] = "2026-01-01T00:00:00+00:00"
    receipt_path.write_text(json.dumps(receipt))
    job_id = receipt["job_id"]
    sim_batch_shard_map.confirm_finished_allocation(
        str(receipt_path), job_id, sharded=False
    )
    assert _receipt(path)["launch_state"] == "launching"
    fleet.jobs[job_id] = None
    monkeypatch.setattr(sim_batch_async, "_job_head", lambda c, j, r, name: None)

    _run(path)
    assert fleet.new_jobs() == []


def _run_cli_then_forget_the_receipt(path: Path, fleet) -> tuple[list[str], str]:
    """What a klt from before issue #10669 left behind: ``report.json`` alone."""
    out = path.parent / "out"
    argv = ["sim", str(path), "--backend", "batch", "-o", str(out)]
    fleet.decks = {"d3": "running"}
    assert cli.main(argv) == 4
    (first,) = fleet.launched
    fleet.new_jobs()
    (out / sb.BATCH_RECEIPT_FILENAME).unlink()
    assert [p.name for p in out.glob("*.json")] == ["report.json"]
    return [*argv, "--resume"], first


def test_a_job_named_only_by_the_report_is_followed(tmp_path, fleet, capsys):
    argv, first = _run_cli_then_forget_the_receipt(_request(tmp_path), fleet)
    capsys.readouterr()
    for _ in range(2):
        assert cli.main(argv) == 4
        assert f"batch job {first} (state: running)" in capsys.readouterr().err
    fleet.decks = {}
    assert cli.main(argv) == 0
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("why", ["not-found", "incomplete-inputs"])
def test_an_unverifiable_job_named_by_the_report_refuses(tmp_path, fleet, capsys, why):
    argv, first = _run_cli_then_forget_the_receipt(_request(tmp_path), fleet)
    if why == "not-found":
        fleet.gone.add(first)
    else:
        spec = fleet.specs[first]
        kept = tuple(item for item in spec.inputs if item.label != "deck d3")
        fleet.specs[first] = replace(spec, inputs=kept)
        fleet.jobs[first] = "running"
    capsys.readouterr()

    assert cli.main(argv) == 1
    printed = capsys.readouterr()
    assert f"--attach {first}" in printed.out + printed.err
    assert fleet.new_jobs() == []


def test_an_edited_deck_is_not_taken_from_the_job_named_by_the_report(tmp_path, fleet):
    argv, _first = _run_cli_then_forget_the_receipt(_request(tmp_path), fleet)
    (tmp_path / "d0.spice").write_text("* d0, edited\n")
    assert cli.main(argv) == 4
    assert fleet.new_jobs() == [["d0"]]


@pytest.mark.parametrize("name", [RECORDS[0], RECORDS[1], RECORDS[2]])
@pytest.mark.parametrize("submit_only", [False, True], ids=["waited", "submit-only"])
def test_a_report_never_replaces_a_job_record(tmp_path, fleet, name, submit_only):
    path = _request(tmp_path)
    if submit_only and name == sb.BATCH_SHARDS_FILENAME:
        pytest.skip("an unsplit submit-only run writes no shard map")
    with pytest.raises(sim.SimError, match=f"is {name}"):
        _run(
            path,
            resume=False,
            submit_only=submit_only,
            report_out=str(tmp_path / "out" / name),
        )
    assert fleet.new_jobs() == []


@SPLITS
@pytest.mark.parametrize("name", RECORDS)
def test_a_deck_directory_never_occupies_a_job_record(tmp_path, fleet, batch, name):
    path = _request(tmp_path, **batch)
    request = json.loads(path.read_text())
    request["decks"][3]["id"] = name
    write_request(tmp_path, request)
    with pytest.raises(sim.SimError, match="conflicts with the job record"):
        _run(path, resume=False)
    assert fleet.new_jobs() == []


@SPLITS
@pytest.mark.parametrize("fault", ["omitted", "repeated"])
def test_a_report_must_answer_once_for_every_deck(
    tmp_path, fleet, monkeypatch, batch, fault
):
    path = _request(tmp_path, **batch)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False)
    held = next(j for j in fleet.launched if "d3" in _staged_ids(fleet.specs[j]))
    fleet.new_jobs()
    fleet.decks = {}
    collect = sb.collect_outputs

    def broken(config, job_id, local_dir, **kwargs):
        collect(config, job_id, local_dir, **kwargs)
        if job_id != held:
            return
        report_path = Path(local_dir) / sb.BATCH_REPORT_FILENAME
        report = json.loads(report_path.read_text())
        last = report["units"].pop()
        report["units"] += [last, last] if fault == "repeated" else []
        report_path.write_text(json.dumps(report))

    with monkeypatch.context() as patched:
        patched.setattr(sb, "collect_outputs", broken)
        if batch:
            report = _run(path)
            assert report["status"] == "error"
            assert sorted(u["id"] for u in report["units"]) == IDS
            assert _statuses(report)["d3"] == "error"
        else:
            with pytest.raises(sim.SimError, match="exactly one result for deck.* d3"):
                _run(path)
            assert _receipt(path)["state"] is None

    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []
