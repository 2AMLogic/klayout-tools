"""The request and netlist a ``klt sim-reassess`` accepts (issue #11395).

The real-``ngspice`` cases reproduce the ways a re-grade once disagreed with a
fresh run; the rest cover the identity checks directly.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import grade_view
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim_reassess_identity as identity_checks
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_netlist_identity import request_identity
from test_sim_reassess_ngspice import (
    _BODY,
    _MISSED,
    _REACHED,
    _cli_reassess,
    _cli_request,
    _cli_sim,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_PASSING = {**_REACHED, "limits": {"max": 9e-9}}
_EDGES = {
    "name": "edges",
    "crossings": {"signal": "v(out)", "level": 0.5, "edge": "rise"},
    "limits": {"min": 1},
}


def _archive(monkeypatch, capsys, directory: Path, measurements, **analysis):
    """``(request, archived report)`` of a run made from ``directory``."""
    monkeypatch.chdir(directory)
    # A copy: tests edit the request, and these dicts are shared constants.
    request = _cli_request(directory, copy.deepcopy(measurements))
    request["analysis"].update(analysis)
    Path("request.json").write_text(json.dumps(request))
    _, report = _cli_sim(capsys, out="run")
    return request, report


def _matches_null_run(capsys, request) -> None:
    code, derived = _cli_reassess(capsys, "run/report.json")
    request["measurements"][1]["on_unreached"] = "null"
    Path("request.json").write_text(json.dumps(request))
    oracle_code, oracle = _cli_sim(capsys, out="oracle")
    assert code == oracle_code == 0
    assert derived["not_reached"] == 1
    assert grade_view(derived) == grade_view(oracle)


@_SKIP_NO_NGSPICE
def test_report_out_spares_a_plot_named_from_another_directory(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    _cli_request(tmp_path, [_PASSING, _MISSED])
    _, report = _cli_sim(capsys, out="run", extra=("--plot", "plots"))
    plot = tmp_path / report["plots"][0]["path"]
    before = plot.read_bytes()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    request = str(tmp_path / "request.json")
    argv = ["sim-reassess", request, str(tmp_path / "run" / "report.json")]
    argv += ["--on-unreached-null", "thigh", "--format", "json", "--report-out"]

    assert main([*argv, str(plot)]) == 2
    assert "existing path" in capsys.readouterr().err
    assert plot.read_bytes() == before

    # Not even an earlier derived report is replaced.
    assert main([*argv, "derived.json"]) == 0
    first = Path("derived.json").read_bytes()
    assert main([*argv, "derived.json"]) == 2
    assert Path("derived.json").read_bytes() == first


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("renamed", [False, True])
def test_another_circuit_is_refused(tmp_path, monkeypatch, capsys, renamed, legacy):
    request, report = _archive(monkeypatch, capsys, tmp_path, [_PASSING, _MISSED])
    if legacy:
        del report["environment"]["request_identity"]
        Path("run/report.json").write_text(json.dumps(report))
    name = "steeper.spice" if renamed else "body.spice"
    Path(name).write_text(_BODY.replace("10n 1)", "10n 3)"))
    request["netlist"] = name
    Path("request.json").write_text(json.dumps(request))

    code, response = _cli_reassess(capsys, "run/report.json")

    assert code == 1 and "netlist" in response["error"]["message"]


@_SKIP_NO_NGSPICE
def test_a_changed_sibling_definition_is_refused(tmp_path, monkeypatch, capsys):
    request, _ = _archive(monkeypatch, capsys, tmp_path, [_PASSING, _MISSED, _EDGES])
    request["measurements"][2]["crossings"] = {**_EDGES["crossings"], "edge": "fall"}
    Path("request.json").write_text(json.dumps(request))

    code, response = _cli_reassess(capsys, "run/report.json")

    assert code == 1 and "request that produced it" in response["error"]["message"]


@_SKIP_NO_NGSPICE
def test_legacy_report_cannot_confirm_a_derived_sibling(tmp_path, monkeypatch, capsys):
    request, report = _archive(
        monkeypatch, capsys, tmp_path, [_PASSING, _MISSED, _EDGES]
    )
    del report["environment"]["request_identity"]
    Path("run/report.json").write_text(json.dumps(report))
    request["measurements"][2]["crossings"] = {**_EDGES["crossings"], "edge": "fall"}
    Path("request.json").write_text(json.dumps(request))

    code, derived = _cli_reassess(capsys, "run/report.json")

    assert code == 4
    (row,) = derived["reassess"]["candidates"]
    assert row["reason"] == "definition_unconfirmed" and "edges" in row["detail"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [False, True])
def test_linearize_post_command_matches_its_deck(tmp_path, monkeypatch, capsys, legacy):
    request, report = _archive(
        monkeypatch,
        capsys,
        tmp_path,
        [_PASSING, _MISSED],
        post_commands=["linearize"],
    )
    if legacy:
        del report["environment"]["request_identity"]
        Path("run/report.json").write_text(json.dumps(report))
    _matches_null_run(capsys, request)


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("target", ["(2)", "level+1", "(level + 1)", "{level*2}"])
def test_evaluated_target_expression_matches_its_echo(
    tmp_path, monkeypatch, capsys, target, legacy
):
    monkeypatch.setattr("test_sim_reassess_ngspice._BODY", _BODY + ".param level=1\n")
    miss = {**_MISSED, "spice": f".meas tran thigh when v(out)={target} rise=1"}
    request, report = _archive(monkeypatch, capsys, tmp_path, [_PASSING, miss])
    if legacy:
        del report["environment"]["request_identity"]
        Path("run/report.json").write_text(json.dumps(report))
    _matches_null_run(capsys, request)


def test_request_identity_ignores_only_policy_grid_and_cli_gate():
    base = {"netlist": "a", "measurements": [{"name": "m", "spice": "x"}]}
    same = {
        **base,
        "corners": {"temperature_c": [1]},
        "exclude": [{}],
        "backend": "local-parallel",
        "options": {"require_pdk_match": True},
        "measurements": [{"name": "m", "spice": "x", "on_unreached": "null"}],
    }
    assert request_identity(base) == request_identity(same)
    for change in ({"netlist": "b"}, {"options": {"keep_artifacts": True}}):
        assert request_identity(base) != request_identity({**base, **change})


def test_request_identity_recorded_per_shard():
    assert identity_checks.check_request("x", {"request_identity": ["x", "x"]})
    assert not identity_checks.check_request("x", {"request_identity": ["x", None]})
    assert not identity_checks.check_request("x", {})
    with pytest.raises(SimError, match="does not correspond"):
        identity_checks.check_request("x", {"request_identity": ["x", "y"]})


def test_a_netlist_without_an_identity_is_compared_by_bytes(tmp_path):
    top, inc = tmp_path / "top.spice", tmp_path / "inc.spice"
    top.write_text('.include "inc.spice"\n')
    inc.write_text("R1 a 0 1\n")
    closure = identity_checks.sim_staging.netlist_closure({}, str(top))
    environment = {
        "netlist_sha256": [identity_checks.sha256_file(str(top))],
        "netlist_closure": closure,
    }
    request, where = {"netlist": "top.spice"}, str(tmp_path / "request.json")
    identity_checks.check_netlist(request, where, environment)
    inc.write_text("R1 a 0 2\n")
    with pytest.raises(SimError, match="does not match"):
        identity_checks.check_netlist(request, where, environment)
    inc.unlink()
    with pytest.raises(SimError, match="does not match"):
        identity_checks.check_netlist(request, where, environment)
    top.unlink()
    with pytest.raises(SimError, match="netlist not found"):
        identity_checks.check_netlist(request, where, environment)
    identity_checks.check_netlist(request, where, {})


def test_netlist_override_is_unattested_without_a_request_identity():
    request = {"measurements": [{"name": "m", "spice": "x"}], "netlist_overrides": 1}
    assert identity_checks.unattested_by_deck(request, {}, "x") == (
        "netlist_overrides",
    )
    recorded = {"request_identity": "x"}
    assert identity_checks.unattested_by_deck(request, recorded, "x") is None
    # One legacy shard of a merged report leaves the whole report unattested.
    merged = {"request_identity": ["x", None]}
    assert identity_checks.unattested_by_deck(request, merged, "x") is not None


def test_changed_osdi_contents_are_refused(tmp_path):
    (tmp_path / "body.spice").write_text(_BODY)
    model = tmp_path / "model.osdi"
    model.write_bytes(b"compiled once")
    request = {"netlist": "body.spice", "options": {"osdi_preload": ["model.osdi"]}}
    where = str(tmp_path / "request.json")
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    environment = {"osdi_preload": [{"name": "model.osdi", "sha256": digest}]}
    identity_checks.check_netlist(request, where, environment)

    model.write_bytes(b"compiled again")
    with pytest.raises(SimError, match="osdi_preload does not match"):
        identity_checks.check_netlist(request, where, environment)


def test_osdi_build_source_digests_are_not_loaded_files(tmp_path):
    """Issue #12279: an entry's `build` block can list Verilog-A input
    digests. They name sources, not preloaded binaries."""
    (tmp_path / "body.spice").write_text(_BODY)
    model = tmp_path / "model.osdi"
    model.write_bytes(b"compiled once")
    request = {"netlist": "body.spice", "options": {"osdi_preload": ["model.osdi"]}}
    where = str(tmp_path / "request.json")
    inputs = [{"name": "model.va", "sha256": "a" * 64}]
    entry = {
        "name": "model.osdi",
        "sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
        "build": {"status": "available", "source": {"inputs": inputs}},
    }

    identity_checks.check_netlist(request, where, {"osdi_preload": [entry]})
    # `klt sim-merge` nests one array per shard where shards differ.
    merged = {"osdi_preload": [[entry], [entry]]}
    identity_checks.check_netlist(request, where, merged)
