"""`klt synthesize --order-sensitivity` at the edges of the command: CLI
wiring, `--format text` rendering, `--check`'s refusal and the `--rerun`
diff, and the exit-4 `inconclusive` response (issue #10226).

The measurement itself -- band, failure reporting, staged variants, and
the real-Yosys integration test -- is
`tests/test_synthesize_order_sensitivity.py`, whose helpers this imports.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.synthesize_cmd import _print_text
from klayout_tools.synthesize import (
    RERUN_BOOKKEEPING_KEYS,
    _canonicalize_synthesize_report_for_rerun_diff,
    run_synthesize,
)
from klayout_tools.synthesize_abc_stages import AbcTimeout, StagedMapping
from test_synthesize_order_sensitivity import _request, _stub_variants

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_an_abc_timeout_reports_the_block_as_not_run(tmp_path):
    netlist, stats = tmp_path / "gcd_pre_abc.v", tmp_path / "gcd_pre_abc.json"
    netlist.write_text("module gcd; endmodule\n")
    stats.write_text(
        json.dumps(
            {
                "modules": {
                    "\\gcd": {
                        "num_cells": 1,
                        "area": 1.0,
                        "num_cells_by_type": {"sky130_fd_sc_hd__buf_1": 1},
                    }
                }
            }
        )
    )
    stages = StagedMapping("f.ys", "g.ys", "t.ys", netlist, stats, 1.0)

    def report(**flags):
        return AbcTimeout(stages, "").report(
            "gcd",
            None,
            {"parameters": {}, "defines": {}},
            None,
            arithmetic=None,
            verify_equivalence=False,
            restructure_timing=False,
            **flags,
        )

    assert "sensitivity" not in report()
    assert report(order_sensitivity=True)["sensitivity"] == {
        "status": "not_run",
        "reason": "abc_timeout",
    }


def test_cli_wires_the_flags_through(tmp_path, monkeypatch, capsys):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch)

    code = main(
        [
            "synthesize",
            request,
            "--order-sensitivity",
            "2",
            "--seed",
            "5",
            "--format",
            "json",
        ]
    )

    assert code == 0
    block = json.loads(capsys.readouterr().out)["sensitivity"]
    assert (block["n"], block["seed"], block["status"]) == (2, 5, "ok")


@pytest.mark.parametrize(
    "args", [["--order-sensitivity", "0"], ["--order-sensitivity", "-2"]]
)
def test_cli_rejects_a_non_positive_count(tmp_path, monkeypatch, capsys, args):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch)

    assert main(["synthesize", request, "--format", "json", *args]) == 1
    err = json.loads(capsys.readouterr().err)
    assert err["error"]["command"] == "synthesize"
    assert "--order-sensitivity requires an integer >= 1" in err["error"]["message"]


def test_cli_refuses_the_measurement_with_check(tmp_path, monkeypatch, capsys):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch)
    report = Path(request).with_name("report.json")
    report.write_text(json.dumps(run_synthesize(request)))

    code = main(
        [
            "synthesize",
            request,
            "--check",
            str(report),
            "--order-sensitivity",
            "2",
            "--format",
            "json",
        ]
    )

    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--order-sensitivity measures a fresh run" in message
    assert "not valid with --check" in message


def test_cli_text_renders_the_band_and_names_failed_variants(
    tmp_path, monkeypatch, capsys
):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch, failing={0})
    report = run_synthesize(request, order_sensitivity=2, order_seed=5)

    _print_text(report)
    text = capsys.readouterr().out

    assert "order_sensitivity: n=2 seed=5 status=ok movable_declarations=2" in text
    assert (
        "instance_count: as_written=335 band=[301, 301, 301] (min/median/max)" in text
    )
    assert "variants failed, excluded from the band: 1 of 2" in text
    _print_text(run_synthesize(_request(tmp_path, monkeypatch, run="plain")))
    assert "order_sensitivity" not in capsys.readouterr().out


def test_rerun_does_not_compare_a_committed_sensitivity_block():
    view = _canonicalize_synthesize_report_for_rerun_diff(
        {"instance_count": 1, "sensitivity": {"n": 2, "variants": []}}
    )
    assert "sensitivity" in RERUN_BOOKKEEPING_KEYS
    assert view == {"instance_count": 1}


def test_text_renders_a_stalled_measurement_and_its_reason(capsys):
    from klayout_tools.cli.synthesize_text import print_sensitivity

    print_sensitivity(
        {
            "n": 3,
            "seed": 0,
            "status": "no_movable_declarations",
            "reason": "only one ordering exists",
            "movable_declarations": 1,
            "modules_not_permuted": ["inc", "leaf.x"],
            "as_written": {"instance_count": 335, "area_um2": 2951.5808},
            "variants": [],
            "failed": 0,
            "instance_count": None,
            "area_um2": None,
        }
    )
    print_sensitivity(None)

    out = capsys.readouterr().out
    assert "status=no_movable_declarations movable_declarations=1" in out
    assert "  reason: only one ordering exists" in out
    assert "  modules_not_permuted: inc, leaf.x" in out
    assert "instance_count: as_written=335 band=none" in out
    assert "area_um2: as_written=2951.5808 band=none" in out
    assert "variants failed" not in out


def test_text_renders_the_arithmetic_table(capsys):
    """`_print_arithmetic` moved from `synthesize_cmd` into `synthesize_text`
    with this issue (the command module's file-size ratchet) and had no
    direct test before; this one pins the rendering through its new home."""
    from klayout_tools.cli import synthesize_text

    measured = {
        "instance_count": 100,
        "area_um2": 50.5,
        "delay_ns": 1.25,
        "meets_constraint": True,
        "scope": "sta",
    }
    candidates = [
        {
            "architecture": "brent-kung",
            "prefix_cells": 10,
            "logic_levels": 3,
            "disqualified_reason": None,
            "measured": measured,
        },
        {
            "architecture": "default",
            "prefix_cells": 0,
            "logic_levels": 0,
            "disqualified_reason": "unproven",
            "measured": None,
        },
    ]
    synthesize_text._print_arithmetic(
        {
            "mode": "auto",
            "requested": "auto",
            "status": "ok",
            "reason": None,
            "selected_architecture": "brent-kung",
            "adder_widths": [16],
            "candidates": candidates,
        }
    )
    first = capsys.readouterr().out
    assert "arithmetic: mode=auto requested=auto status=ok selected=brent-kung" in first
    assert "substituted $add widths: 16" in first
    assert "architecture" in first and "disqualified" in first
    assert "brent-kung" in first and "100" in first and "unproven" in first

    synthesize_text._print_arithmetic(
        {
            "mode": "explicit",
            "requested": "sklansky",
            "status": "no-wide-adders",
            "reason": "no $add cell survives elaboration",
            "selected_architecture": "default",
            "adder_widths": [],
            "candidates": [],
        }
    )
    second = capsys.readouterr().out
    assert (
        "arithmetic: mode=explicit requested=sklansky status=no-wide-adders" in second
    )
    assert "  reason: no $add cell survives elaboration" in second
