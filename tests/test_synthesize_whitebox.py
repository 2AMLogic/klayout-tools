"""`(* whitebox *)` in a `klt synthesize` design (issue #10949).

A `(* whitebox *)` module of the RTL `sources` is the design's own logic.
Left marked, Yosys's `proc` and `synth` skip it and `write_verilog` leaves it
out as a boxed module: its instances stay in the netlist naming a module the
file does not define, the run reports zero cells, `--verify-equivalence`
cannot elaborate the gate side, a module-qualified `parameters` override on
the module fails, and `outputs.elaborated_design` cannot write it. Every
script that reads the sources now does so with `read_verilog -nowb` and
follows the reads with `setattr -mod -unset whitebox =A:whitebox` (a `-defer`
read's `$abstract` placeholder keeps the attribute despite `-nowb`), placed
before the declared macros' `-lib` stubs so those stay opaque whatever
attribute their file carries.

Pure script tests first (no Yosys), then live-Yosys runs on tiny hand-written
fixtures (the arithmetic probe needs a Yosys binary only; the rest also a
real standard-cell liberty).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import pdk as pdk_module
from klayout_tools import pdk_cells, synthesize
from klayout_tools._verilog_params import synthesize_source_lines
from klayout_tools.synthesize import run_synthesize
from klayout_tools.synthesize_elaborated import elaborated_script_lines
from klayout_tools.synthesize_memory import memory_evidence_script_text

_WHITEBOX = "(* whitebox *)\n"
#: The one Yosys line every `klt synthesize` read of the sources ends with.
_STRIP = "setattr -mod -unset whitebox =A:whitebox"

_SEQ = """module slice(input clk, input d, input a, output y);
  reg q;
  always @(posedge clk) q <= d;
  assign y = a ^ q;
endmodule
module top(input clk, input d, input a, output y0, output y1);
  slice u0(.clk(clk), .d(d), .a(a), .y(y0));
  slice u1(.clk(clk), .d(d), .a(a), .y(y1));
endmodule
"""

_COMB = """module slice(input a, input b, output y);
  assign y = (a ^ b) | (a & b);
endmodule
module top(input a, input b, output y0, output y1);
  slice u0(.a(a), .b(b), .y(y0));
  slice u1(.a(a), .b(b), .y(y1));
endmodule
"""

_PARAMETERISED = """module slice #(parameter W = 1)(
  input clk, input [W-1:0] d, input [W-1:0] a, output [W-1:0] y
);
  reg [W-1:0] q;
  always @(posedge clk) q <= d;
  assign y = a ^ q;
endmodule
module top(
  input clk, input [1:0] d, input [1:0] a, output [1:0] y0, output [1:0] y1
);
  slice u0(.clk(clk), .d(d), .a(a), .y(y0));
  slice u1(.clk(clk), .d(d), .a(a), .y(y1));
endmodule
"""

_ADDER = """module slice(input clk, input [7:0] a, input [7:0] b, output reg [7:0] y);
  always @(posedge clk) y <= a + b;
endmodule
module top(
  input clk,
  input [7:0] a,
  input [7:0] b,
  output [7:0] y0,
  output [7:0] y1
);
  slice u0(.a(a), .b(b), .y(y0));
  slice u1(.a(a), .b(b), .y(y1));
endmodule
"""

_BLACKBOX = """(* blackbox *)
module hardmac(input a, output y);
endmodule
module top(input a, output y0, output y1);
  hardmac u0(.a(a), .y(y0));
  hardmac u1(.a(a), .y(y1));
endmodule
"""

_MACRO_STUB = (
    "(* whitebox *)\nmodule mac(input a, output y);\n  assign y = ~a;\nendmodule\n"
)
_MACRO_TOP = """module top(input a, output y0, output y1);
  mac u0(.a(a), .y(y0));
  mac u1(.a(a), .y(y1));
endmodule
"""

_SV_COMB = """module slice(input logic a, input logic b, output logic y);
  assign y = (a ^ b) | (a & b);
endmodule
module top(input logic a, input logic b, output logic y0, output logic y1);
  slice u0(.a(a), .b(b), .y(y0));
  slice u1(.a(a), .b(b), .y(y1));
endmodule
"""


def _reads(lines: list[str]) -> list[str]:
    return [
        line for line in lines if line.startswith("read_verilog") and "-lib" not in line
    ]


def _assert_strip_precedes_stubs_and_chparam(lines: list[str]) -> None:
    """The one ordering rule every script shares: the cell library, the
    reads, the strip, the macro `-lib` stubs, `chparam`'s
    `select -assert-any`, then `hierarchy`."""
    strip = lines.index(_STRIP)
    reads = [i for i, line in enumerate(lines) if line in _reads(lines)]
    assert reads and max(reads) < strip
    stubs = [
        i
        for i, line in enumerate(lines[1:], start=1)
        if line.startswith(("read_verilog -lib ", "read_liberty -lib"))
    ]
    assert all(i > strip for i in stubs)
    if "select -assert-any $abstract\\slice" in lines:
        check = lines.index("select -assert-any $abstract\\slice")
        assert strip < check < lines.index("chparam -set W 2 slice")
    assert any(line.startswith("hierarchy -check -top top") for line in lines[strip:])


# --- script text (no Yosys) --------------------------------------------------


def test_synthesize_source_lines_keeps_flags_and_ends_with_the_strip():
    lines = synthesize_source_lines(
        ["/a/x.v", "/a/y.sv"],
        {"B": "2", "A": None},
        {"slice.W": 2},
        {"/a/x.v": ("/inc",)},
        spell=lambda path: path.removeprefix("/a/"),
    )
    assert lines == [
        "read_verilog -nowb -defer -D A -D B=2 -I/inc x.v",
        "read_verilog -nowb -sv -defer -D A -D B=2 y.sv",
        _STRIP,
    ]
    assert synthesize_source_lines(["x.v"]) == ["read_verilog -nowb x.v", _STRIP]


def test_production_script_strips_whitebox_before_macro_stubs(tmp_path):
    out = tmp_path / "synth.ys"
    synthesize._write_script(
        script_path=str(out),
        sources=["/abs/x.v"],
        hdl_toplevel="top",
        liberty_path="cells.lib",
        stats_path="out.json",
        netlist_path="out.v",
        parameters={"slice.W": 2},
        macro_inputs=(
            {"cell": "mac", "source": "verilog_blackbox", "path": "/m/mac.v"},
        ),
    )
    lines = out.read_text().splitlines()
    assert lines[:6] == [
        "read_liberty -lib cells.lib",
        "read_verilog -nowb -defer /abs/x.v",
        _STRIP,
        "read_verilog -lib /m/mac.v",
        "select -assert-any $abstract\\slice",
        "chparam -set W 2 slice",
    ]
    assert lines[6] == "hierarchy -check -top top"
    assert lines.count(_STRIP) == 1


def test_evidence_script_strips_whitebox_before_macro_stubs():
    lines = memory_evidence_script_text(
        sources=["/a/x.v"],
        hdl_toplevel="top",
        blackbox_list_path="/o/bb.txt",
        elaborated_stats_path="/o/e.json",
        pre_lowering_stats_path="/o/p.json",
        parameters={"slice.W": 2},
        macro_inputs=({"cell": "mac", "source": "lef", "path": "/m/mac.v"},),
    ).splitlines()
    _assert_strip_precedes_stubs_and_chparam(lines)
    assert _reads(lines) == ["read_verilog -nowb -defer /a/x.v"]
    assert "read_verilog -lib /m/mac.v" in lines


def test_elaborated_script_strips_whitebox_before_macro_stubs():
    for lines in elaborated_script_lines(
        sources=["/repo/rtl/top.v"],
        hdl_toplevel="top",
        liberty_path="/pdk/cells.lib",
        cells_path="/repo/.klt/run/top_elaborated_cells.il",
        elaborated_path="/repo/.klt/run/top_elaborated.json",
        parameters={"slice.W": 2},
        macro_inputs=({"cell": "mac", "source": "lef", "path": "/repo/m.v"},),
        repo_root="/repo",
        pdk_root="/pdk",
        cwd="/repo",
    )[:2]:  # the discovery and design scripts
        _assert_strip_precedes_stubs_and_chparam(lines)
        assert _reads(lines) == ["read_verilog -nowb -defer rtl/top.v"]
        assert "read_verilog -lib m.v" in lines


def test_arithmetic_probe_script_reads_nowb_and_strips_whitebox(tmp_path, monkeypatch):
    scripts: list[str] = []

    def fake_run(script_path: str, **kwargs) -> str:
        scripts.append(Path(script_path).read_text())
        Path(str(script_path).replace(".ys", ".json")).write_text(
            json.dumps({"modules": {}}), encoding="utf-8"
        )
        return ""

    monkeypatch.setattr(synthesize, "_run_yosys", fake_run)
    (tmp_path / "x.v").write_text(_WHITEBOX + _ADDER, encoding="utf-8")
    widths = synthesize._probe_add_widths(
        resolved_sources=[str(tmp_path / "x.v")],
        hdl_toplevel="top",
        output_dir=str(tmp_path / "probe"),
        min_width=8,
        parameters={"slice.W": 2},
    )
    assert widths == []
    lines = scripts[0].splitlines()
    assert lines[:4] == [
        f"read_verilog -nowb -defer {tmp_path / 'x.v'}",
        _STRIP,
        "select -assert-any $abstract\\slice",
        "chparam -set W 2 slice",
    ]
    assert lines[4] == "hierarchy -check -top top"


# --- live: the arithmetic probe (Yosys only) ---------------------------------

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)


@needs_yosys
@pytest.mark.parametrize("marked", [False, True])
def test_arithmetic_probe_sees_add_inside_whitebox_module(tmp_path, marked):
    """The adder sits in an `always` block, so the probe depends on `proc`
    lowering the module -- the pass that skips a module left marked."""
    (tmp_path / "top.v").write_text(
        (_WHITEBOX if marked else "") + _ADDER, encoding="utf-8"
    )
    widths = synthesize._probe_add_widths(
        resolved_sources=[str(tmp_path / "top.v")],
        hdl_toplevel="top",
        output_dir=str(tmp_path / "probe"),
        min_width=8,
    )
    assert widths == [8]


# --- live: the pipeline against a real liberty -------------------------------


def _find_any_cell_library() -> tuple[str, str, str, str] | None:
    """``(root, variant, cell_library, corner)`` for one installed
    standard-cell library, or ``None`` -- the search
    `tests/test_synthesize_equiv_gate.py` duplicates too."""
    result = pdk_module.list_pdks()
    for install in result["installs"]:
        for variant in install["variants"]:
            try:
                libraries = pdk_cells.list_cell_libraries(
                    variant=variant["name"], root=install["root"]
                )
            except pdk_module.PdkNotFoundError:
                continue
            for library in libraries["libraries"]:
                name = library["name"]
                nominal = library["nominal_corner"]
                prefix = f"{name}__"
                corner = (
                    nominal[len(prefix) :] if nominal.startswith(prefix) else nominal
                )
                return install["root"], variant["name"], name, corner
    return None


_REAL_CELL_LIBRARY = _find_any_cell_library()

needs_toolchain = [
    needs_yosys,
    pytest.mark.skipif(
        _REAL_CELL_LIBRARY is None,
        reason="no real standard-cell liberty resolves via list_pdks() on this machine",
    ),
]


@pytest.fixture
def cell_library(monkeypatch) -> tuple[str, str]:
    root, variant, library, corner = _REAL_CELL_LIBRARY
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    return library, corner


def _design(directory: Path, rtl: str, **extra) -> str:
    """Write ``top.v`` and its request into ``directory`` (git-marked, so the
    response's paths are repo-relative); returns the request path."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ".git").mkdir(exist_ok=True)
    (directory / "top.v").write_text(rtl, encoding="utf-8")
    return _request(directory, **extra)


def _request(directory: Path, sources: tuple[str, ...] = ("top.v",), **extra) -> str:
    _, _, library, corner = _REAL_CELL_LIBRARY
    request = {
        "sources": list(sources),
        "hdl_toplevel": "top",
        "pdk": {"cell_library": library, "corner": corner},
    }
    request.update(extra)
    path = directory / "synth.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _netlist(request_path: str, report: dict) -> str:
    run_dir = Path(request_path).parent / ".klt" / "synthesize" / report["run_id"]
    return (run_dir / "top_synth.v").read_text(encoding="utf-8")


def _module_body(netlist: str, module: str) -> str:
    match = re.search(rf"^module {module}\(.*?^endmodule", netlist, re.S | re.M)
    assert match, f"netlist does not define module {module}"
    return match.group(0)


_LIBRARY_INSTANCE = re.compile(r"^\s+[A-Za-z_][\w$]*__[A-Za-z_][\w$]* \S+ \(", re.M)


@pytest.mark.parametrize("label,body", [("sequential", _SEQ), ("combinational", _COMB)])
@needs_toolchain[0]
@needs_toolchain[1]
def test_whitebox_module_is_mapped_like_the_same_rtl_without_the_attribute(
    tmp_path, cell_library, label, body
):
    marked = run_synthesize(_design(tmp_path / "marked", _WHITEBOX + body))
    plain = run_synthesize(_design(tmp_path / "plain", body))

    assert marked["status"] == plain["status"] == "ok"
    assert marked["blackbox_modules"] == plain["blackbox_modules"] == []
    assert marked["instance_count"] == plain["instance_count"] > 0
    assert marked["area_um2"] == plain["area_um2"] > 0.0

    netlist = _netlist(str(tmp_path / "marked" / "synth.json"), marked)
    body_text = _module_body(netlist, "slice")
    assert _LIBRARY_INSTANCE.search(body_text), body_text
    assert netlist.count("slice u0") == netlist.count("slice u1") == 1
    script = (
        tmp_path
        / "marked"
        / ".klt"
        / "synthesize"
        / marked["run_id"]
        / "synth_top.run.ys"
    ).read_text()
    assert _reads(script.splitlines()) == ["read_verilog -nowb top.v"]
    assert script.count(_STRIP) == 1


@pytest.mark.parametrize(
    "label,body,engine",
    [("combinational", _COMB, "yosys"), ("sequential", _SEQ, "yosys-sequential")],
)
@needs_toolchain[0]
@needs_toolchain[1]
def test_verify_equivalence_proves_a_whitebox_repro(
    tmp_path, cell_library, label, body, engine
):
    request = _design(tmp_path, _WHITEBOX + body)
    report = run_synthesize(request, verify_equivalence=True, equiv_engine=engine)
    assert report["equivalence"]["status"] == "equivalent"
    assert report["equivalence"]["engine"] == engine


@needs_toolchain[0]
@needs_toolchain[1]
def test_module_qualified_parameter_on_a_whitebox_module_takes_effect(
    tmp_path, cell_library
):
    width1 = run_synthesize(
        _design(tmp_path / "w1", _WHITEBOX + _PARAMETERISED, parameters={"slice.W": 1})
    )
    width2 = run_synthesize(
        _design(tmp_path / "w2", _WHITEBOX + _PARAMETERISED, parameters={"slice.W": 2})
    )
    control = run_synthesize(
        _design(tmp_path / "plain", _PARAMETERISED, parameters={"slice.W": 2})
    )
    assert width1["blackbox_modules"] == width2["blackbox_modules"] == []
    assert (
        width2["instance_count"] == control["instance_count"] > width1["instance_count"]
    )
    assert width2["area_um2"] == control["area_um2"] > width1["area_um2"]


@needs_toolchain[0]
@needs_toolchain[1]
def test_elaborated_design_succeeds_on_the_sequential_repro(tmp_path, cell_library):
    root = tmp_path
    request = _design(root, _WHITEBOX + _SEQ, outputs={"elaborated_design": True})
    report = run_synthesize(request)
    assert report["status"] == "ok"
    design = json.loads((root / report["elaborated_design_path"]["path"]).read_text())[
        "modules"
    ]
    assert "whitebox" not in design["slice"]["attributes"]
    assert design["slice"]["cells"]
    assert [cell["type"] for cell in design["top"]["cells"].values()] == [
        "slice",
        "slice",
    ]


@needs_toolchain[0]
@needs_toolchain[1]
def test_blackbox_module_stays_opaque(tmp_path, cell_library):
    request = _design(tmp_path, _BLACKBOX)
    report = run_synthesize(request)
    assert report["status"] == "ok"
    assert report["blackbox_modules"] == ["hardmac"]
    netlist = _netlist(request, report)
    assert "module hardmac" not in netlist
    assert netlist.count("hardmac u0") == netlist.count("hardmac u1") == 1


@needs_toolchain[0]
@needs_toolchain[1]
def test_declared_macro_with_a_whitebox_stub_stays_opaque(tmp_path, cell_library):
    root = tmp_path
    request = _design(root, _MACRO_TOP, macros=[{"verilog_blackbox": "mac.v"}])
    (root / "mac.v").write_text(_MACRO_STUB, encoding="utf-8")
    report = run_synthesize(request)
    assert report["status"] == "ok"
    assert report["blackbox_modules"] == ["mac"]
    netlist = _netlist(request, report)
    assert "module mac" not in netlist
    assert "module top" in netlist
    script = (
        root / ".klt" / "synthesize" / report["run_id"] / "synth_top.run.ys"
    ).read_text()
    lines = script.splitlines()
    assert lines.index(_STRIP) < lines.index("read_verilog -lib mac.v")


@needs_toolchain[0]
@needs_toolchain[1]
@pytest.mark.skipif(shutil.which("sv2v") is None, reason="sv2v is not installed")
def test_sv2v_frontend_synthesizes_a_whitebox_sv_module(tmp_path, cell_library):
    root = tmp_path
    (root / "top.sv").write_text(_WHITEBOX + _SV_COMB, encoding="utf-8")
    request = _request(root, sources=("top.sv",), sv_frontend="sv2v")
    report = run_synthesize(request)
    assert report["status"] == "ok"
    assert report["blackbox_modules"] == []
    assert report["instance_count"] > 0
    assert _LIBRARY_INSTANCE.search(_module_body(_netlist(request, report), "slice"))


@needs_toolchain[0]
@needs_toolchain[1]
def test_arithmetic_substitution_sees_an_adder_inside_a_whitebox_module(
    tmp_path, cell_library
):
    request = _design(
        tmp_path,
        _WHITEBOX + _ADDER,
        arithmetic={"adders": "ripple", "min_width": 8, "verify_adders": False},
    )
    report = run_synthesize(request)
    assert report["arithmetic"]["adder_widths"] == [8]
    assert report["arithmetic"]["status"] == "ok"
    assert report["blackbox_modules"] == []
