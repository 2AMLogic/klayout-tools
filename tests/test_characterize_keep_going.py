"""`klt characterize --keep-going` / `--timeout-s` (issue #5380).

Cell characterization is faked (no simulator); the batch/pool/emit plumbing
around it is real.
"""

from __future__ import annotations

import argparse
import json
import sys

import pytest

from klayout_tools import characterize, characterize_pool, sim
from klayout_tools.cli import characterize_cmd
from klayout_tools.cli.parser import create_parser
from test_characterize import (
    _batch_request,
    _fake_result,
    _inverter_request,
    _write_request,
)
from test_characterize_global_nets import _inverter

_SIM_REPORT = {
    "corners": [{"corner_id": "c0", "status": "pass", "runtime_s": 1.0}],
    "environment": {"engine": "ngspice", "engine_version": "46"},
}


def _fake_cells(monkeypatch, tmp_path, request, failing=(), sim_reports=None):
    """Replace `_characterize_cell` with canned results; cells named in
    `failing` raise `CharacterizeError`. `sim_reports` overrides the canned
    sim report per cell name (`_SIM_REPORT` for any cell not named)."""
    results = {}
    for spec in request["cells"]:
        single = {**request, "cell": spec}
        single.pop("cells")
        result = _fake_result(tmp_path, single, measured={})
        result.update(
            sim_report=(sim_reports or {}).get(spec["name"], _SIM_REPORT),
            testbench_path="tb",
            sim_request_path="req",
            sim_report_path="rep",
        )
        results[spec["name"]] = result

    def fake(*, cell, **_kwargs):
        if cell["name"] in failing:
            raise characterize.CharacterizeError("simulation failed: timed out")
        return results[cell["name"]]

    monkeypatch.setattr(characterize, "_characterize_cell", fake)


def test_default_stays_fail_fast(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request, failing={"inv_demo"})
    path = _write_request(tmp_path, request)
    with pytest.raises(characterize.CharacterizeError, match="cell 'inv_demo'"):
        characterize.run_characterize(str(path))
    assert not list(tmp_path.rglob("*.lib"))


def test_keep_going_skips_failed_cell(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    floating_cell = tmp_path / "floating.spice"
    floating_cell.write_text(_inverter("Rsub vsubs 0 10k\n"))
    request["cells"][0]["netlist"] = str(floating_cell)
    _fake_cells(monkeypatch, tmp_path, request, failing={"inv_demo"})
    path = _write_request(tmp_path, request)
    report = characterize.run_characterize(str(path), keep_going=True)
    assert [c["cell"]["name"] for c in report["cells"]] == ["nand2_demo"]
    assert [f["cell"] for f in report["failed_cells"]] == ["inv_demo"]
    assert "timed out" in report["failed_cells"][0]["error"]
    [warning] = report["warnings"]
    assert warning["category"] == "floating_global_node"
    assert "'vsubs' of cell(s) inv_demo" in warning["text"]
    lib = open(report["liberty"]["path"]).read()
    assert "nand2_demo" in lib and "inv_demo" not in lib


def test_failed_cells_empty_when_none_fail(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request)
    path = _write_request(tmp_path, request)
    for keep_going in (False, True):
        report = characterize.run_characterize(str(path), keep_going=keep_going)
        assert report["failed_cells"] == []


def test_keep_going_all_fail_errors_without_lib(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request, failing={"inv_demo", "nand2_demo"})
    path = _write_request(tmp_path, request)
    with pytest.raises(characterize.CharacterizeError) as info:
        characterize.run_characterize(str(path), keep_going=True)
    assert "inv_demo" in str(info.value) and "nand2_demo" in str(info.value)
    assert not list(tmp_path.rglob("*.lib"))


def test_keep_going_with_cell_subset(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request, failing={"inv_demo"})
    path = _write_request(tmp_path, request)
    with pytest.raises(characterize.CharacterizeError, match="every cell failed"):
        characterize.run_characterize(str(path), cells=["inv_demo"], keep_going=True)
    report = characterize.run_characterize(
        str(path), cells=["nand2_demo"], keep_going=True
    )
    assert report["failed_cells"] == []


def test_keep_going_refused_on_single_cell_request(tmp_path):
    path = _write_request(tmp_path, _inverter_request(tmp_path))
    with pytest.raises(characterize.CharacterizeError, match="--keep-going"):
        characterize.run_characterize(str(path), keep_going=True)


def test_keep_going_pooled_path(tmp_path, monkeypatch):
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request, failing={"inv_demo"})
    path = _write_request(tmp_path, request)
    report = characterize.run_characterize(
        str(path), backend="batch", capacity_wait_s=600, keep_going=True
    )
    assert [f["cell"] for f in report["failed_cells"]] == ["inv_demo"]
    assert [c["cell"]["name"] for c in report["cells"]] == ["nand2_demo"]


def test_partitioned_propagates_unexpected_errors():
    def boom(_i):
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        characterize_pool.run_cells_partitioned(
            boom, ["a"], "local", {}, None, characterize.CharacterizeError, True
        )


def test_timeout_override_reaches_sim_request(tmp_path, monkeypatch):
    seen = []

    def fake_run_sim(path, **_kwargs):
        seen.append(json.load(open(path)))
        raise sim.SimError("stop here")

    monkeypatch.setattr(sim, "run_sim", fake_run_sim)
    request = _inverter_request(tmp_path)
    request.setdefault("options", {})["timeout_s"] = 900
    path = _write_request(tmp_path, request)
    for override, expected in ((None, 900), (1234, 1234)):
        with pytest.raises(characterize.CharacterizeError):
            characterize.run_characterize(str(path), timeout_s=override)
        assert seen[-1]["options"]["timeout_s"] == expected


@pytest.mark.parametrize("value", [0, -5])
def test_non_positive_timeout_is_an_error(tmp_path, value):
    path = _write_request(tmp_path, _inverter_request(tmp_path))
    with pytest.raises(characterize.CharacterizeError, match="--timeout-s"):
        characterize.run_characterize(str(path), timeout_s=value)


def test_cli_parses_and_forwards_flags(monkeypatch):
    args = create_parser().parse_args(
        ["characterize", "r.json", "--timeout-s", "1800", "--keep-going"]
    )
    assert args.timeout_s == 1800.0 and args.keep_going is True
    captured = {}

    def fake(request, **kwargs):
        captured.update(kwargs)
        raise characterize.CharacterizeError("stop")

    monkeypatch.setattr(characterize_cmd, "run_characterize", fake)
    characterize_cmd.run(args)
    assert captured["timeout_s"] == 1800.0 and captured["keep_going"] is True


def test_text_output_lists_failed_cells(tmp_path, monkeypatch, capsys):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request, failing={"inv_demo"})
    path = _write_request(tmp_path, request)
    args = argparse.Namespace(
        request=str(path),
        outdir=None,
        lib=None,
        backend=None,
        keep_artifacts=False,
        format="text",
        keep_going=True,
    )
    assert characterize_cmd.run(args) == 0
    out = capsys.readouterr().out
    assert "FAILED" in out and "failed: inv_demo" in out


_ENGINE_BUILD = {
    "version_banner": None,
    "binary_sha256": None,
    "probe": "error",
    "reason": "probe failed",
}


def test_engine_build_forwarded_verbatim_per_cell(tmp_path, monkeypatch):
    sim_report = {
        **_SIM_REPORT,
        "environment": {**_SIM_REPORT["environment"], "engine_build": _ENGINE_BUILD},
    }
    monkeypatch.setattr(sys.modules[__name__], "_SIM_REPORT", sim_report)
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request)
    report = characterize.run_characterize(str(_write_request(tmp_path, request)))
    assert report["simulation"] is None
    assert [c["simulation"]["engine_build"] for c in report["cells"]] == [
        _ENGINE_BUILD,
        _ENGINE_BUILD,
    ]


def test_engine_build_is_null_when_report_has_none(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request)
    report = characterize.run_characterize(str(_write_request(tmp_path, request)))
    for cell in report["cells"]:
        assert cell["simulation"]["engine_build"] is None


def _closure(*, netlist_sha, include_sha):
    """A `klt sim`-shaped `environment.netlist_closure` (issue #2799): the
    testbench first, then the cell netlist, a hashed include, and a directive
    left to the executing host (`sha256: null` + `unhashed_reason`)."""
    return [
        {
            "path": ".klt/characterize/testbench.spice",
            "scope": "repo",
            "sha256": "00" * 32,
        },
        {"path": "cells.spice", "scope": "repo", "sha256": netlist_sha},
        {"path": "models/sky130.lib.spice", "scope": "repo", "sha256": include_sha},
        {
            "target": "$PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice",
            "sha256": None,
            "unhashed_reason": "pdk_root",
        },
    ]


def _sim_report(**environment):
    return {**_SIM_REPORT, "environment": {**_SIM_REPORT["environment"], **environment}}


def test_netlist_closure_forwarded_verbatim_per_cell(tmp_path, monkeypatch):
    first = _closure(netlist_sha="aa" * 32, include_sha="bb" * 32)
    second = _closure(netlist_sha="cc" * 32, include_sha="dd" * 32)
    edited = _closure(netlist_sha="cc" * 32, include_sha="ee" * 32)

    def run(second_closure):
        request = _batch_request(tmp_path)
        _fake_cells(
            monkeypatch,
            tmp_path,
            request,
            sim_reports={
                "inv_demo": _sim_report(netlist_closure=first),
                "nand2_demo": _sim_report(netlist_closure=second_closure),
            },
        )
        return characterize.run_characterize(str(_write_request(tmp_path, request)))

    before, after = run(second), run(edited)
    for report in (before, after):
        assert report["simulation"] is None
    # Only the second cell's include digest changed: the first cell's whole
    # entry is untouched, and exactly the second cell's closure moved.
    assert before["cells"][0]["simulation"] == after["cells"][0]["simulation"]
    assert before["cells"][0]["simulation"]["netlist_closure"] == first
    assert before["cells"][1]["simulation"]["netlist_closure"] == second
    assert after["cells"][1]["simulation"]["netlist_closure"] == edited
    assert before["cells"][1]["simulation"] != after["cells"][1]["simulation"]
    # The top-level pin still covers only the first cell's netlist.
    assert before["provenance"]["input"] == after["provenance"]["input"]


def test_netlist_closure_error_forwarded_per_cell(tmp_path, monkeypatch):
    error = "include not found: models.spice"
    closure = _closure(netlist_sha="cc" * 32, include_sha="dd" * 32)
    request = _batch_request(tmp_path)
    _fake_cells(
        monkeypatch,
        tmp_path,
        request,
        sim_reports={
            "inv_demo": _sim_report(netlist_closure_error=error),
            "nand2_demo": _sim_report(netlist_closure=closure),
        },
    )
    report = characterize.run_characterize(str(_write_request(tmp_path, request)))
    inv, nand = (cell["simulation"] for cell in report["cells"])
    assert inv["netlist_closure_error"] == error
    assert "netlist_closure" not in inv
    assert nand["netlist_closure"] == closure
    assert "netlist_closure_error" not in nand


def test_legacy_report_without_closure_omits_both_keys(tmp_path, monkeypatch):
    request = _batch_request(tmp_path)
    _fake_cells(monkeypatch, tmp_path, request)
    report = characterize.run_characterize(str(_write_request(tmp_path, request)))
    assert [c["cell"]["name"] for c in report["cells"]] == ["inv_demo", "nand2_demo"]
    for cell in report["cells"]:
        assert "netlist_closure" not in cell["simulation"]
        assert "netlist_closure_error" not in cell["simulation"]


def test_single_cell_response_mirrors_netlist_closure(tmp_path, monkeypatch):
    closure = _closure(netlist_sha="aa" * 32, include_sha="bb" * 32)
    request = _inverter_request(tmp_path)
    result = _fake_result(tmp_path, request, measured={})
    result.update(
        sim_report=_sim_report(netlist_closure=closure),
        testbench_path="tb",
        sim_request_path="req",
        sim_report_path="rep",
    )
    monkeypatch.setattr(characterize, "_characterize_cell", lambda **_: result)
    report = characterize.run_characterize(str(_write_request(tmp_path, request)))
    assert report["simulation"] == report["cells"][0]["simulation"]
    assert report["simulation"]["netlist_closure"] == closure
