"""Regression tests for reusing archived simulations with matching inputs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import grade_view
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import _digest, sim_staging
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_reassess_identity import _check_netlist_file
from test_sim_reassess_binding import _PAIR_LIBS, _RAMP, _archive, _pair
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


@_SKIP_NO_NGSPICE
def test_merged_shard_without_identity_still_checks_netlist(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    reached = {**_REACHED, "limits": {"max": 9e-9}}
    miss = {**_MISSED, "limits": {"max": 2e-9}}
    request = _cli_request(tmp_path, [reached, miss])
    netlist = tmp_path / "body.spice"
    temperature_dependent = (
        "V1 ramp 0 PWL(0 0 10n 1)\n"
        "B1 out 0 V={v(ramp)*(temper > 50 ? 3 : 1)}\nR1 out 0 1k\n"
    )
    library = tmp_path / "local.lib"
    library.write_text(".lib local\n.param peak=1\n.endl local\n")
    host_local = f'.lib "{library}" local\n' + _BODY.replace("10n 1", "10n {peak}")
    shards = []
    for temperature, body in ((27, temperature_dependent), (85, host_local)):
        netlist.write_text(body)
        request["corners"] = {"temperature_c": [temperature]}
        Path("request.json").write_text(json.dumps(request))
        _, report = _cli_sim(capsys, out=f"run-{temperature}")
        shards.append(
            {"id": str(temperature), "corners": [report["corners"][0]["corner_id"]]}
        )
    Path("manifest.json").write_text(
        json.dumps({"schema_version": 1, "shards": shards})
    )
    main(
        [
            "sim-merge",
            "manifest.json",
            "run-27/report.json",
            "run-85/report.json",
            "--format",
            "json",
        ]
    )
    merged = json.loads(capsys.readouterr().out)
    identity, fallback = merged["environment"]["netlist_identity"]
    assert identity and fallback is None
    assert len(set(merged["environment"]["netlist_sha256"])) == 2
    Path("merged.json").write_text(json.dumps(merged))

    netlist.write_text(temperature_dependent)
    request["corners"] = {"temperature_c": [27, 85]}
    Path("request.json").write_text(json.dumps(request))
    code, result = _cli_reassess(capsys, "merged.json")
    assert code == 1
    assert "request netlist does not match" in result["error"]["message"]

    request["measurements"][1]["on_unreached"] = "null"
    Path("request.json").write_text(json.dumps(request))
    code, oracle = _cli_sim(capsys, out="oracle")
    assert code == 3
    hot = oracle["corners"][1]["measurements"][1]
    assert hot["status"] == "fail"
    assert hot["value"] == pytest.approx(6.67e-9, rel=0.01)


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("change", ["netlist", "vectors", "no_deck"])
def test_legacy_cli_checks_saved_vectors(tmp_path, monkeypatch, capsys, change):
    monkeypatch.chdir(tmp_path)
    request = _cli_request(tmp_path, [{**_REACHED, "limits": {"max": 9e-9}}, _MISSED])
    Path("body.spice").write_text(_BODY + "Vother other 0 1\n.save v(other)\n")
    code, report = _cli_sim(capsys, out="run")
    assert code == 4
    del report["environment"]["request_identity"]
    corner = report["corners"][0]
    del corner["log_sha256"]
    assert "\nsave all\n" in Path(corner["artifacts"]["deck"]).read_text()
    Path("legacy.json").write_text(json.dumps(report))
    assert _cli_reassess(capsys, "legacy.json")[0] == 0

    if change == "no_deck":
        corner["artifacts"]["deck"] = None
        Path("legacy.json").write_text(json.dumps(report))
        code, derived = _cli_reassess(capsys, "legacy.json")
        assert code == 4
        (row,) = derived["reassess"]["candidates"]
        assert row["reason"] == "definition_unconfirmed"
        assert "save" in row["detail"]
        return

    if change == "netlist":
        request["options"]["save_mode"] = "netlist"
    else:
        request["options"]["save_vectors"] = ["v(other)"]
    Path("request.json").write_text(json.dumps(request))
    code, result = _cli_reassess(capsys, "legacy.json")
    assert code == 1
    assert "saved vectors" in result["error"]["message"]

    request["measurements"][1]["on_unreached"] = "null"
    Path("request.json").write_text(json.dumps(request))
    code, oracle = _cli_sim(capsys, out="oracle")
    assert code == (4 if change == "netlist" else 0)
    if change == "vectors":
        # With the matching selectors, the producer adds v(out) for the cards.
        request["measurements"][1].pop("on_unreached")
        Path("request.json").write_text(json.dumps(request))
        _, matching = _cli_sim(capsys, out="vectors-source")
        del matching["environment"]["request_identity"]
        Path("legacy.json").write_text(json.dumps(matching))
        code, derived = _cli_reassess(capsys, "legacy.json")
        assert code == 0
        assert grade_view(derived) == grade_view(oracle)


@_SKIP_NO_NGSPICE
def test_cli_requires_the_archived_supply_waveform_scaling(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    request = _cli_request(tmp_path, [{**_REACHED, "limits": {"max": 9e-9}}, _MISSED])
    request["corners"] = {"supply_v": {"v1": [0.75]}, "supply_waveforms": ["v1"]}
    Path("request.json").write_text(json.dumps(request))
    code, report = _cli_sim(capsys, out="run")
    assert code == 4
    assert (
        report["corners"][0]["supply_waveforms"]["v1"]["rule"] == "scale-peak-to-supply"
    )
    assert _cli_reassess(capsys, "run/report.json")[0] == 0

    del request["corners"]["supply_waveforms"]
    Path("request.json").write_text(json.dumps(request))
    code, result = _cli_reassess(capsys, "run/report.json")
    assert code == 1
    assert "supply_waveforms" in result["error"]["message"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("other_error", [False, True])
def test_cli_retry_skip_diagnostic_matches_the_derived_grade(
    tmp_path, monkeypatch, capsys, other_error
):
    monkeypatch.chdir(tmp_path)
    measurements = [{**_REACHED, "limits": {"max": 9e-9}}, _MISSED]
    if other_error:
        measurements.append(
            {"name": "other", "spice": ".meas tran other when v(out)=3"}
        )
    request = _cli_request(tmp_path, measurements)
    request["options"]["retry_on_convergence_error"] = True
    Path("request.json").write_text(json.dumps(request))
    code, report = _cli_sim(capsys, out="run")
    assert code == 4
    assert report["diagnostic_counts"]["by_code"]["convergence_retry"] == 1

    code, derived = _cli_reassess(capsys, "run/report.json")
    request["measurements"][1]["on_unreached"] = "null"
    Path("request.json").write_text(json.dumps(request))
    oracle_code, oracle = _cli_sim(capsys, out="oracle")
    assert code == oracle_code == (4 if other_error else 0)
    assert grade_view(derived) == grade_view(oracle)


@_SKIP_NO_NGSPICE
def test_section_bindings_reuse_model_input_hashes(tmp_path, monkeypatch):
    libraries = {tmp_path / name: 0 for name in _PAIR_LIBS}

    def count_open(path, *args, **kwargs):
        if Path(path) in libraries:
            libraries[Path(path)] += 1
        return open(path, *args, **kwargs)

    monkeypatch.setattr(_digest, "open", count_open, raising=False)
    corners = _pair("a.lib", "b.lib")
    corners["temperature_c"] = [20, 27, 50, 85]
    _, report = _archive(
        tmp_path,
        {"body.spice": _RAMP.replace("{vtop}", "{va+vb}"), **_PAIR_LIBS},
        corners=corners,
        options={"keep_artifacts": False},
    )

    assert list(libraries.values()) == [1, 1]
    expected = [
        entry["sha256"] for entry in report["environment"]["corner_section_libs"]
    ]
    assert len(report["corners"]) == 4
    for corner in report["corners"]:
        assert corner["process_sections"] == ["left", "right"]
        assert corner["process_section_lib_sha256"] == expected


@pytest.mark.parametrize("changed_closure", [False, True])
def test_mixed_netlist_shards_use_the_corresponding_closures(
    tmp_path, monkeypatch, changed_closure
):
    netlist = tmp_path / "body.spice"
    netlist.write_text(_RAMP)
    monkeypatch.setattr(
        sim_staging, "netlist_identity", lambda *_: ("normalized", None)
    )
    monkeypatch.setattr(sim_staging, "netlist_closure", lambda *_: [{"sha256": "raw"}])
    environment = {
        "netlist_identity": ["normalized", None],
        "netlist_sha256": ["different spelling", _digest.sha256_file(netlist)],
        "netlist_closure": [
            [{"sha256": "different spelling"}],
            [
                {"sha256": "changed" if changed_closure else "raw"},
            ],
        ],
    }
    request = {"netlist": netlist.name}
    if changed_closure:
        with pytest.raises(SimError, match="request netlist does not match"):
            _check_netlist_file(request, str(tmp_path / "request.json"), environment)
    else:
        _check_netlist_file(request, str(tmp_path / "request.json"), environment)


def test_nested_merges_with_collapsed_identities_are_ambiguous(tmp_path):
    environment = {
        "netlist_identity": ["normalized", None],
        "netlist_sha256": [["a", "b"], ["c", "d"]],
    }
    with pytest.raises(SimError, match="cannot associate netlist evidence"):
        _check_netlist_file(
            {"netlist": "body.spice"}, str(tmp_path / "request.json"), environment
        )
