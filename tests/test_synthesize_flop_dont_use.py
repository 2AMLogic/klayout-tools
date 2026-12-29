"""`constraints.dont_use` binds flip-flop mapping (issue #11930).

`abc` never chooses a sequential cell, so the exclusion patterns that match one
are also handed to `dfflibmap` -- which is how a request selects a stronger
drive -- and `cell_exclusions` is checked against the written netlist.
Pure-function tests first, then `run_synthesize` against a stubbed Yosys, then
live Yosys on a fabricated install with a tiny liberty carrying two drive
strengths of one flop, and the issue's own reproduction on real sky130.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import post_route_sta, synthesize
from klayout_tools import synthesize_cell_exclusions as cell_exclusions
from klayout_tools.cli import synthesize_cmd
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from test_synthesize import (
    _REAL_SKY130_VARIANT,
    _abs_path,
    _append_to_library,
    _setup_dont_use_env,
    _sky130_liberty_path,
    _stub_yosys_success,
    _write_request,
)
from test_synthesize_genlib import (
    _BUF,
    _INV,
    _NAND2,
    _NOR2,
    _cell,
    _liberty,
)
from test_synthesize_genlib import (
    tmp_path as tmp_path,
)
from test_synthesize_genlib_run import _install, _request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FF_GROUP = ' ff (IQ, IQN) { next_state : "D"; clocked_on : "CK"; }'


def _flop(name: str, area: float) -> str:
    return _cell(name, area, "IQ", ("D", "CK"), output="Q", extra=_FF_GROUP)


_DFF_X1 = _flop("DFF_X1", 4.0)
_DFF_X2 = _flop("DFF_X2", 6.0)
_COMB = (_INV, _NAND2, _NOR2, _BUF)


def _write_liberty(path: Path, *cells: str) -> str:
    path.write_text(_liberty(*cells))
    return str(path)


def _no_probe() -> bool:
    raise AssertionError("dfflibmap was probed with nothing sequential to exclude")


# --------------------------------------------------------------------------- #
# Which patterns reach dfflibmap
# --------------------------------------------------------------------------- #


def test_sequential_cells_are_those_with_a_sequential_group(tmp_path):
    latch = _cell("LAT", 4.0, "IQ", ("D", "EN"), "Q", " latch (IQ, IQN) { }")
    gate = _cell("ICG", 4.0, "IQ", ("CK", "EN"), "GCK", ' statetable ("CK", "IQ") { }')
    liberty = _write_liberty(tmp_path / "x.lib", _INV, _DFF_X1, latch, gate)
    assert cell_exclusions.sequential_cell_names(liberty) == {"DFF_X1", "LAT", "ICG"}
    assert cell_exclusions.sequential_cell_names(str(tmp_path / "no.lib")) == set()


def test_only_patterns_matching_a_sequential_cell_reach_dfflibmap(tmp_path):
    liberty = _write_liberty(tmp_path / "x.lib", _INV, _DFF_X1, _DFF_X2)
    select = cell_exclusions.dfflibmap_dont_use_globs
    assert select(liberty, ("INV", "DFF_X1", "*_X?"), lambda: True) == (
        "DFF_X1",
        "*_X?",
    )
    assert select(liberty, ("DFF_X1",), lambda: False) == ()
    assert select(liberty, ("INV",), _no_probe) == ()
    assert select(liberty, (), _no_probe) == ()


@pytest.mark.parametrize(
    ("completed", "expected"),
    [
        (fake_completed(stdout=" dfflibmap [-dont_use <cell_name>] -liberty\n"), True),
        (fake_completed(stdout=" dfflibmap [-prepare] -liberty <file>\n"), False),
        (fake_completed(stdout="-dont_use\n", returncode=1), False),
        (OSError("no yosys"), False),
    ],
)
def test_the_dfflibmap_probe_reads_its_own_help(monkeypatch, completed, expected):
    def fake_run_in_group(cmd, **_kwargs):
        assert cmd == ["yosys", "-p", "help dfflibmap"]
        if isinstance(completed, Exception):
            raise completed
        return completed

    monkeypatch.setattr(synthesize, "run_in_group", fake_run_in_group)
    assert synthesize._dfflibmap_supports_dont_use() is expected


# --------------------------------------------------------------------------- #
# The report is checked against the written netlist
# --------------------------------------------------------------------------- #


def _block(*effective: str, requested: tuple[str, ...] = ()) -> dict:
    return {"requested": list(requested), "effective": list(effective)}


def test_a_netlist_that_honours_the_list_leaves_the_block_as_it_was(tmp_path):
    liberty = _write_liberty(tmp_path / "x.lib", _INV, _DFF_X1, _DFF_X2)
    block = _block("DFF_X1", requested=("DFF_X1",))
    warnings = cell_exclusions.report_sequential_exclusions(
        block,
        liberty_path=liberty,
        instance_counts={"DFF_X2": 1, "INV": 2},
        supports_dont_use=lambda: True,
    )
    assert warnings == {}
    assert block == _block("DFF_X1", requested=("DFF_X1",))


@pytest.mark.parametrize(
    ("supported", "reason"),
    [(True, "instantiates them by name"), (False, "does not support -dont_use")],
)
def test_a_surviving_sequential_cell_is_never_reported_as_excluded(
    tmp_path, supported, reason
):
    liberty = _write_liberty(tmp_path / "x.lib", _INV, _DFF_X1, _DFF_X2)
    block = _block("*_X1", "INV", requested=("*_X1", "INV"))
    warnings = cell_exclusions.report_sequential_exclusions(
        block,
        liberty_path=liberty,
        instance_counts={"DFF_X1": 1},
        supports_dont_use=lambda: supported,
    )
    assert block["effective"] == ["INV"]
    assert block["not_applied"] == [{"pattern": "*_X1", "cells": ["DFF_X1"]}]
    assert block.get("engine_supports_dfflibmap_dont_use", True) is supported
    (category, text) = *warnings, *warnings.values()
    assert category == "dont_use_not_applied"
    assert "*_X1 (DFF_X1)" in text and reason in text


def test_a_built_in_pattern_is_disclosed_without_a_warning(tmp_path):
    liberty = _write_liberty(tmp_path / "x.lib", _DFF_X1)
    block = _block("DFF_X1")
    warnings = cell_exclusions.report_sequential_exclusions(
        block,
        liberty_path=liberty,
        instance_counts={"DFF_X1": 1},
        supports_dont_use=lambda: False,
    )
    assert warnings == {}
    assert block["effective"] == []
    assert block["engine_supports_dfflibmap_dont_use"] is False


def test_only_the_unmappable_register_error_gets_the_exclusion_hint(tmp_path):
    script = tmp_path / "s.ys"
    script.write_text("dfflibmap -liberty x.lib -dont_use A* -dont_use B\nclean\n")
    error = "ERROR: FF x (type $_DFF_P_) cannot be legalized: D flip-flops"
    hint = cell_exclusions.unmappable_register_hint(error, str(script))
    assert "(A*, B)" in hint and "constraints.dont_use" in hint
    assert cell_exclusions.unmappable_register_hint("ERROR: other", str(script)) == ""
    assert cell_exclusions.unmappable_register_hint(error, str(tmp_path / "no")) == ""
    script.write_text("dfflibmap -liberty x.lib\n")
    assert cell_exclusions.unmappable_register_hint(error, str(script)) == ""


# --------------------------------------------------------------------------- #
# run_synthesize against a stubbed Yosys
# --------------------------------------------------------------------------- #

_SKY_FLOP = "sky130_fd_sc_hd__dfxtp_1"


def _stubbed_run(tmp_path, monkeypatch, dont_use: list[str], *, supported: bool):
    """A run whose fake Yosys writes a netlist holding the small flop."""
    request = _setup_dont_use_env(tmp_path, monkeypatch, {"dont_use": dont_use})
    _append_to_library(
        _sky130_liberty_path(tmp_path),
        f"    cell ({_SKY_FLOP}) {{\n      ff (IQ, IQN) {{ }}\n    }}\n",
    )
    _stub_yosys_success(
        monkeypatch,
        module_stats={
            "num_wires": 3,
            "num_cells": 1,
            "area": 20.0,
            "num_cells_by_type": {_SKY_FLOP: 1},
        },
    )
    monkeypatch.setattr(synthesize, "_dfflibmap_supports_dont_use", lambda: supported)
    report = run_synthesize(request)
    script = Path(_abs_path(report["run_script_path"], tmp_path)).read_text()
    (line,) = [x for x in script.splitlines() if x.startswith("dfflibmap ")]
    return report, line


def test_stubbed_run_without_dfflibmap_support_says_so(tmp_path, monkeypatch):
    report, line = _stubbed_run(tmp_path, monkeypatch, [_SKY_FLOP], supported=False)
    assert "-dont_use" not in line
    exclusions = report["cell_exclusions"]
    assert _SKY_FLOP not in exclusions["effective"]
    assert exclusions["engine_supports_dfflibmap_dont_use"] is False
    assert exclusions["not_applied"] == [{"pattern": _SKY_FLOP, "cells": [_SKY_FLOP]}]
    assert report["warnings"]["by_category"]["dont_use_not_applied"] == 1


def test_text_output_does_not_blame_abc_for_an_unapplied_pattern(capsys):
    exclusions = {"mode": "replace", "requested": ["A*"], "library_defaults": []}
    exclusions["effective"] = []
    exclusions["not_applied"] = [{"pattern": "A*", "cells": ["AFF"]}]
    synthesize_cmd._print_cell_exclusions({"cell_exclusions": exclusions})
    out = capsys.readouterr().out
    assert "A* NOT applied: AFF" in out and "unsupported" not in out


def test_stubbed_run_forwards_the_flop_pattern_to_dfflibmap(tmp_path, monkeypatch):
    _report, line = _stubbed_run(tmp_path, monkeypatch, [_SKY_FLOP], supported=True)
    assert line.endswith(f" -dont_use {_SKY_FLOP}")


def test_stubbed_run_with_no_sequential_pattern_is_unchanged(tmp_path, monkeypatch):
    request = _setup_dont_use_env(
        tmp_path, monkeypatch, {"dont_use": ["sky130_fd_sc_hd__o41a_*"]}
    )
    _stub_yosys_success(monkeypatch)
    monkeypatch.setattr(synthesize, "_dfflibmap_supports_dont_use", _no_probe)
    report = run_synthesize(request)
    script = Path(_abs_path(report["run_script_path"], tmp_path)).read_text()
    (line,) = [x for x in script.splitlines() if x.startswith("dfflibmap ")]
    assert "-dont_use" not in line
    assert "not_applied" not in report["cell_exclusions"]
    assert "engine_supports_dfflibmap_dont_use" not in report["cell_exclusions"]


# --------------------------------------------------------------------------- #
# Live Yosys, tiny liberty
# --------------------------------------------------------------------------- #

_REG_RTL = """\
module top(input clk, input d, input a, output y);
  reg r;
  always @(posedge clk) r <= d;
  assign y = r & a;
endmodule
"""


def _live_run(tmp_path, monkeypatch, *, rtl: str = _REG_RTL, **extra) -> dict:
    if shutil.which("yosys") is None:
        pytest.skip("yosys is not installed")
    _install(tmp_path, monkeypatch, *_COMB, _DFF_X1, _DFF_X2)
    (tmp_path / "top.v").write_text(rtl)
    if not synthesize._dfflibmap_supports_dont_use():
        pytest.skip("this yosys has no dfflibmap -dont_use")
    return run_synthesize(_request(tmp_path, **extra))


def _flops(report: dict) -> dict[str, int]:
    counts = report["instance_counts_by_type"]
    return {name: n for name, n in counts.items() if name.startswith("DFF")}


_MAPPINGS = {
    "liberty": {},
    "genlib": {"abc_genlib": True},
    "staged": {"abc_timeout_s": 120},
}


@pytest.mark.parametrize("mapping", sorted(_MAPPINGS))
@pytest.mark.parametrize("pattern", ["DFF_X1", "DFF_?1"])
def test_live_excluding_the_small_flop_selects_the_stronger_one(
    tmp_path, monkeypatch, mapping, pattern
):
    report = _live_run(
        tmp_path,
        monkeypatch,
        synthesis=_MAPPINGS[mapping],
        constraints={"dont_use": [pattern]},
    )
    assert _flops(report) == {"DFF_X2": 1}
    assert report["cell_exclusions"]["effective"] == [pattern]
    assert "not_applied" not in report["cell_exclusions"]
    netlist = Path(_abs_path(report["netlist_path"], tmp_path)).read_text()
    assert "DFF_X1" not in netlist


def test_live_without_a_flop_pattern_the_small_flop_is_still_chosen(
    tmp_path, monkeypatch
):
    report = _live_run(tmp_path, monkeypatch, constraints={"dont_use": ["NOR2"]})
    assert _flops(report) == {"DFF_X1": 1}
    script = Path(_abs_path(report["run_script_path"], tmp_path)).read_text()
    (line,) = [x for x in script.splitlines() if x.startswith("dfflibmap ")]
    assert "-dont_use" not in line


@pytest.mark.parametrize("mapping", sorted(_MAPPINGS))
def test_live_excluding_every_flop_fails_naming_the_patterns(
    tmp_path, monkeypatch, mapping
):
    with pytest.raises(SynthesizeError) as info:
        _live_run(
            tmp_path,
            monkeypatch,
            synthesis=_MAPPINGS[mapping],
            constraints={"dont_use": ["DFF_*"]},
        )
    message = str(info.value)
    assert "cannot be legalized" in message
    assert "exclusions given to dfflibmap are applied (DFF_*)" in message


def test_live_an_instantiated_excluded_flop_is_not_reported_as_excluded(
    tmp_path, monkeypatch
):
    report = _live_run(
        tmp_path,
        monkeypatch,
        rtl=(
            "module top(input clk, input d, input a, output y);\n"
            "  DFF_X1 u0 (.CK(clk), .D(d & a), .Q(y));\nendmodule\n"
        ),
        constraints={"dont_use": ["DFF_X1"]},
    )
    assert _flops(report) == {"DFF_X1": 1}
    assert report["cell_exclusions"]["effective"] == []
    assert report["cell_exclusions"]["not_applied"] == [
        {"pattern": "DFF_X1", "cells": ["DFF_X1"]}
    ]
    assert report["warnings"]["by_category"]["dont_use_not_applied"] == 1


# --------------------------------------------------------------------------- #
# Live: the issue's reproduction on sky130, then `klt sta` on the netlist
# --------------------------------------------------------------------------- #

_FANOUT_RTL = """\
module top(input clk, input d, input [63:0] a, output [63:0] y);
  reg r;
  always @(posedge clk) r <= d;
  assign y = a & {64{r}};
endmodule
"""


@pytest.mark.skipif(
    _REAL_SKY130_VARIANT is None or shutil.which("yosys") is None,
    reason="needs yosys and a real sky130_fd_sc_hd liberty",
)
@pytest.mark.parametrize(
    "pattern",
    ["sky130_fd_sc_hd__dfxtp_1", "sky130_fd_sc_hd__dfx?p_1"],
)
def test_live_sky130_reproduction_maps_a_stronger_flop(tmp_path, monkeypatch, pattern):
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "top.v").write_text(_FANOUT_RTL)
    pdk = {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"}
    request = _write_request(
        tmp_path / "request.json",
        {
            "sources": ["top.v"],
            "hdl_toplevel": "top",
            "pdk": pdk,
            "constraints": {"dont_use": [pattern]},
        },
    )
    report = run_synthesize(request)
    counts = report["instance_counts_by_type"]
    assert "sky130_fd_sc_hd__dfxtp_1" not in counts
    assert counts["sky130_fd_sc_hd__dfxtp_2"] == 1
    assert pattern in report["cell_exclusions"]["effective"]

    if os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1" or not shutil.which("openroad"):
        return  # the `klt sta` half needs OpenROAD
    netlist = _abs_path(report["netlist_path"], tmp_path)
    sta_request = tmp_path / "sta.json"
    sta_request.write_text(
        json.dumps(
            {
                "verilog": str(netlist),
                "hdl_toplevel": "top",
                "pdk": pdk,
                "constraints": {"clock_port": "clk", "clock_period_ns": 10.0},
            }
        )
    )
    assert post_route_sta.run_sta(str(sta_request))["status"] == "ok"
