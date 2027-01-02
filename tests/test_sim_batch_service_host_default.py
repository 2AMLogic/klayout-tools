"""``$KLT_SIM_BACKEND=batch-service`` as a host default is a preference, like
``batch``: it must not stop work that never leaves this host. A one-unit
corner run, a one-entry deck or command list and every ``klt place-and-route``
run here without a call to the launch service. Only what the variable would
actually send away, and the service does not take, is refused by name."""

from __future__ import annotations

import json

import pytest

from helpers import spot_launch_client
from helpers.spot_launch_client import write_request as write_corner_request
from klayout_tools import place_and_route_batch as par_batch
from klayout_tools import sim
from klayout_tools.place_and_route_batch import PlaceAndRouteError
from klayout_tools.sim_request_overrides import CAPACITY_WAIT_IGNORED_CODE
from test_sim_commands import _approvals as command_approvals
from test_sim_commands import _request as command_request
from test_sim_decks import deck_request, write_request

# The fake launch service, and the guard that no subprocess is run.
worker = spot_launch_client.worker
no_subprocess = spot_launch_client.no_subprocess


@pytest.fixture(autouse=True)
def service_host_default(worker, monkeypatch):
    monkeypatch.setenv(sim.BACKEND_ENV, "batch-service")


def _one_corner(tmp_path) -> str:
    path = write_corner_request(tmp_path)
    write_request(tmp_path, _without_backend(path))
    return str(path)


def _without_backend(path) -> dict:
    request = json.loads(path.read_text())
    del request["backend"]
    return request


def _decks(tmp_path, count: int) -> str:
    request = deck_request(tmp_path)
    del request["backend"]
    request["decks"] = request["decks"][:count]
    return str(write_request(tmp_path, request))


def _wait_notes(report: dict) -> list[str]:
    return [
        diagnostic["message"]
        for diagnostic in report.get("diagnostics", [])
        if diagnostic["code"] == CAPACITY_WAIT_IGNORED_CODE
    ]


@pytest.mark.parametrize("make", [_one_corner, lambda tmp: _decks(tmp, 1)])
def test_one_unit_stays_here_and_its_capacity_wait_is_ignored(worker, tmp_path, make):
    report = sim.run_sim(make(tmp_path), dry_run=True, capacity_wait_s=600)

    assert report["backend"] == "local"
    (note,) = _wait_notes(report)
    assert "$KLT_SIM_BACKEND=batch-service host default" in note
    assert worker.calls == []


def test_one_deck_runs_on_this_host(worker, tmp_path):
    report = sim.run_sim(_decks(tmp_path, 1), artifacts_dir=str(tmp_path / "out"))

    assert report["backend"] == "local"
    assert len(report["units"]) == 1
    assert worker.calls == []


def test_one_command_runs_on_this_host(worker, tmp_path):
    report = sim.run_sim(
        command_request(tmp_path), command_approvals=command_approvals(tmp_path)
    )

    assert report["status"] == "pass"
    assert worker.calls == []


def test_a_longer_deck_list_is_refused_with_the_way_to_run_it(worker, tmp_path):
    with pytest.raises(sim.SimError) as caught:
        sim.run_sim(_decks(tmp_path, 2))

    assert caught.value.code == "batch_service_unsupported"
    message = str(caught.value)
    assert "deck-list" in message and "$KLT_SIM_BACKEND" in message
    assert "--backend local" in message
    assert worker.calls == []


@pytest.mark.parametrize("units", [1, 3])
def test_place_and_route_runs_on_this_host(units):
    assert par_batch.resolve_backend(None, {}, units=units) == "local"
    # A choice made for this request is not a preference.
    assert par_batch.resolve_backend("batch", {}, units=3) == "batch"
    with pytest.raises(PlaceAndRouteError, match="unsupported backend 'batch-service'"):
        par_batch.resolve_backend("batch-service", {}, units=units)
