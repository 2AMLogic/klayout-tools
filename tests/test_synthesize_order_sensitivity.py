"""Tests for `klt synthesize --order-sensitivity` -- the driver that stages
and maps seeded declaration-order permutations and reports their band
(issue #10226).

- Pure text half: `tests/test_synthesize_declaration_order.py`.
- CLI wiring, text rendering and the `--check`/inconclusive interplay:
  `tests/test_synthesize_order_sensitivity_cli.py` (which imports this
  module's helpers).
- **Stubbed-Yosys tests** run `run_synthesize` with `test_synthesize`'s own
  fake engine: the as-written run is answered by `_stub_yosys_success`, and
  every `order_sensitivity/variant_<i>/` script by a distinct fake stat
  block (or an engine error), so the band, the failure reporting and the
  "top-level figures stay the as-written run" rule are checked without a
  `yosys` binary.
- **Integration test** (`skipif` without `yosys` or a real sky130 liberty,
  exactly like `test_synthesize`'s own) runs a 24-register design whose
  mapped instance count this issue was filed from.
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import synthesize
from klayout_tools import synthesize_order_sensitivity as sensitivity
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from klayout_tools.synthesize_declaration_order import Reordering
from test_synthesize import (
    _GCD_MODULE_STATS,
    _GCD_RTL,
    _REAL_SKY130_VARIANT,
    HAVE_YOSYS,
    _base_request,
    _isolate_pdk,
    _make_pdk_install,
    _script_output_paths,
    _stub_yosys_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ONE_REG_RTL = "module gcd (input wire clk);\n    reg [7:0] only;\nendmodule\n"


def _request(
    tmp_path: Path,
    monkeypatch,
    *,
    run: str = "run",
    rtl: str | None = None,
    **overrides,
):
    """A sky130 request ``<tmp>/request_<run>.json`` whose run directory is
    pinned to ``<tmp>/<run>`` (exclusively claimed, so a test's second run
    takes another name) and whose reported paths are repo-scoped (a ``.git``
    marker makes ``tmp_path`` the repo root, as ``test_synthesize``'s own
    fixture does)."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    _isolate_pdk(monkeypatch, tmp_path)
    _make_pdk_install(tmp_path / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    (tmp_path / "gcd.v").write_text(rtl or _GCD_RTL)
    request = tmp_path / f"request_{run}.json"
    request.write_text(json.dumps(_base_request(outputs={"dir": run}, **overrides)))
    return str(request)


def _stub_variants(
    monkeypatch, *, counts: list[int] | None = None, failing=(), top: str = "gcd"
):
    """`_stub_yosys_success` for the as-written run, plus one distinct
    answer per variant script: `num_cells = 300 + index` (or `counts[
    index]`, `area = 100 * num_cells`), or a failed run for `failing`. The
    design's top module is `top`."""
    _stub_yosys_success(monkeypatch, hdl_toplevel=top)
    inner = synthesize.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[:2] == ["yosys", "-s"] and "order_sensitivity" in cmd[2]:
            index = int(re.search(r"variant_(\d+)", cmd[2]).group(1))
            if index in failing:
                return fake_completed(
                    returncode=1, stdout=f"ERROR: variant {index} rejected\n"
                )
            count = 300 + index if counts is None else counts[index]
            stats_path, netlist_path = _script_output_paths(
                cmd[2], cwd=kwargs.get("cwd")
            )
            with open(stats_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "modules": {
                            f"\\{top}": {
                                **_GCD_MODULE_STATS,
                                "num_cells": count,
                                "area": 100.0 * count,
                            }
                        }
                    },
                    handle,
                )
            with open(netlist_path, "w", encoding="utf-8") as handle:
                handle.write("// fake variant netlist\n")
            return fake_completed()
        return inner(cmd, *args, **kwargs)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)


def test_resolve_validates_the_flag_pair():
    assert sensitivity.resolve(None, None) == (None, sensitivity.DEFAULT_SEED)
    assert sensitivity.resolve(3, None) == (3, sensitivity.DEFAULT_SEED)
    assert sensitivity.resolve(3, 7) == (3, 7)
    assert sensitivity.resolve(3, -1) == (3, -1)
    assert sensitivity.DEFAULT_SEED == 0
    for n, seed in ((0, None), (-1, None), ("3", None), (2.5, None), (3, "x")):
        with pytest.raises(SynthesizeError, match="--order-sensitivity|--seed"):
            sensitivity.resolve(n, seed)


def test_band_min_median_max_and_none():
    assert sensitivity.band([]) is None
    assert sensitivity.band([5]) == {"min": 5, "median": 5, "max": 5}
    assert sensitivity.band([4, 1, 3, 2]) == {"min": 1, "median": 2.5, "max": 4}


def test_without_the_flag_the_response_has_no_sensitivity_key(tmp_path, monkeypatch):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch)

    report = run_synthesize(request)

    assert "sensitivity" not in report
    assert "sensitivity" not in run_synthesize(
        _request(tmp_path, monkeypatch, run="again"), order_seed=5
    )


def test_variants_are_measured_and_the_top_level_figures_stay(tmp_path, monkeypatch):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch, counts=[400, 300, 350])

    report = run_synthesize(request, order_sensitivity=3, order_seed=5)
    block = report["sensitivity"]

    assert (report["instance_count"], report["area_um2"]) == (335, 2951.5808)
    assert (block["n"], block["seed"]) == (3, 5)
    assert (block["status"], block["reason"]) == ("ok", None)
    assert block["movable_declarations"] == 2
    assert block["as_written"] == {"instance_count": 335, "area_um2": 2951.5808}
    assert (block["measured"], block["failed"]) == (3, 0)
    assert block["instance_count"] == {"min": 300, "median": 350, "max": 400}
    assert block["area_um2"] == {"min": 30000.0, "median": 35000.0, "max": 40000.0}
    assert [(v["index"], v["status"], v["reason"]) for v in block["variants"]] == [
        (0, "ok", None),
        (1, "ok", None),
        (2, "ok", None),
    ]
    assert [v["instance_count"] for v in block["variants"]] == [400, 300, 350]


def test_each_variant_is_a_staged_permutation_read_with_the_source_include_dir(
    tmp_path, monkeypatch
):
    from klayout_tools.synthesize_declaration_order import same_line_multiset

    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch)

    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    original = (tmp_path / "gcd.v").read_text().split("\n")
    reg_lines = [line for line in original if line.strip().startswith("reg ")]
    assert len(reg_lines) == 2
    for variant in block["variants"]:
        trial = tmp_path / "run" / "order_sensitivity" / f"variant_{variant['index']}"
        staged = (trial / "gcd.v").read_text().split("\n")
        assert same_line_multiset(original, staged)
        assert [line for line in staged if line.strip().startswith("reg ")] in (
            reg_lines,
            reg_lines[::-1],
        )
        script = (trial / "synth_gcd.ys").read_text()
        assert f"read_verilog -I{tmp_path} " in script
        assert str(trial / "gcd.v") in script
        assert variant["netlist_path"] == {
            "path": f"run/order_sensitivity/variant_{variant['index']}/gcd_synth.v",
            "scope": "repo",
        }
        assert (trial / "gcd_synth.v").is_file()


def test_a_failed_variant_is_reported_and_excluded_not_dropped(tmp_path, monkeypatch):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch, failing={1})

    report = run_synthesize(request, order_sensitivity=3)
    block = report["sensitivity"]

    assert report["status"] == "ok"
    assert block["status"] == "ok"
    assert (block["measured"], block["failed"]) == (2, 1)
    failed = block["variants"][1]
    assert failed["status"] == "failed"
    assert "variant 1 rejected" in failed["reason"]
    assert (failed["instance_count"], failed["area_um2"]) == (None, None)
    assert failed["netlist_path"] is None
    assert failed["source_path"] is not None
    assert block["instance_count"] == {"min": 300, "median": 301.0, "max": 302}


def test_every_variant_failing_leaves_no_band(tmp_path, monkeypatch):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch, failing={0, 1})

    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    assert block["status"] == "all_variants_failed"
    assert "all 2 permuted variants failed" in block["reason"]
    assert block["instance_count"] is None and block["area_um2"] is None
    assert block["as_written"] == {"instance_count": 335, "area_um2": 2951.5808}


def test_a_variant_that_is_not_a_reordering_is_a_hard_error(tmp_path, monkeypatch):
    request = _request(tmp_path, monkeypatch)
    _stub_variants(monkeypatch)
    monkeypatch.setattr(Reordering, "variant", lambda self, index: self.lines[:-1])

    with pytest.raises(SynthesizeError, match="not a reordering of 'gcd.v'"):
        run_synthesize(request, order_sensitivity=1)


def test_nothing_to_permute_reports_why_without_running(tmp_path, monkeypatch):
    scripts = _record_scripts(monkeypatch)
    single = _request(tmp_path, monkeypatch, run="single", rtl=_ONE_REG_RTL)
    _stub_variants(monkeypatch)
    block = run_synthesize(single, order_sensitivity=3)["sensitivity"]
    assert block["status"] == "no_movable_declarations"
    assert block["movable_declarations"] == 1
    assert block["variants"] == [] and block["instance_count"] is None
    assert "at least 2 are needed" in block["reason"]
    assert "gcd: 1" in block["reason"]

    missing = _request(tmp_path, monkeypatch, run="missing", hdl_toplevel="missing")
    _stub_yosys_success(monkeypatch, hdl_toplevel="missing")
    block = run_synthesize(missing, order_sensitivity=3)["sensitivity"]
    assert block["status"] == "top_module_not_found"
    assert block["movable_declarations"] == 0
    assert "declares module 'missing'" in block["reason"]
    assert not [path for path in scripts() if "order_sensitivity" in path]


def _record_scripts(monkeypatch):
    recorded = []
    inner = synthesize.run_in_group

    def spawn(cmd, **kwargs):
        if cmd[:2] == ["yosys", "-s"]:
            recorded.append(cmd[2])
        return inner(cmd, **kwargs)

    monkeypatch.setattr(synthesize, "run_in_group", spawn)
    return lambda: recorded


def test_an_unreadable_source_or_control_stats_file_is_reported_cleanly():
    with pytest.raises(SynthesizeError, match="could not read RTL source"):
        sensitivity._read_sources(("/nonexistent/top.v",))
    with pytest.raises(SynthesizeError, match="could not read stats output"):
        sensitivity._used_module_names("/nonexistent/top_stats.json", "top", {"top"})


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    _REAL_SKY130_VARIANT is None,
    reason="no real sky130_fd_sc_hd liberty resolves via list_pdks() on this machine",
)
def test_integration_real_yosys_band_brackets_reorderings(tmp_path, monkeypatch):
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    request = tmp_path / "request.json"
    (tmp_path / "top.v").write_text(_wide_rtl())
    request.write_text(json.dumps(_base_request(sources=["top.v"], hdl_toplevel="top")))

    plain = run_synthesize(str(request))
    report = run_synthesize(str(request), order_sensitivity=4, order_seed=1)
    block = report["sensitivity"]

    assert "sensitivity" not in plain
    assert (report["instance_count"], report["area_um2"]) == (
        plain["instance_count"],
        plain["area_um2"],
    )
    assert block["status"] == "ok"
    assert block["movable_declarations"] == 24
    assert block["as_written"]["instance_count"] == plain["instance_count"]
    counts = [v["instance_count"] for v in block["variants"]]
    assert len(counts) == 4 and block["failed"] == 0
    assert block["instance_count"] == {
        "min": min(counts),
        "median": statistics.median(counts),
        "max": max(counts),
    }
    assert len(set(counts)) > 1


#: The design this issue was filed from, in miniature: 24 module-level
#: single-line ``reg`` declarations whose order moves the sky130-mapped
#: instance count by several percent (measured on Yosys 0.67: 1558 as
#: written, 1560..1602 over seeded reorderings).
def _wide_rtl(count: int = 24, width: int = 12) -> str:
    ops = "+-^&|"
    header = f"""\
module top (
    input  wire        clk,
    input  wire        rst_n,
    input  wire [{width - 1}:0] a_in,
    input  wire [{width - 1}:0] b_in,
    output reg  [{width - 1}:0] y,
    output reg         done
);
"""
    declarations = "".join(f"    reg [{width - 1}:0] r{i};\n" for i in range(count))
    resets = "".join(f"            r{i} <= {width}'h0;\n" for i in range(count))
    updates = "".join(
        f"            r{i} <= (a_in {ops[i % 5]} r{(i * 7 + 3) % count}) "
        f"{ops[i % 5]} (b_in >> {i % 5}) + r{(i * 5 + 1) % count};\n"
        for i in range(count)
    )
    return (
        header
        + declarations
        + "    always @(posedge clk or negedge rst_n) begin\n"
        + "        if (!rst_n) begin\n"
        + resets
        + "        end else begin\n"
        + updates
        + "            y <= "
        + " ^ ".join(f"r{i}" for i in range(0, count, 3))
        + ";\n"
        + "            done <= r0[0] ^ r1[1];\n"
        + "        end\n    end\nendmodule\n"
    )
