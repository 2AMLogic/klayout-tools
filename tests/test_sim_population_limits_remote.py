"""``population_limits`` on a forwarded explicit-points request (issue #11176).

A document that carries explicit points has no ``monte_carlo``, so the worker
must not be handed a bound it cannot validate; the client still grades it.
The worker is emulated by running ``run_sim`` on the forwarded document --
no fleet host, no simulator.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from klayout_tools import remote_transport, sim, sim_remote
from test_sim import (
    _VOUT_MEAS,
    _base_remote_request,
    _capture_decks,
    _fake_run_fleet_success,
    _install_fake_remote_transport,
    _stub_subprocess_values,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_ANALYSIS = {"kind": "tran", "args": "1n 1u"}
_MONTE_CARLO = {"n": 4, "seed": 1, "vary": "mismatch", "k_sigma": 3.0}
_BOUNDED = {**_VOUT_MEAS, "population_limits": {"max_k_sigma": 1.0}}
_FORMS = {
    "measurements": {"analysis": _ANALYSIS, "measurements": [_BOUNDED]},
    "analysis_steps": {
        "analysis_steps": [
            {"name": "a", "analysis": _ANALYSIS, "measurements": [_BOUNDED]}
        ]
    },
}


def _request(form: str, **monte_carlo) -> dict:
    return copy.deepcopy(
        {
            "netlist": "body.spice",
            "monte_carlo": {**_MONTE_CARLO, **monte_carlo},
            **_FORMS[form],
        }
    )


def _forward(request: dict, **kwargs) -> dict:
    return sim_remote._build_remote_request(
        request,
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        **kwargs,
    )


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_explicit_points_document_passes_worker_validation(form, tmp_path, monkeypatch):
    request = _request(form, mismatch_scale=1)
    original = copy.deepcopy(request)

    document = _forward(request, explicit_points=sim.expand_corners({}, []))

    assert request == original
    assert "monte_carlo" not in document
    assert "population_limits" not in json.dumps(document)
    _write_body(tmp_path, remote_transport.REMOTE_NETLIST_FILENAME)
    decks = _capture_decks(monkeypatch)
    report = sim.run_sim(str(_write_request(tmp_path, document)), backend="local")
    assert report["corner_count"] == len(decks) == 1


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_document_without_explicit_points_keeps_population_limits(form):
    request = _request(form)

    document = _forward(request)

    assert document["monte_carlo"] == request["monte_carlo"]
    assert document[form] == request[form]


@pytest.mark.parametrize("hosts", [None, 2], ids=["single_job", "fleet_shards"])
def test_client_report_grades_population_limits(hosts, tmp_path, monkeypatch):
    _write_body(tmp_path)
    # `seed_scope: "shared"` makes even a single job push explicit points.
    request = _write_request(
        tmp_path,
        _base_remote_request(
            monte_carlo={**_MONTE_CARLO, "seed_scope": "shared"},
            measurements=[_BOUNDED],
        ),
    )
    _stub_subprocess_values(monkeypatch, "vout", [1.0, 3.0, 1.0, 3.0])
    documents: list[dict] = []

    def run_worker(state):
        documents.append(state["remote_request"])
        worker_dir = tmp_path / f"worker{len(documents)}"
        worker_dir.mkdir()
        netlist = worker_dir / remote_transport.REMOTE_NETLIST_FILENAME
        netlist.write_text(Path(state["local_netlist_path"]).read_text())
        pushed = _write_request(worker_dir, state["remote_request"])
        return sim.run_sim(str(pushed), backend="local")

    _install_fake_remote_transport(monkeypatch, remote_report_factory=run_worker)
    if hosts:
        _fake_run_fleet_success(monkeypatch)

    report = sim.run_sim(str(request), hosts=hosts)

    assert len(documents) == (hosts or 1)
    assert all("_explicit_points" in document for document in documents)
    measurement = report["measurements"][0]
    population = measurement["monte_carlo"]["population_limits"]
    # One population of [1, 3, 1, 3] across every job: k * sigma = 2 * sqrt(3).
    assert population["by_corner"][0]["value"] == pytest.approx(2.0 * 3.0**0.5)
    assert population["max"] == 1.0
    assert population["status"] == measurement["status"] == report["status"] == "fail"
