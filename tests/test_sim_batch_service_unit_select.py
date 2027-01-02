"""``klt sim --corner`` (#12548) on the ``batch-service`` backend: a selection
is charged for, submitted and reported as its own units, never as the grid it
was taken from."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import write_request
from helpers.spot_launch_fake import sim_report
from klayout_tools import sim
from klayout_tools.cli import main

worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess

_COLD, _ROOM, _HOT = (f"default/novdd/{t}C" for t in (0, 27, 85))


@pytest.fixture
def grid(worker, tmp_path):
    """A three-unit request and a service whose job returns two of them."""
    worker.outputs = {"report.json": sim_report((_COLD, _HOT)).encode()}
    return write_request(tmp_path, corners={"temperature_c": [0, 27, 85]})


def _staged_selection(stored) -> list[str]:
    """The ids the job's worker is told to run, from its uploaded request."""
    (name,) = [path for path in stored.uploaded if path.endswith("request.json")]
    return json.loads(stored.uploaded[name])["_regrade"]["select_corner_ids"]


def test_a_selection_is_charged_for_its_own_units(worker, grid, tmp_path):
    report = sim.run_sim(
        str(grid),
        select_corner_ids=[_COLD, _HOT],
        artifacts_dir=str(tmp_path / "out"),
    )

    assert [corner["corner_id"] for corner in report["corners"]] == [_COLD, _HOT]
    assert report["environment"]["unit_selection"]["expanded_unit_count"] == 3
    (body,) = worker.creates
    assert body["units"] == 2
    # job_bound_s: options.timeout_s (120) x 2 units + klt startup (120).
    assert body["shape"]["max_seconds"] == 360
    # The worker filters the same expansion, so it needs the selection.
    stored = worker.requests[body["job_id"]]
    assert _staged_selection(stored) == [_COLD, _HOT]
    # No fleet ledger is read: this host has no access to it.
    assert "instance_time" not in report["environment"]["remote"]


def test_a_split_selection_gives_each_job_its_own_share(
    worker, grid, tmp_path, monkeypatch
):
    """A worker refuses a selection naming units it was not handed."""
    monkeypatch.setattr(
        worker,
        "outputs_of",
        lambda stored: {
            "report.json": sim_report(tuple(_staged_selection(stored))).encode()
        },
    )

    report = sim.run_sim(
        str(grid),
        select_corner_ids=[_COLD, _HOT],
        hosts=2,
        artifacts_dir=str(tmp_path / "out"),
    )

    assert report["errored"] == 0
    assert [corner["corner_id"] for corner in report["corners"]] == [_COLD, _HOT]
    assert [body["units"] for body in worker.creates] == [1, 1]
    shares = [_staged_selection(stored) for stored in worker.requests.values()]
    assert sorted(shares) == [[_COLD], [_HOT]]


def test_an_estimate_of_a_selection_covers_the_selection(worker, grid, capsys):
    def estimate(*flags: str) -> dict:
        argv = ["sim", str(grid), "--estimate-only", "--format", "json", *flags]
        assert main(argv) == 0
        return json.loads(capsys.readouterr().out)["batch_service"]["estimate"]

    selected = estimate("--corner", _COLD)
    whole = estimate()

    assert [job["units"] for job in selected["jobs"]] == [1]
    assert sum(job["units"] for job in whole["jobs"]) == 3
    assert selected["hold_usd_micros"] < whole["hold_usd_micros"]
    assert worker.creates == []


def test_a_job_that_ran_the_whole_grid_is_not_the_selection(worker, grid, tmp_path):
    worker.outputs = {"report.json": sim_report((_COLD, _ROOM, _HOT)).encode()}

    with pytest.raises(sim.SimError, match="exactly the matched job's units"):
        sim.run_sim(
            str(grid),
            select_corner_ids=[_COLD, _HOT],
            artifacts_dir=str(tmp_path / "out"),
        )
