"""Worker crash-stage diagnostics and the routed-block no-repro record (#5630)."""

from __future__ import annotations

import importlib
import json
import multiprocessing
import os
import signal

import pytest

from helpers.asap7_routed_chain import GDS as _GDS
from helpers.asap7_routed_chain import build_routed_chain
from klayout_tools.lvs_crash_diagnostics import crash_stage, report_stages
from test_asap7_finfet import _lib_request, _two_cell_library

_corpus = pytest.mark.skipif(
    not _GDS.is_file(),
    reason="pinned lambdapdk ASAP7 libraries not found under pdks/lambdapdk "
    "-- run scripts/fetch-pdks.sh to enable this test",
)


def test_preparation_stage_restores_enclosing_stage():
    announced = []
    with report_stages(announced.append), crash_stage("layout resolution"):
        with pytest.raises(ValueError, match="invalid policy"):
            with crash_stage("FinFET bulk join"):
                raise ValueError("invalid policy")
    with crash_stage("unsupervised"):
        pass

    assert announced == [
        "layout resolution",
        "FinFET bulk join",
        "layout resolution",
        "LVS input preparation",
    ]


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)
@pytest.mark.parametrize(
    ("module", "function", "stage"),
    [
        ("lvs_layout_stage", "_resolve_layout", "layout resolution"),
        ("lvs_layout_stage", "apply_finfet_bulk_hierarchy", "FinFET bulk join"),
        (
            "lvs_finfet_flatten",
            "combine_netlist_devices",
            "layout flatten and FinFET combine",
        ),
        ("lvs", "read_reference_netlist", "reference read"),
    ],
)
def test_cli_reports_native_crash_during_preparation(
    tmp_path, monkeypatch, capfd, module, function, stage
):
    from klayout_tools.cli import main

    layout = _two_cell_library(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        _lib_request(
            tmp_path,
            layout,
            {
                "finfet_bulk": {"nmos": "S"},
                "flatten_layout": True,
                "flatten_reference": True,
            },
        )
    )
    caller = os.getpid()

    def crash(*args, **kwargs):
        assert os.getpid() != caller
        os.kill(os.getpid(), signal.SIGSEGV)

    monkeypatch.setattr(
        importlib.import_module(f"klayout_tools.{module}"), function, crash
    )
    assert main(["lvs", str(request), "--format", "json"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "lvs"
    assert error["message"] == (
        f"KLayout exited without a result during {stage}; no LVS verdict was reached"
    )


@_corpus
def test_routed_multitype_block_recipe_reaches_verdict(tmp_path):
    """The #4610 recipe reaches match on a routed 44-type, 1056-instance block."""
    from klayout_tools.lvs import run_lvs

    request_path = build_routed_chain(tmp_path, n=1056)
    report = run_lvs(request_path.read_text())
    assert report["status"] == "match", report.get("category_counts")
    counts = report["category_counts"]
    assert counts["device.finfet_bulk_tied"] > 0
    assert counts["topology.flattened"] == 2
