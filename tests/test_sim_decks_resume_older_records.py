"""``--resume`` of a ``batch`` deck list from the records of a klt that wrote no
digest per deck (issue #10669): a deck edited since the submit never gets the
result of the old file. The fake fleet runs the files as uploaded, because a
fake that reads them at collect time picks up the edit and hides the defect.
No cloud call is made."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import cli, sim, sim_decks, sim_decks_collect, sim_decks_inputs
from klayout_tools import sim_batch as sb
from test_sim_decks import write_request
from test_sim_decks_resume_running_job import (
    IDS,
    _deck_digests,
    _map,
    _request,
    _run,
    _statuses,
    install_fleet,
)


@pytest.fixture
def fleet(monkeypatch, tmp_path_factory):
    return install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))


def _drop_digests(path: Path) -> None:
    """Rewrite the run's records as a klt from before the digests left them."""
    out = path.parent / "out"
    for record in (out / sb.BATCH_RECEIPT_FILENAME, _map(path)):
        if record.is_file():
            document = json.loads(record.read_text())
            for entry in (document, *document.get("shards", ())):
                entry.pop("deck_inputs", None)
            record.write_text(json.dumps(document))


@pytest.mark.parametrize("attach", [False, True], ids=["resume", "attach"])
def test_a_terminal_collection_error_preserves_a_job_when_it_replaces_its_report(
    tmp_path, fleet, monkeypatch, capsys, attach
):
    request = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    first = _run(request, resume=False)
    (job_id,) = fleet.launched
    assert fleet.new_jobs() == [IDS]

    # Older blocking runs left just the report. Resume still uses its job ID.
    outdir = tmp_path / "out"
    report = outdir / "report.json"
    report.write_text(json.dumps(first))
    (outdir / sb.BATCH_RECEIPT_FILENAME).unlink()
    capsys.readouterr()

    def refuse_collection(*args, **kwargs):
        raise sb.BatchError(
            "cannot collect the deck report", code="batch_collect_failed"
        )

    argv = ["sim", str(request), "-o", str(outdir), "--format", "json"]
    collection = ["--attach", job_id] if attach else ["--resume"]
    with monkeypatch.context() as transport:
        transport.setattr(sim_decks_collect, "collect", refuse_collection)
        assert cli.main([*argv, *collection]) == 1
    stderr = capsys.readouterr().err
    assert report.read_text() == stderr[stderr.index("{\n") :]
    assert json.loads(report.read_text())["error"]["code"] == "batch_collect_failed"
    assert fleet.new_jobs() == []

    fleet.decks = {}
    assert cli.main([*argv, "--resume"]) == 0
    completed = json.loads(capsys.readouterr().out)
    assert completed["environment"]["remote"]["job_id"] == job_id
    assert fleet.new_jobs() == []


def test_batch_digest_ignores_the_clients_copy_of_a_worker_file(tmp_path, monkeypatch):
    path = _request(tmp_path)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    model = tmp_path / "x.lib"
    model.write_text(".lib tt\n.endl tt\n")
    (tmp_path / "d0.spice").write_text("* d0\n.lib $PDK_ROOT/x.lib tt\n")
    request = json.loads(path.read_text())
    # As the batch client plans: it pins no `$PDK_ROOT` of its own (#11826).
    units = sim_decks.plan_deck_units(
        request, request_dir=str(tmp_path), allow_worker_form=False
    )
    assert units[0]["host_resolved_paths"] == [str(model)]
    submitted = sim_decks_inputs.input_digests(request, units, str(tmp_path))
    model.write_text(".lib tt\n* changed\n.endl tt\n")
    assert sim_decks_inputs.input_digests(request, units, str(tmp_path)) == submitted


@pytest.mark.parametrize("submit_only", [False, True], ids=["waited", "submit-only"])
@pytest.mark.parametrize("ended", [True, False], ids=["ended", "running"])
@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}], ids=["one", "two"])
def test_an_edited_deck_never_gets_the_old_result_from_a_record_without_digests(
    tmp_path, fleet, capsys, batch, ended, submit_only
):
    """``request_sha256`` covers the request, not the deck files, so it still
    matches after an edit. The uploaded inputs tell the decks apart."""
    path = _request(tmp_path, **batch)
    fleet.decks = {"d2": "running"}
    _run(path, resume=False, submit_only=submit_only)
    fleet.new_jobs()
    _drop_digests(path)
    (tmp_path / "d3.spice").write_text("* d3, edited\n")
    if ended:
        fleet.decks = {}
    capsys.readouterr()

    report = _run(path)
    assert fleet.new_jobs() == [["d3"]]
    assert "1 unfinished deck(s) differ from the inputs of" in capsys.readouterr().err
    units = {unit["id"]: unit for unit in report["units"]}
    assert units["d3"]["status"] == "pass"
    assert units["d3"]["deck_sha256"] == _deck_digests(path)[3]
    assert units["d2"]["status"] == ("pass" if ended else "error")

    # The records now hold the digests, so the old job is still told apart.
    fleet.decks = {}
    report = _run(path)
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert [u["deck_sha256"] for u in report["units"]] == _deck_digests(path)
    assert fleet.new_jobs() == []


@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}], ids=["one", "two"])
@pytest.mark.parametrize("ended", [True, False], ids=["ended", "running"])
@pytest.mark.parametrize(
    ("deck", "options"),
    [
        ({}, {}),
        ({"timeout_s": 30}, {}),
        ({}, {"timeout_s": 30}),
        ({}, {"timeout_s": 30.5}),
    ],
    ids=["default", "deck", "options", "fraction"],
)
def test_unedited_decks_stay_with_their_job_whatever_sets_the_timeout(
    tmp_path, fleet, capsys, deck, options, ended, batch
):
    """The default timeout is an integer here and a float in the request the
    job uploaded. That difference once submitted every deck again. The
    fractional value keeps the headroom of the integer ones, because the fake
    fleet runs the stub under it: half a second timed the decks out on a
    loaded host (issue #11636)."""
    path = _request(tmp_path, **batch)
    request = json.loads(path.read_text())
    request["decks"] = [{**entry, **deck} for entry in request["decks"]]
    request["options"] = {**request.get("options", {}), **options}
    write_request(tmp_path, request)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    _drop_digests(path)
    if ended:
        fleet.decks = {}
    capsys.readouterr()

    report = _run(path)
    assert fleet.new_jobs() == []
    assert "differ from the inputs of" not in capsys.readouterr().err
    assert _statuses(report) == dict.fromkeys(IDS, "pass" if ended else "error")


@pytest.mark.parametrize("name", ["d3.inc", "d3.dat", None])
def test_an_edited_include_or_input_counts_as_an_edited_deck(tmp_path, fleet, name):
    path = _request(tmp_path)
    (tmp_path / "d3.inc").write_text("* models\n")
    (tmp_path / "d3.dat").write_text("1\n")
    (tmp_path / "d3.spice").write_text("* d3\n.include d3.inc\n")
    request = json.loads(path.read_text())
    request["decks"][3]["inputs"] = ["d3.dat"]
    write_request(tmp_path, request)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    _drop_digests(path)
    fleet.decks = {}
    if name is not None:
        (tmp_path / name).write_text("* edited\n")
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == ([["d3"]] if name else [])


@pytest.mark.parametrize("lost", ["request.json", "deck"])
def test_a_job_whose_uploaded_inputs_are_incomplete_holds_its_decks_until_it_ends(
    tmp_path, fleet, capsys, lost
):
    """Without a digest in the record or the inputs to compute it from, nothing
    shows that the job runs the current files. It may still be running them,
    so they are submitted only once it has ended."""
    path = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    (first,) = fleet.launched
    fleet.new_jobs()
    _drop_digests(path)
    spec = fleet.specs[first]
    kept = [item for item in spec.inputs if item.name != "request.json"]
    if lost == "deck":
        kept = [item for item in spec.inputs if item.label != "deck d3"]
    assert len(kept) == len(spec.inputs) - 1
    whole, fleet.specs[first] = spec, replace(spec, inputs=tuple(kept))
    fleet.jobs[first] = "running"
    capsys.readouterr()
    with pytest.raises(sim.SimError, match=rf"{first} may still return 4 .*--cancel"):
        _run(path)
    err = capsys.readouterr().err
    assert f"the uploaded inputs of batch job {first} are incomplete" in err
    assert fleet.new_jobs() == []
    fleet.jobs[first] = "done"  # ended
    _run(path)
    fleet.specs[first] = whole
    assert fleet.new_jobs() == [IDS]


def test_nothing_is_submitted_when_the_uploaded_inputs_cannot_be_read(
    tmp_path, fleet, monkeypatch
):
    path = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    (first,) = fleet.launched
    fleet.new_jobs()
    _drop_digests(path)
    answer = sb._run_subprocess

    def denied(argv, timeout_s):
        if "--recursive" in argv:
            return fake_completed(returncode=1, stderr="AccessDenied")
        return answer(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", denied)
    with pytest.raises(sim.SimError, match=rf"{first} may still return 4 .*submitted"):
        _run(path)
    assert fleet.new_jobs() == []


def test_a_failure_already_collected_from_an_older_map_is_submitted(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=2)
    fleet.decks = {"d3": "failed"}
    _run(path, resume=False)
    fleet.new_jobs()
    _drop_digests(path)
    _run(path)
    assert fleet.new_jobs() == [IDS[2:]]
