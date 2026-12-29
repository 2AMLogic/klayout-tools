"""Issue #9356: a ``--resume`` that reuses a finished sharded run's completion
record re-reports it from that record alone. The report it rewrites keeps the
provenance the completing round reported -- ``environment.remote.fleet[]`` /
``job_ids`` and the run history's ``jobs[]`` -- where it used to lose the
fleet and reset ``batch-run-history.json`` to no job. Driven end to end
through ``run_sim`` / the CLI against the intercepted batch transport, with
the issue's own shape: a sharded run with one shard outstanding, resumed to
completion, then re-reported."""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim, sim_batch_complete, sim_batch_shards
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_history as history
from test_sim_batch_complete_resume import (
    _complete_run,
    _Fleet,
    _job_ids,
    _mc_request,
    _seeds,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _history(artifacts):
    return json.loads((artifacts / "batch-run-history.json").read_text())


def _completed_after_a_resume(tmp_path, monkeypatch):
    """The issue's shape: a sharded run with one shard outstanding on pass 1
    (its outputs are gone, as after a Spot reclaim past the grace), resumed
    to completion on pass 2 -- the other shards harvested, that one dispatched
    again -- which leaves the record. Returns pass 2's report with the
    transport offline, as an old run's job objects would be."""
    fleet = _Fleet(monkeypatch)
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    fleet.lose = {6}
    partial = sim.run_sim(path, artifacts_dir=str(artifacts))
    assert partial["status"] == "error" and len(fleet.uploads) == 6
    fleet.uploads.clear()
    completed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert completed["status"] == "pass"
    assert [len(u) for u in fleet.uploads] == [5]  # only the lost shard again
    fleet.uploads.clear()
    fleet.offline = True
    return fleet, path, artifacts, completed


def test_a_record_reuse_keeps_the_fleet_provenance_and_the_run_history(
    tmp_path, monkeypatch, capsys
):
    fleet, path, artifacts, completed = _completed_after_a_resume(tmp_path, monkeypatch)
    remote = completed["environment"]["remote"]
    # The lost shard's replacement is a dispatch entry: launched, not re-attached.
    assert [entry["resumed"] for entry in remote["fleet"]] == [True] * 5 + [False]
    history = _history(artifacts)
    assert history["closed"] is True and history["from_start"] is True
    assert history["observed_rounds"] == 2 and len(history["jobs"]) == 7
    record = json.loads((artifacts / sim_batch_complete.COMPLETE_FILENAME).read_text())
    assert [e["job_id"] for e in record["remote"]["fleet"]] == remote["job_ids"]
    assert len(record["history"]["jobs"]) == 7

    for _ in range(2):  # the 2nd and 3rd reuse
        again = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

        assert fleet.uploads == [] and again["status"] == "pass"
        assert again["corners"] == completed["corners"]
        assert again["environment"]["remote"] == remote
        assert _history(artifacts) == history
    assert capsys.readouterr().err.count("reused all 30 unit(s)") == 2


@pytest.mark.parametrize("legacy", ["missing", "unreadable"])
def test_a_record_reuse_restores_a_missing_or_unreadable_history(
    tmp_path, monkeypatch, legacy
):
    """The record carries the run's observations itself: a history file that
    is gone or unreadable is rewritten from it, not from nothing."""
    fleet, path, artifacts, completed = _completed_after_a_resume(tmp_path, monkeypatch)
    history = _history(artifacts)
    journal = artifacts / "batch-run-history.json"
    if legacy == "missing":
        journal.unlink()
    else:
        journal.write_text("{not json")

    again = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    assert fleet.uploads == []
    assert again["environment"]["remote"] == completed["environment"]["remote"]
    assert _history(artifacts) == history


@pytest.mark.parametrize("provenance", ["absent", "null", "malformed"])
def test_a_record_without_usable_provenance_is_reused_as_before(
    tmp_path, monkeypatch, capsys, provenance
):
    """A record written before the provenance fields (or one whose fields
    cannot be read) is reused exactly as it was: no refusal, and the report
    and history carry no provenance, as before."""
    fleet, path, artifacts, first = _complete_run(tmp_path, monkeypatch)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    document = json.loads(record.read_text())
    if provenance == "absent":
        for field in ("remote", "history"):
            document.pop(field, None)
    elif provenance == "null":
        document.update(remote=None, history=None)
    else:  # present but not what the writers store
        document.update(remote="not a mapping", history={"jobs": "no"})
    record.write_text(json.dumps(document))
    fleet.uploads.clear()
    fleet.offline = True
    assert len(_history(artifacts)["jobs"]) == 6  # the earlier run's file

    second = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    assert fleet.uploads == [] and second["status"] == first["status"]
    assert _seeds(second) == _seeds(first) and _job_ids(second) == []
    assert "reused all 30 unit(s) of a completed run" in capsys.readouterr().err
    # Nothing to carry, so as before the fix: the history starts over.
    assert _history(artifacts)["jobs"] == []


def test_a_report_written_elsewhere_is_regenerated_with_its_provenance(
    tmp_path, monkeypatch
):
    """The issue's impact: the first ``--resume`` wrote its report through
    ``--report-out`` elsewhere; the next one regenerates ``<dir>/report.json``
    from the record -- never from a report at that path."""
    from klayout_tools.cli import main

    fleet, path, artifacts, _ = _completed_after_a_resume(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    stale = json.dumps({"environment": {"remote": {}}})
    (artifacts / "report.json").write_text(stale)

    code = main(
        [
            "sim",
            path,
            "-o",
            str(artifacts),
            "--resume",
            "--format",
            "json",
            "--report-out",
            str(elsewhere / "report.json"),
        ]
    )

    assert code == 0
    kept = json.loads((elsewhere / "report.json").read_text())
    assert len(kept["environment"]["remote"]["job_ids"]) == 6
    assert (artifacts / "report.json").read_text() == stale
    code = main(["sim", path, "-o", str(artifacts), "--resume", "--format", "json"])

    assert code == 0
    regenerated = json.loads((artifacts / "report.json").read_text())
    assert regenerated["environment"]["remote"] == kept["environment"]["remote"]
    assert len(regenerated["environment"]["remote"]["job_ids"]) == 6


def test_a_record_reuse_is_no_round_and_an_open_history_still_outranks_it(tmp_path):
    """``begin`` with a record: the record's observations are the run's and
    the invocation counts as no round; a history file that is still open
    (a reuse interrupted after ``begin``) is read as before, ahead of it;
    a record with nothing usable starts the history over, as pre-#9356."""
    request = {}
    digest = sim_batch_shards.receipt_request_sha256(request)
    carried = {
        "declared_hosts": 3,
        "from_start": True,
        "observed_rounds": 4,
        "jobs": [{"job_id": "j1", "launched": True}],
    }

    def begin(directory, record):
        return history.begin(
            str(tmp_path / directory),
            "fp",
            request,
            2,
            True,
            True,
            None,
            record,
            offline_replay=True,
        )

    reused = begin("record", carried)
    assert reused.rounds == 4 and reused.from_start and reused.declared_hosts == 3
    assert set(reused.jobs) == {"j1"}
    assert begin("none", {"jobs": "no"}).rounds == 1  # nothing usable: as before

    (tmp_path / "open").mkdir()
    (tmp_path / "open" / "batch-run-history.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "fingerprint": "fp",
                "request_sha256": digest,
                "declared_hosts": 3,
                "observed_rounds": 5,
                "from_start": True,
                "closed": False,
                "jobs": carried["jobs"] + [{"job_id": "j2"}],
            }
        )
    )
    resumed = begin("open", carried)
    assert resumed.rounds == 5 and set(resumed.jobs) == {"j1", "j2"}


def test_replaying_a_legacy_record_does_not_relabel_it(tmp_path, monkeypatch):
    """A record that names no request is replayed on its fingerprint, which
    omits ``retry_on_convergence_error``. The replaying request did not produce
    its corners, so the record stays as written and the original request can
    still read it."""
    fleet, path, artifacts, first = _complete_run(tmp_path, monkeypatch)
    record = artifacts / sim_batch_complete.COMPLETE_FILENAME
    document = json.loads(record.read_text())
    del document["request_sha256"]
    record.write_text(json.dumps(document))
    before = record.read_bytes()
    original = open(path).read()
    changed = json.loads(original)
    changed.setdefault("options", {})["retry_on_convergence_error"] = {"reltol": 0.01}
    fleet.uploads.clear()

    for text in (json.dumps(changed), original):
        open(path, "w").write(text)
        again = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
        assert _seeds(again) == _seeds(first)
        assert record.read_bytes() == before

    init = json.loads(original)
    init.setdefault("options", {})["ngspice_init"] = ["set numdgt=8"]
    open(path, "w").write(json.dumps(init))
    with pytest.raises(sim.SimError) as exc:  # the fingerprint keys init lines
        sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert exc.value.code == "resume_fingerprint_mismatch"
    assert record.read_bytes() == before
    assert fleet.uploads == []


@pytest.mark.parametrize("named", [True, False], ids=["submit-only", "blocking"])
def test_record_names_the_request_only_when_the_harvested_map_did(
    tmp_path, monkeypatch, named
):
    """A `--submit-only` map records its request; a blocking run's does not, so
    nothing ties the corners harvested from it to one."""
    fleet = _Fleet(monkeypatch)
    fleet.lose = {6}
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    sim.run_sim(path, artifacts_dir=str(artifacts))
    shard_map = artifacts / sb.BATCH_SHARDS_FILENAME
    if named:
        fields = sim_batch_shards.shard_map_request_fields(sim.load_request(path))
        document = {**json.loads(shard_map.read_text()), **fields}
        shard_map.write_text(json.dumps(document))

    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    assert resumed["status"] == "pass"
    record = json.loads((artifacts / sim_batch_complete.COMPLETE_FILENAME).read_text())
    assert ("request_sha256" in record) is named
