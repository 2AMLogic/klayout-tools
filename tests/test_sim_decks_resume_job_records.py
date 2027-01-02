"""The job records ``--resume`` of a ``batch`` deck list decides from (issue
#10669): every way they can go stale, be lost or describe the wrong job costs a
second launch or a false ``pass``. No cloud call is made."""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim, sim_batch_shard_map, sim_batch_transport
from klayout_tools import sim_batch as sb
from test_sim_decks import write_request
from test_sim_decks_resume_running_job import (
    IDS,
    _codes,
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


def test_an_upgraded_map_keeps_its_running_jobs_on_every_later_resume(tmp_path, fleet):
    path = _request(tmp_path, max_units_per_job=2)
    fleet.decks = {"d0": "running", "d3": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    document = json.loads(_map(path).read_text())
    for shard in document["shards"]:  # what an older klt wrote
        del shard["deck_inputs"]
        shard["state"] = "collected"
    _map(path).write_text(json.dumps(document))

    for _ in range(3):
        _run(path)
        assert fleet.new_jobs() == []
    states = [s["state"] for s in json.loads(_map(path).read_text())["shards"]]
    assert states == ["launched", "launched"]


@pytest.mark.parametrize(
    "setting",
    [{"ngspice_init": ["set ngbehavior=ps"]}, {"threads_per_worker": 2}],
    ids=["ngspice-init", "threads"],
)
def test_a_changed_worker_setting_is_not_answered_by_the_old_job(
    tmp_path, fleet, setting
):
    path = _request(tmp_path)
    request = json.loads(path.read_text())
    request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
    write_request(tmp_path, request)
    _run(path, resume=False, submit_only=True)
    fleet.new_jobs()

    request["options"].update(setting)
    write_request(tmp_path, request)
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == [IDS]


@pytest.mark.parametrize("submit_only", [False, True], ids=["waited", "submit-only"])
@pytest.mark.parametrize("batch", [{}, {"max_units_per_job": 2}], ids=["one", "two"])
def test_the_recorded_digest_describes_the_uploaded_bytes(
    tmp_path, fleet, monkeypatch, batch, submit_only
):
    """A deck that changes while it is staged, and changes back, ran as it
    was staged: its result is not the current file's."""
    path = _request(tmp_path, **batch)
    deck = tmp_path / "d3.spice"
    original = deck.read_text()
    stage = sim_batch_transport.stage_job_inputs

    def while_edited(spec, staging):
        if all(item.label != "deck d3" for item in spec.inputs):
            return stage(spec, staging)  # another slice, staged in parallel
        deck.write_text("* d3, edited\n")
        try:
            return stage(spec, staging)
        finally:
            deck.write_text(original)

    if not submit_only:  # leave the job uncollected
        fleet.decks = {"d0": "running", "d3": "running"}
    with monkeypatch.context() as edited:
        edited.setattr(sim_batch_transport, "stage_job_inputs", while_edited)
        _run(path, resume=False, submit_only=submit_only)
    fleet.new_jobs()
    fleet.decks = {}

    report = _run(path)
    assert fleet.new_jobs() == [["d3"]]
    assert [u["deck_sha256"] for u in report["units"]] == _deck_digests(path)


@pytest.mark.parametrize(
    "edited", [["d3"], ["d0"], IDS], ids=["last", "first", "every-deck"]
)
def test_an_edited_then_restored_deck_is_found_in_its_first_job(
    tmp_path, fleet, edited
):
    path = _request(tmp_path)
    fleet.decks = dict.fromkeys(IDS, "running")
    _run(path, resume=False)
    fleet.new_jobs()
    originals = {i: (tmp_path / f"{i}.spice").read_text() for i in edited}
    for i in edited:
        (tmp_path / f"{i}.spice").write_text(f"* {i}, edited\n")
    _run(path)
    assert fleet.new_jobs() == [sorted(edited)]

    for i, text in originals.items():
        (tmp_path / f"{i}.spice").write_text(text)
    for _ in range(2):
        _run(path)
        assert fleet.new_jobs() == []


def test_attach_assembles_units_in_request_order(tmp_path, fleet):
    path = _request(tmp_path)
    fleet.decks = {"d1": "running"}
    _run(path, resume=False)
    (tmp_path / "d0.spice").write_text("* d0, edited\n")
    resumed = _run(path)
    attached = _run(path, resume=False, attach_job_id=str(_map(path)))
    for report in (resumed, attached):
        assert [unit["id"] for unit in report["units"]] == IDS


@pytest.mark.parametrize("submit_only", [False, True], ids=["waited", "submit-only"])
def test_a_job_whose_receipt_cannot_be_written_is_not_launched(
    tmp_path, fleet, monkeypatch, submit_only
):
    """Nor does the staged job strand the decks: with room again, ``--resume``
    launches exactly one job (issue #10591's regression check for #10669)."""
    path = _request(tmp_path)
    publish = sim_batch_shard_map._publish_batch_json

    def full_disk(target, document):
        if target.endswith(sb.BATCH_RECEIPT_FILENAME):
            raise OSError(28, "No space left on device")
        publish(target, document)

    with monkeypatch.context() as full:
        full.setattr(sim_batch_shard_map, "_publish_batch_json", full_disk)
        with pytest.raises(sim.SimError) as err:
            _run(path, resume=False, submit_only=submit_only)
    assert err.value.code == "batch_receipt_unwritable"
    assert fleet.new_jobs() == []

    report = _run(path)
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == [IDS]


def test_a_split_job_whose_map_cannot_be_written_is_not_launched(
    tmp_path, fleet, monkeypatch
):
    path = _request(tmp_path, max_units_per_job=2)
    publish = sim_batch_shard_map._publish_batch_json

    def full_disk(target, document):
        if any(s["state"] == "launching" for s in document.get("shards", ())):
            raise OSError(28, "No space left on device")
        publish(target, document)

    with monkeypatch.context() as full:
        full.setattr(sim_batch_shard_map, "_publish_batch_json", full_disk)
        report = _run(path, resume=False)
    assert _codes(report) == {"batch_receipt_unwritable"}
    assert fleet.new_jobs() == []
    reserved = set(fleet.specs)
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert set(fleet.launched) == reserved
    assert fleet.new_jobs() == [IDS[:2], IDS[2:]]


@pytest.mark.parametrize(
    "name", [sb.BATCH_RECEIPT_FILENAME, "batch-deck-jobs.json"], ids=["receipt", "kept"]
)
def test_an_unreadable_record_refuses_the_resume(tmp_path, fleet, name):
    path = _request(tmp_path)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    (tmp_path / "out" / name).write_text("{")
    with pytest.raises(sim.SimError, match="is unreadable") as err:
        _run(path)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert fleet.new_jobs() == []

    # Dropping --resume, as the message says, leaves records that can be read.
    _run(path, resume=False)
    assert fleet.new_jobs() == [IDS]
    _run(path)
    assert fleet.new_jobs() == []


def test_submit_only_without_an_output_directory_can_be_resumed(tmp_path, fleet):
    path = _request(tmp_path)
    sim.run_sim(str(path), backend="batch", submit_only=True)
    assert fleet.new_jobs() == [IDS]
    report = sim.run_sim(str(path), backend="batch", resume=True)
    assert _statuses(report) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []


def test_a_job_relaunched_within_the_grace_is_not_replaced(
    tmp_path, fleet, monkeypatch, capsys
):
    path = _request(tmp_path, interrupted_grace_s=0)
    _run(path, resume=False, submit_only=True)
    fleet.new_jobs()
    states = iter(["interrupted"])
    monkeypatch.setattr(fleet, "state", lambda job_id: next(states, "done"))
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == []
    assert "is still interrupted" not in capsys.readouterr().err


def test_a_replaced_job_is_not_waited_for_again(tmp_path, fleet, capsys):
    path = _request(tmp_path)
    fleet.decks = {"d0": "interrupted"}
    _run(path, resume=False)
    (first,) = fleet.launched
    fleet.new_jobs()
    fleet.jobs[first] = "interrupted"
    fleet.decks = {"d0": "failed"}
    _run(path)  # replaces the reclaimed job and reports its failure
    assert fleet.new_jobs() == [IDS]
    capsys.readouterr()
    _run(path)
    assert fleet.new_jobs() == [IDS]
    assert "is still interrupted" not in capsys.readouterr().err


def test_a_followed_job_that_is_still_running_keeps_its_slot(tmp_path, fleet):
    path = _request(tmp_path, max_concurrent_jobs=1)
    fleet.decks = {"d0": "running"}
    _run(path, resume=False)
    fleet.new_jobs()
    (tmp_path / "d3.spice").write_text("* d3, edited\n")

    report = _run(path)
    assert fleet.new_jobs() == []
    assert [u["id"] for u in report["units"]] == IDS
    (held,) = report["units"][3]["diagnostics"]
    assert held["code"] == "batch_concurrency_held"
    assert held["message"].startswith("not submitted: ")
    assert _codes(report) == {"batch_concurrency_held", "batch_poll_timeout"}

    fleet.decks = {}
    assert _statuses(_run(path)) == dict.fromkeys(IDS, "pass")
    assert fleet.new_jobs() == [["d3"]]
