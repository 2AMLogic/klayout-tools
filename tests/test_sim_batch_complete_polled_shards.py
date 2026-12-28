"""Issue #11034: the completion record of a ``--resume`` that polled still-running
shards names no request -- and one that ran every corner itself names its own.

The harvest collects what is terminal and leaves a running shard outstanding
(issue #10613); dispatch then re-attaches to its recorded job. A blocking
run's map names no request, so nothing ties the corners polled that way to
the resuming one -- which may differ in a field the fingerprint leaves out
(``options.retry_on_convergence_error``). The record used to carry the
resuming request's ``request_sha256``, so a later resume of the request that
actually ran the corners was refused its own record. Every test here goes
through ``run_sim`` against the fake S3 transport of
test_sim_batch_resume_running_shard.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_complete as sbc
from klayout_tools import sim_batch_resume_map as resume_map
from klayout_tools import sim_batch_shards as shards
from klayout_tools.cli.sim_cmd import _exit_code_for
from klayout_tools.sim_errors import SimError
from test_sim_batch import _launches
from test_sim_batch_resume_running_shard import (
    _abandoned,
    _codes,
    _Fleet,
    _fleet,
    _unit,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: An option the resume fingerprint leaves out and ``request_sha256`` covers
#: (issue #10546): an edit the retained map's fingerprint check cannot see.
_UNFINGERPRINTED_OPTION = {"retry_on_convergence_error": {"reltol": 0.01}}


def _edit_options(path, **options):
    """Rewrite the request at ``path`` with ``options`` merged into ``options``."""
    request = json.loads(path.read_text())
    request.setdefault("options", {}).update(options)
    path.write_text(json.dumps(request))


def _record(fleet):
    return json.loads((fleet.artifacts / sbc.COMPLETE_FILENAME).read_text())


def _request(fleet):
    return sim.load_request(str(fleet.path))


def _replayed(fleet, report, *, submitted=2):
    """A further ``--resume`` reads the record and nothing else: every corner
    is re-reported with no status read, upload or launch."""
    fleet.reads = {}
    launches = len(_launches(fleet.runner))

    again = fleet.run(resume=True)

    assert [c["corner_id"] for c in again["corners"]] == [
        c["corner_id"] for c in report["corners"]
    ]
    assert all(c["status"] == "pass" for c in again["corners"])
    assert (fleet.reads, len(fleet.submitted)) == ({}, submitted)
    assert len(_launches(fleet.runner)) == launches


@pytest.mark.parametrize("units", [4, 6], ids=["2x2", "3x2"])
def test_corners_polled_from_a_running_shard_name_no_request(
    tmp_path, monkeypatch, units
):
    """The harvest finds every shard still running, so it collects nothing;
    the dispatch then polls the recorded jobs. The record omits
    ``request_sha256`` and replays for the request that ran the corners as
    well as for the edited one that collected them."""
    fleet = _Fleet(tmp_path, monkeypatch, units=units, hosts=2)
    _abandoned(fleet)
    original = fleet.path.read_text()
    running = [fleet.job(_unit(0)), fleet.job(_unit(units // 2))]
    for job in running:
        fleet.scripts[job] = ["running", "running", "done"]
    launches = len(_launches(fleet.runner))
    fingerprint = fleet.read_map()["fingerprint"]
    _edit_options(fleet.path, **_UNFINGERPRINTED_OPTION)

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert [job["resumed"] for job in _fleet(second)] == [True, True]
    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2
    record = _record(fleet)
    assert "request_sha256" not in record
    assert record["fingerprint"] == fingerprint
    assert not fleet.map_path.exists()
    # The record replays for either request: the fingerprint admits both.
    _replayed(fleet, second)
    fleet.path.write_text(original)
    _replayed(fleet, second)


@pytest.mark.parametrize("collected_by", ["harvest", "dispatch"])
def test_a_resume_that_gives_up_again_still_records_no_request(
    tmp_path, monkeypatch, collected_by
):
    """The same omission after a resume that polled the two jobs and gave up
    with nothing collected. The next one takes them either at its harvest or
    -- a probe that still reads ``running`` -- by polling, and the record it
    writes replays on the fingerprint alone."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    _edit_options(fleet.path, **_UNFINGERPRINTED_OPTION)
    running = [fleet.job(_unit(0)), fleet.job(_unit(2))]
    for job in running:
        fleet.scripts[job] = ["running"]
    launches = len(_launches(fleet.runner))

    first = fleet.run(resume=True)

    assert _exit_code_for(first, False) == 4
    assert _codes(first) == {"batch_poll_timeout"}
    assert len(_launches(fleet.runner)) == launches
    assert not (fleet.artifacts / sbc.COMPLETE_FILENAME).exists()
    for job in running:
        fleet.scripts[job] = (
            ["done"]
            if collected_by == "harvest"
            else [
                "running",
                "running",
                "done",
            ]
        )

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(_launches(fleet.runner)) == launches
    assert len(fleet.submitted) == 2
    reads = 1 if collected_by == "harvest" else 3  # probed, then polled
    assert [fleet.reads[job] for job in running] == [reads] * 2
    assert "request_sha256" not in _record(fleet)
    _replayed(fleet, second)


def test_a_named_map_still_names_the_request_after_polling_its_shards(
    tmp_path, monkeypatch
):
    """A ``--submit-only`` map records its request, so the corners polled from
    its running jobs are tied to one: the record keeps the digest."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    fleet.map_path.write_text(
        json.dumps(
            {**fleet.read_map(), **shards.shard_map_request_fields(_request(fleet))}
        )
    )
    for job in (fleet.job(_unit(0)), fleet.job(_unit(2))):
        fleet.scripts[job] = ["running", "running", "done"]
    launches = len(_launches(fleet.runner))

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(_launches(fleet.runner)) == launches
    assert _record(fleet)["request_sha256"] == shards.resume_request_sha256(
        _request(fleet)
    )
    _replayed(fleet, second)


@pytest.mark.parametrize("lost", ["map-lists-none", "jobs-gone", "jobs-failed"])
def test_a_resume_that_runs_every_corner_afresh_names_its_own_request(
    tmp_path, monkeypatch, lost
):
    """The unnamed map is retained, but none of its jobs yields a result: it
    lists no shards, its jobs are gone, or they failed. Every corner comes
    from a job this resume launched, so the record names this request and
    refuses a later edit the fingerprint would admit."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    jobs = [entry["job_id"] for entry in fleet.read_map()["shards"]]
    if lost == "map-lists-none":
        fleet.map_path.write_text(json.dumps({**fleet.read_map(), "shards": []}))
    elif lost == "jobs-gone":
        fleet.absent.update(jobs)
    else:
        fleet.scripts.update({job: ["failed"] for job in jobs})

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(fleet.submitted) == 4
    assert not set(jobs) & {fleet.job(_unit(0)), fleet.job(_unit(2))}
    assert _record(fleet)["request_sha256"] == shards.resume_request_sha256(
        _request(fleet)
    )
    _replayed(fleet, second, submitted=4)
    _edit_options(fleet.path, **_UNFINGERPRINTED_OPTION)
    with pytest.raises(SimError) as refused:
        fleet.run(resume=True)
    assert refused.value.code == "resume_fingerprint_mismatch"
    assert len(fleet.submitted) == 4


@pytest.mark.parametrize("earlier", [["done"], ["running", "running", "done"]])
def test_one_reused_job_beside_a_fresh_one_names_no_request(
    tmp_path, monkeypatch, earlier
):
    """One job is gone and replaced; the other is the earlier run's, taken by
    the harvest or by polling. The sweep is not all this request's."""
    fleet = _Fleet(tmp_path, monkeypatch, units=4, hosts=2)
    _abandoned(fleet)
    fleet.absent.add(fleet.job(_unit(0)))
    fleet.scripts[fleet.job(_unit(2))] = earlier

    second = fleet.run(resume=True)

    assert all(c["status"] == "pass" for c in second["corners"])
    assert len(fleet.submitted) == 3
    assert "request_sha256" not in _record(fleet)


@pytest.mark.parametrize(
    ("entry", "reused"),
    [
        ({"resumed": True, "state": "done"}, True),
        # A failed job can still hand back the corners it finished.
        ({"resumed": True, "state": "failed"}, True),
        ({"resumed": True, "state": "running"}, False),  # the poll gave up
        ({"resumed": False, "state": "done"}, False),
        (None, False),  # a lost shard's slot
    ],
)
def test_which_jobs_leave_the_request_unknown(tmp_path, entry, reused):
    """Only an earlier job that reached a terminal state, under a retained map
    that names no request."""
    environment = {"fleet": [entry]}
    path = tmp_path / "batch-shards.json"
    assert not resume_map.reused_unnamed_job(str(tmp_path), environment)
    path.write_text(json.dumps({}))
    assert resume_map.reused_unnamed_job(str(tmp_path), environment) is reused
    path.write_text(json.dumps({"request_sha256": "0" * 64}))
    assert not resume_map.reused_unnamed_job(str(tmp_path), environment)
