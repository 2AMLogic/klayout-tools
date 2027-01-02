"""``klt sim --cancel`` of a shard map or set manifest on a host that defaults
to the launch service. Only ``batch`` writes those files (``--batch-set``
always submits through it), and a stopped set prints this very command, so
their jobs are cancelled on the fleet whatever ``$KLT_SIM_BACKEND`` names."""

from __future__ import annotations

import json

import pytest

from helpers import cancel_map_fakes, cancel_set_fakes, spot_launch_client
from klayout_tools import sim
from klayout_tools.cli import main

# The fake launch service. Its subprocess guard is not used: a cancel on the
# fleet runs the fleet's own script, which `cancel_map_fakes` answers.
worker = spot_launch_client.worker


def _shard_map(tmp_path):
    rows = [cancel_map_fakes.row(index, job) for index, job in enumerate("AB")]
    return cancel_map_fakes.write_map(tmp_path, rows)


def _set_manifest(tmp_path):
    return cancel_set_fakes.write_set(tmp_path, [["A"], ["B"]])


@pytest.fixture
def fleet(tmp_path, monkeypatch, worker):
    runner = cancel_map_fakes.install(tmp_path, monkeypatch)
    monkeypatch.setenv(sim.BACKEND_ENV, "batch-service")
    return runner


@pytest.mark.parametrize("bare", [True, False])
@pytest.mark.parametrize("write", [_shard_map, _set_manifest])
def test_the_jobs_a_file_lists_are_cancelled_on_the_fleet(
    worker, fleet, tmp_path, monkeypatch, capsys, write, bare
):
    path = write(tmp_path)
    monkeypatch.chdir(path.parent)

    code = main(
        ["sim", "--cancel", path.name if bare else str(path), "--format", "json"]
    )

    payload = json.loads(capsys.readouterr().out)
    assert (code, payload["status"]) == (0, "complete")
    assert fleet.cancelled == ["A", "B"]
    assert worker.calls == []


@pytest.mark.parametrize("write", [_shard_map, _set_manifest])
def test_naming_the_service_for_a_file_is_a_usage_error(
    worker, fleet, tmp_path, capsys, write
):
    path = write(tmp_path)
    before = path.read_bytes()

    code = main(["sim", "--cancel", str(path), "--backend", "batch-service"])

    assert code == 2
    message = capsys.readouterr().err
    assert "--cancel of a shard map or set manifest drives the batch fleet" in message
    assert fleet.calls == [] and worker.calls == []
    assert path.read_bytes() == before


def test_a_job_id_still_goes_to_the_service(worker, fleet, capsys):
    assert main(["sim", "--cancel", "klt-sim-unknown"]) == 1

    assert "launch service" in capsys.readouterr().err
    assert worker.calls and fleet.calls == []
