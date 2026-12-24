"""The pool record shares no name with anything the caller owns (issue #10710):
``--outdir`` may hold the request file, and a deck id is a unit's directory
name, so either may be called ``pool.json``. The record is therefore written
only into the directory the batch job command names.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_decks_pool_width as pw
from test_sim_decks import deck_request, run_local, write_request
from test_sim_decks_batch_pool_record import _RECORD, _job_dir, _PoolFleet
from test_sim_decks_batch_split import _install, _run
from test_sim_decks_batch_timeout_recovery import _request


@pytest.mark.parametrize("in_a_job", [False, True], ids=["direct", "in-a-job"])
def test_a_request_file_named_like_the_record_is_preserved(
    tmp_path, monkeypatch, in_a_job
):
    """``--outdir`` may be the directory holding the caller's own files."""
    monkeypatch.delenv(pw.POOL_RECORD_DIR_ENV, raising=False)
    if in_a_job:
        _job_dir(tmp_path, monkeypatch)
    request = deck_request(tmp_path, backend="local-parallel")
    path = write_request(tmp_path, request, name=_RECORD)
    before = path.read_bytes()
    report = sim.run_sim(
        str(path), backend="local-parallel", artifacts_dir=str(tmp_path)
    )
    assert report["status"] == "pass"
    assert path.read_bytes() == before


def test_a_direct_run_adds_no_record_to_its_outdir(tmp_path, monkeypatch):
    monkeypatch.delenv(pw.POOL_RECORD_DIR_ENV, raising=False)
    run_local(tmp_path, deck_request(tmp_path, backend="local-parallel"))
    assert not (tmp_path / "out" / _RECORD).exists()


def test_a_deck_may_be_named_like_the_record(tmp_path):
    """The id is the unit's directory name, on a direct run."""
    request = deck_request(tmp_path, backend="local-parallel")
    request["decks"][0]["id"] = _RECORD
    report = run_local(tmp_path, request)
    assert report["status"] == "pass"
    assert (tmp_path / "out" / _RECORD).is_dir()


def test_a_job_with_a_deck_named_like_the_record_still_reports_the_pool(
    tmp_path, monkeypatch
):
    fleet = _PoolFleet(timed_out=(_RECORD,))
    _install(monkeypatch, fleet)
    request = _request(tmp_path)
    request["decks"][0]["id"] = _RECORD
    report = _run(tmp_path, request)
    assert report["environment"]["max_workers"] >= 1
    assert (tmp_path / "out" / _RECORD).is_dir()
