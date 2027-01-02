"""Issue #8380: the SDF-path passes of ``options.sdf`` read the ports of the
module the SDF is rooted at -- the ``options.sdf.scope`` instance's module,
the DUT -- never those of ``hdl_toplevel`` (the bench), which may tie a
bit-selected DUT input off rather than expose it.

The wrapper keeps ``hdl_toplevel``'s own ports; only the SDF-path consumers
(#2363, #2984, the #1619 split, the #5769 attribution stash) move.
"""

from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner as _FakeRunner
from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_sdf as fvs
from klayout_tools import functional_verification_sdf_instance as fvsi
from klayout_tools import functional_verification_sdf_pipeline as pipeline
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)

_DUT_V = """\
module dut (sel, data, y);
  input [4:0] sel;
  input [7:0] data;
  output y;
  wire n1;
  buf u1 (n1, data[0]);
  buf u2 (y, n1);
endmodule
"""

#: Exposes `data`/`y` but ties the DUT's `sel` off, so `sel` is a
#: bit-selected input port of the SDF's root module `dut` and not of `tb`.
_BENCH_V = """\
module tb (data, y);
  input [7:0] data;
  output y;
  dut u_dut (.sel(5'd0), .data(data), .y(y));
endmodule
"""

_SDF = """\
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "dut")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "dut")
    (INSTANCE)
    (DELAY (ABSOLUTE
      (INTERCONNECT sel[0] u1.A ({sel0_delay}) ({sel0_delay}))
      (INTERCONNECT sel[1] u1.A (0.000:0.000:0.000) (0.000:0.000:0.000))
      (INTERCONNECT data[0] u1.A (0.000:0.000:0.000) (0.000:0.000:0.000))
      (INTERCONNECT u1.Z u2.A (0.000:0.000:0.000) (0.000:0.000:0.000))
    ))
  )
)
"""

_RESULTS_XML = """\
<testsuites name="results">
  <testsuite name="all" package="all">
    <property name="random_seed" value="1" />
    <testcase name="test_one" classname="test_tb" time="0.01" sim_time_ns="1.0" />
  </testsuite>
</testsuites>
"""


def _stage(
    tmp_path: Path, sel0_delay: str = "0.000:0.000:0.000"
) -> tuple[dict[str, str], list[str]]:
    (tmp_path / "dut.v").write_text(_DUT_V, encoding="utf-8")
    (tmp_path / "tb.v").write_text(_BENCH_V, encoding="utf-8")
    (tmp_path / "route.sdf").write_text(
        _SDF.format(sel0_delay=sel0_delay), encoding="utf-8"
    )
    sdf = {
        "file": str(tmp_path / "route.sdf"),
        "corner": "typ",
        "entries": "all",
        "scope": "u_dut",
    }
    return sdf, [str(tmp_path / "tb.v"), str(tmp_path / "dut.v")]


def _prepare(sdf: dict[str, str], sources: list[str], output_dir: Path):
    """Run the pipeline as the cocotb path does (bench top, cocotb bench);
    return ``(prepared, dropped counts, every annotate file's text)``."""
    output_dir.mkdir(exist_ok=True)
    counts: dict[str, int] = {}
    prepared = pipeline.prepare_sdf_annotation(
        sdf,
        engine_version="13.0",
        sources=sources,
        hdl_toplevel="tb",
        verilog_tb=None,
        parameters={},
        user_build_args=[],
        output_dir=str(output_dir),
        pre_dropped_counts=counts,
        pre_dropped_arcs={},
    )
    annotated = "\n".join(
        Path(path).read_text(encoding="utf-8") for path in prepared.sdf_paths
    )
    return prepared, counts, annotated


def test_scoped_bus_port_source_drop_reads_the_dut_ports_not_the_bench(tmp_path):
    """`sel` is tied off in the bench, so no `tb` port carries its bits; with
    `options.sdf.scope: "u_dut"` every SDF path is `dut`-relative and the
    #2984 drop must see `dut`'s bit-selected inputs -- tied off or exposed,
    each entry counted exactly once."""
    sdf, sources = _stage(tmp_path)
    prepared, counts, annotated = _prepare(sdf, sources, tmp_path / "out")

    assert counts == {fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS: 3}
    assert "sel[" not in annotated
    assert "data[0] u1.A" not in annotated
    assert "(INTERCONNECT u1.Z u2.A" in annotated
    assert prepared.sdf_paths == [
        str(tmp_path / "out" / "klt_sdf_bus_port_source_dropped.sdf")
    ]
    # the #5769 attribution stash reads the same set
    assert sdf["bus_input_ports"] == {"sel", "data"}


def test_scoped_bus_port_source_drop_keeps_a_nonzero_entry(tmp_path):
    """#2984's zero-delay-only bound is unchanged on the DUT-relative path:
    a real delay from the tied-off `sel[0]` stays in the annotation."""
    sdf, sources = _stage(tmp_path, sel0_delay="0.000:0.000:1.000")
    _, counts, annotated = _prepare(sdf, sources, tmp_path / "out")

    assert counts == {fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS: 2}
    assert "(INTERCONNECT sel[0] u1.A (0.000:0.000:1.000)" in annotated
    assert "sel[1]" not in annotated


def test_scoped_sdf_ports_leave_the_wrapper_on_the_bench_ports(tmp_path):
    """Only the SDF-path passes move to the scope module's ports; the
    #1056 wrapper still re-declares `hdl_toplevel`'s own, so cocotb's
    `dut.<port>` handles keep resolving."""
    sdf, sources = _stage(tmp_path)
    prepared, _, _ = _prepare(sdf, sources, tmp_path / "out")

    wrapper = (tmp_path / "out" / "klt_sdf_dut_wrapper.v").read_text(encoding="utf-8")
    assert "  input [7:0] data" in wrapper
    assert "  output y" in wrapper
    assert "sel" not in wrapper
    assert "  tb klt_sdf_dut (" in wrapper
    assert prepared.build_hdl_toplevel == fv.SDF_WRAPPER_MODULE


def test_sdf_scope_ports_fall_back_to_the_toplevel_ports(tmp_path):
    """Without a scope, with a scope no instance resolves, or with a scope
    module whose header cannot be parsed, the SDF-path passes get exactly
    the `hdl_toplevel` ports they always read -- never a new refusal."""
    _, sources = _stage(tmp_path)
    bench_ports = fvs._parse_toplevel_ports(sources, "tb")

    assert fvsi._sdf_scope_and_ports(sources, "tb", None, bench_ports) == (
        "tb",
        bench_ports,
    )
    assert fvsi._sdf_scope_and_ports(sources, "tb", "nosuch", bench_ports) == (
        "tb",
        bench_ports,
    )
    assert fvsi._sdf_scope_and_ports(sources, "tb", "u_dut", bench_ports) == (
        "dut",
        [
            ("input", "[4:0]", "sel"),
            ("input", "[7:0]", "data"),
            ("output", "", "y"),
        ],
    )

    (tmp_path / "mixed.v").write_text(
        "module mixed (input wire [1:0] a, b);\n  input b;\nendmodule\n",
        encoding="utf-8",
    )
    (tmp_path / "mtb.v").write_text(
        "module mtb (x);\n"
        "  input x;\n"
        "  mixed u_mixed (.a(2'b00), .b(1'b0));\n"
        "endmodule\n",
        encoding="utf-8",
    )
    mixed_sources = [str(tmp_path / "mtb.v"), str(tmp_path / "mixed.v")]
    mtb_ports = fvs._parse_toplevel_ports(mixed_sources, "mtb")
    with pytest.raises(FunctionalVerificationError, match="mixes ANSI"):
        fvs._parse_toplevel_ports(mixed_sources, "mixed")
    assert fvsi._sdf_scope_and_ports(mixed_sources, "mtb", "u_mixed", mtb_ports) == (
        "mtb",
        mtb_ports,
    )


def test_run_scoped_bus_port_source_drop_reports_the_dut_sourced_entries(
    tmp_path, monkeypatch
):
    """End to end on the cocotb path: the tied-off `sel[i]` entries land in
    `environment.sdf.dropped` under the #2984 class, next to the exposed
    `data[0]` one, with no new report field."""
    sdf, sources = _stage(tmp_path)
    (tmp_path / "test_tb.py").write_text("# stub\n", encoding="utf-8")
    runner = _FakeRunner(_RESULTS_XML)
    monkeypatch.setattr(
        fv,
        "_import_runner",
        lambda: types.SimpleNamespace(get_runner=lambda name: runner),
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.1.0")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "icarus",
                "sources": sources,
                "hdl_toplevel": "tb",
                "testbench": {"module": "test_tb", "testcase": None},
                "options": {"sdf": sdf},
            }
        ),
        encoding="utf-8",
    )

    report = run_functional_verification(str(request))

    assert report["status"] == "pass"
    environment = report["environment"]["sdf"]
    assert environment["scope"] == "u_dut"
    assert environment["dropped"] == {
        fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS: {
            "count": 3,
            "reason": fv.SDF_BENIGN_DIAGNOSTIC_REASONS[
                fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS
            ],
        }
    }


_FANOUT_CELLS_V = """\
module klt_buf (input wire in, output wire out);
  assign out = in;
  specify
    (in => out) = (0.0, 0.0);
  endspecify
endmodule
"""

#: The tied-off `sel[0]` fans out to two cells: #5705's one-modpath-per-
#: port-net cap makes Icarus reject all but the last-declared load.
_FANOUT_DUT_V = """\
module dut (sel, data, y);
  input [4:0] sel;
  input [7:0] data;
  output y;
  wire n1, n2, n3;
  klt_buf u1 (.in(sel[0]), .out(n1));
  klt_buf u2 (.in(sel[0]), .out(n2));
  klt_buf u3 (.in(data[0]), .out(n3));
  klt_buf u4 (.in(n3), .out(y));
endmodule
"""

_FANOUT_SDF = """\
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "dut")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "dut")
    (INSTANCE)
    (DELAY (ABSOLUTE
      (INTERCONNECT sel[0] u1.in (0.000:0.000:0.000) (0.000:0.000:0.000))
      (INTERCONNECT sel[0] u2.in (0.000:0.000:0.000) (0.000:0.000:0.000))
      (INTERCONNECT data[0] u3.in (0.000:0.000:0.000) (0.000:0.000:0.000))
      (INTERCONNECT u3.out u4.in (0.000:0.000:0.000) (0.000:0.000:0.000))
    ))
  )
)
"""


def _run_raw_icarus(build_sources: list[str], top: str, tmp_path: Path) -> str:
    """Compile and run what the cocotb path hands ``iverilog`` -- both
    elaboration roots, the annotation flags, ``-T typ`` -- with no cocotb
    involved: the annotation itself is the subject. Returns the transcript."""
    vvp_out = tmp_path / "sim.vvp"
    build = subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-T",
            "typ",
            "-s",
            top,
            *fv.SDF_BUILD_ARGS,
            "-o",
            str(vvp_out),
            *build_sources,
        ],
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stderr[-400:]
    sim = subprocess.run(["vvp", str(vvp_out)], capture_output=True, text=True)
    return sim.stdout + sim.stderr


@SKIP_NO_ICARUS
def test_real_icarus_scoped_tied_off_bus_input_annotates_cleanly(tmp_path):
    """Issue #8380 on real Icarus, cocotb-free: the artifacts the pipeline
    produces for a scoped run whose DUT ports differ from the bench's carry
    no ``SDF ERROR``. The control is what the pre-fix pipeline handed Icarus
    -- the drop keyed on the bench's ports alone -- which still trips
    ``Could not find intermodpath!`` on the tied-off ``sel[0]``: that pins
    the mechanism the fix removes, rather than only the count."""
    for name, text in (
        ("cells.v", _FANOUT_CELLS_V),
        ("dut.v", _FANOUT_DUT_V),
        ("tb.v", _BENCH_V),
        ("route.sdf", _FANOUT_SDF),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    sources = [str(tmp_path / name) for name in ("cells.v", "tb.v", "dut.v")]
    sdf = {
        "file": str(tmp_path / "route.sdf"),
        "corner": "typ",
        "entries": "all",
        "scope": "u_dut",
    }
    prepared, counts, _ = _prepare(sdf, sources, tmp_path / "out")
    assert counts == {fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS: 3}
    assert "SDF ERROR" not in _run_raw_icarus(
        prepared.sources, prepared.build_hdl_toplevel, tmp_path
    )

    pre_fix = fvs._drop_sdf_zero_delay_bus_port_source_interconnects(
        sdf["file"], {"data"}
    )
    assert pre_fix is not None and pre_fix[1] == 1
    control = tmp_path / "pre_fix.sdf"
    control.write_text(pre_fix[0], encoding="utf-8")
    shim = tmp_path / "pre_fix_annotate.v"
    fvs._write_sdf_annotate_shim(
        str(shim),
        sdf_paths=[str(control)],
        scope="klt_sdf_dut_wrapper.klt_sdf_dut.u_dut",
    )
    transcript = _run_raw_icarus(
        [*sources, prepared.sources[-2], str(shim)],
        prepared.build_hdl_toplevel,
        tmp_path,
    )
    assert "Could not find intermodpath!" in transcript


_COLLIDE_CELLS_V = """\
module inv (a, y);
  input a;
  output y;
  assign y = ~a;
  specify
    (a => y) = 0.1;
  endspecify
endmodule
module diode (d);
  input d;
endmodule
"""

_COLLIDE_DUT_V = """\
module dut (sel, y);
  input [3:0] sel;
  output y;
  inv u1 (.a(sel[2]), .y(y));
  diode u_d (.d(sel[2]));
endmodule
"""

#: The bench reuses the instance name `u1` for a physical-only diode.
_COLLIDE_BENCH_V = """\
module tb (s, y);
  input [3:0] s;
  output y;
  dut u_dut (.sel(s), .y(y));
  diode u1 (.d(y));
endmodule
"""

_COLLIDE_SDF = """\
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "dut")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "dut")
    (INSTANCE)
    (DELAY (ABSOLUTE
      (INTERCONNECT sel[2] u1.a (0.000:0.000:0.000) (0.000:0.000:0.000))
      (INTERCONNECT sel[2] u_d.d (0.000:0.000:0.000) (0.000:0.000:0.000))
    ))
  )
)
"""


def test_physical_only_pass_attributes_arcs_to_the_scope_module_not_the_bench(tmp_path):
    """The bench's physical-only `u1` must not make the DUT's active `u1`
    inverter arc a physical-only drop: the physical-only set is read from the
    same (scope) module as the ports. Matching counts would hide a swap, so
    check which arc each class holds."""
    for name, text in (
        ("cells.v", _COLLIDE_CELLS_V),
        ("dut.v", _COLLIDE_DUT_V),
        ("tb.v", _COLLIDE_BENCH_V),
        ("route.sdf", _COLLIDE_SDF),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    sdf = {
        "file": str(tmp_path / "route.sdf"),
        "corner": "typ",
        "entries": "all",
        "scope": "u_dut",
    }
    sources = [str(tmp_path / n) for n in ("tb.v", "dut.v", "cells.v")]
    out = tmp_path / "out"
    _, counts, annotated = _prepare(sdf, sources, out)

    physical = (out / "klt_sdf_physical_only_dropped.sdf").read_text(encoding="utf-8")
    # that file is the SDF *after* the pass: the DUT diode's arc is gone,
    # the active DUT inverter's arc (bench-name collision) survives
    assert "sel[2] u_d.d" not in physical
    assert "sel[2] u1.a" in physical
    assert counts == {
        fv.SDF_PHYSICAL_ONLY_DROPPED_CLASS: 1,
        fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS: 1,
    }
    assert "u_d.d" not in annotated
    assert "u1.a" not in annotated  # then dropped as an ordinary bus-source arc
