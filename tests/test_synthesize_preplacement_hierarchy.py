"""Live pre-placement repair of hierarchical and hard-macro designs (#11118).

Needs Yosys, OpenROAD and the Sky130 PDK; skips without them. Each design has
a reset registered inside it, so the reset net needs repair and its registers
are not top-level ports: only their hierarchical names pair them in the proof.
"""

# ruff: noqa: F401, F811  (imported pytest fixture is used as a test argument)

import json

import pytest

from klayout_tools import synthesize
from klayout_tools import synthesize_preplacement_verify as verify
from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_preplacement_netlist import Library, read_flat_netlist
from test_synthesize_preplacement import sky130_views

# One level of hierarchy, no latch (the reproduction in the issue).
_ONE_LEVEL = """
module top(input clk, input rst_n, input en, input [127:0] d,
           output [127:0] q, output f);
  bank u_bank(.clk(clk), .rst_n(rst_n), .d(d), .q(q), .f(f));
endmodule
module bank(input clk, input rst_n, input [127:0] d,
            output reg [127:0] q, output reg f);
  reg r0, rsync_n;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) {rsync_n, r0} <= 0; else {rsync_n, r0} <= {r0, 1'b1};
  always @(posedge clk or negedge rsync_n)
    if (!rsync_n) q <= 0; else q <= d ^ {q[0], q[127:1]};
  always @(negedge clk or negedge rsync_n)
    if (!rsync_n) f <= 0; else f <= ^q;
endmodule
"""

# Two levels, with generate-block instance names (`g[0].u_bank`). `_GATE` is
# replaced by the bank's clock: the plain one, or a latch clock gate.
_TWO_LEVELS = """
module top(input clk, input rst_n, input en, input [127:0] d,
           output [127:0] q, output [1:0] f);
  cluster u_cluster(.clk(clk), .rst_n(rst_n), .en(en), .d(d), .q(q), .f(f));
endmodule
module cluster(input clk, input rst_n, input en, input [127:0] d,
               output [127:0] q, output [1:0] f);
  reg r0, rsync_n;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) {rsync_n, r0} <= 0; else {rsync_n, r0} <= {r0, 1'b1};
  genvar i;
  generate for (i = 0; i < 2; i = i + 1) begin : g
    bank u_bank(.clk(clk), .rst_n(rsync_n), .en(en), .d(d[64*i +: 64]),
                .q(q[64*i +: 64]), .f(f[i]));
  end endgenerate
endmodule
module bank(input clk, input rst_n, input en, input [63:0] d,
            output reg [63:0] q, output reg f);
  wire gclk;
  _GATE
  always @(posedge gclk or negedge rst_n)
    if (!rst_n) q <= 0; else q <= d ^ {q[0], q[63:1]};
  always @(negedge clk or negedge rst_n)
    if (!rst_n) f <= 0; else f <= ^q;
endmodule
"""

_LATCH_GATE = """wire le;
  sky130_fd_sc_hd__dlxtn_1 u_latch(.D(en), .GATE_N(clk), .Q(le));
  assign gclk = clk & le;"""

_MACRO_LEF = """VERSION 5.7 ;
MACRO hard_macro
  CLASS BLOCK ;
  SIZE 20.0 BY 10.0 ;
  PIN D
    DIRECTION INPUT ;
    PORT
      LAYER met2 ;
        RECT 1.0 1.0 1.5 1.5 ;
    END
  END D
  PIN Q
    DIRECTION OUTPUT ;
    PORT
      LAYER met2 ;
        RECT 2.0 1.0 2.5 1.5 ;
    END
  END Q
END hard_macro
END LIBRARY
"""

_MACRO_LIB = """library (hard_macro) {
  cell (hard_macro) {
    area : 200.0 ;
    pin (D) { direction : input; }
    pin (Q) { direction : output; }
  }
}
"""


def _synthesize(directory, rtl, *, repair=None, **request):
    """Run `klt synthesize` with repair on ``rtl``; return the stage record."""
    (directory / "d.v").write_text(rtl)
    path = directory / "request.json"
    path.write_text(
        json.dumps(
            {
                "sources": ["d.v"],
                "hdl_toplevel": "top",
                "pdk": {"name": "sky130A", "cell_library": "sky130_fd_sc_hd"},
                "constraints": {"clocks": [{"port": "clk", "period_ns": 20}]},
                "preplacement_repair": {"enabled": True, **(repair or {})},
                **request,
            }
        )
    )
    return synthesize.run_synthesize(str(path))["preplacement_repair"]


def _published(directory):
    (netlist,) = directory.glob(".klt/synthesize/run-*/top_preplacement.v")
    return netlist


@pytest.mark.parametrize(
    ("net", "macro"), [("bus", False), ("mid", False), ("bus", True)]
)
def test_published_port_feedthrough(tmp_path, sky130_views, net, macro):
    macro_port = ", output m" if macro else ""
    macro_instance = f"hard_macro u_mem(.D({net}[0]), .Q(m));" if macro else ""
    rtl = f"""
module top(input clk, input rst_n, input [3:0] in_i, input [127:0] d,
           output [127:0] q, output [3:0] y_o, output [3:0] z_o{macro_port});
  wire [3:0] {net};
  pass u_pass(.p(in_i), .q({net}));
  sink u_sink(.d({net}), .y(y_o));
  assign z_o = {net};
  {macro_instance}
  bank u_bank(.clk(clk), .rst_n(rst_n), .d(d), .q(q));
endmodule
module pass(input [3:0] p, output [3:0] q);
  assign q = p;
endmodule
module sink(input [3:0] d, output [3:0] y);
  assign y = ~d;
endmodule
module bank(input clk, input rst_n, input [127:0] d, output reg [127:0] q);
  reg r0, rsync_n;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) {{rsync_n, r0}} <= 0; else {{rsync_n, r0}} <= {{r0, 1'b1}};
  always @(posedge clk or negedge rsync_n)
    if (!rsync_n) q <= 0; else q <= d ^ {{q[0], q[127:1]}};
endmodule
"""
    macros = []
    libraries = [sky130_views[0]]
    if macro:
        (tmp_path / "macro.lef").write_text(_MACRO_LEF)
        (tmp_path / "macro.lib").write_text(_MACRO_LIB)
        libraries.append(str(tmp_path / "macro.lib"))
        macros = [{"lef": "macro.lef", "lib": {"default": "macro.lib"}}]
    stage = _synthesize(
        tmp_path, rtl, repair={"structural_fallback": macro}, macros=macros
    )
    assert stage["status"] == "repaired"
    proof = stage["verification"]["equivalence"]
    assert proof["status"] == ("inconclusive" if macro else "equivalent")
    flat = read_flat_netlist(_published(tmp_path), Library(libraries))
    for bit in range(4):
        source = f"in_i[{bit}]"
        assert flat.ports[source] == source
        assert flat.ports[f"z_o[{bit}]"] == source
        assert any(
            name.startswith("u_sink/") and pins.get("A") == source
            for name, pins in flat.pins.items()
        )
    if macro:
        assert flat.pins["u_mem"]["D"] == "in_i[0]"


@pytest.mark.parametrize(
    "rtl",
    [
        pytest.param(_ONE_LEVEL, id="one-level"),
        pytest.param(
            _TWO_LEVELS.replace("_GATE", "assign gclk = clk;"), id="two-levels"
        ),
        pytest.param(
            _TWO_LEVELS.replace("_GATE", _LATCH_GATE), id="two-levels-latch-gate"
        ),
    ],
)
def test_a_hierarchical_design_is_proven_and_published(tmp_path, sky130_views, rtl):
    stage = _synthesize(tmp_path, rtl)

    assert stage["status"] == "repaired"
    checks = stage["verification"]
    assert checks["equivalence"]["status"] == "equivalent"
    assert "accepted_on" not in checks["equivalence"]
    assert checks["connectivity"]["inserted_buffers"] > 0
    assert checks["deltas"]["timing"]["worst_arrival_ns"]["delta"] < 0
    assert _published(tmp_path).is_file()


@pytest.mark.parametrize(
    ("fallback", "message"),
    [
        (False, "did not reach a verdict|NOT equivalent"),
        (True, "did not reproduce|NOT equivalent"),
    ],
)
def test_an_altered_export_of_a_hierarchical_design_is_rejected(
    tmp_path, sky130_views, fallback, message
):
    _synthesize(tmp_path, _ONE_LEVEL)
    published = _published(tmp_path)
    text = published.read_text()
    altered = text.replace("sky130_fd_sc_hd__xor2_1", "sky130_fd_sc_hd__and2_1", 1)
    assert altered != text
    candidate = published.with_name("altered.v")
    candidate.write_text(altered)

    # Here the solver finds a difference that the replay does not reproduce, so
    # the engine says `inconclusive`: the fallback must not accept that either.
    with pytest.raises(SynthesizeError, match=message):
        verify._prove_equivalent(
            published.with_name("top_synth.v"),
            candidate,
            top="top",
            liberty_path=sky130_views[0],
            macro_inputs=[],
            timeout_s=None,
            separator="/",
            structural_fallback=fallback,
        )


def test_a_macro_design_publishes_only_with_the_fallback(tmp_path, sky130_views):
    (tmp_path / "macro.lef").write_text(_MACRO_LEF)
    (tmp_path / "macro.lib").write_text(_MACRO_LIB)
    rtl = _ONE_LEVEL.replace("output f);\n  bank", "output f, output m);\n  bank")
    rtl = rtl.replace(
        ".q(q), .f(f));\n", ".q(q), .f(f));\n  hard_macro u_mem(.D(f), .Q(m));\n"
    )
    macros = [{"lef": "macro.lef", "lib": {"default": "macro.lib"}}]

    with pytest.raises(SynthesizeError, match="declared blackbox with no logic model"):
        _synthesize(tmp_path, rtl, macros=macros)
    assert not list(tmp_path.glob(".klt/synthesize/run-*/top_preplacement.v"))

    stage = _synthesize(
        tmp_path, rtl, repair={"structural_fallback": True}, macros=macros
    )

    assert stage["status"] == "repaired"
    proof = stage["verification"]["equivalence"]
    assert proof["status"] == "inconclusive"
    assert proof["accepted_on"] == ["connectivity", "scope"]
    assert "hard_macro" in proof["reason"]
    assert "Equivalence was NOT proven" in stage["disclosure"]
    assert _published(tmp_path).is_file()
