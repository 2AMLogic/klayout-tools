"""Netlists whose instances carry ``#(...)`` parameter overrides (issue #11854).

OpenSTA's Verilog reader rejects the form, so ``klt sta`` and
``klt place-and-route`` hand OpenROAD a derived copy and record what it
dropped. The supplied netlist is never modified.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from klayout_tools.openroad_verilog import engine_netlist, strip_parameter_overrides
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_verify import check_sta_report, rerun_sta_report
from klayout_tools.synthesize import check_synthesize_report, run_synthesize
from klayout_tools.synthesize_constrained_timing import constrained_timing_fields
from test_place_and_route import (
    _setup_success_env as _setup_pnr_env,
)
from test_place_and_route import (
    _stub_openroad_success as _stub_pnr_success,
)
from test_post_route_sta import (
    _LIVE_ONLY,
    _setup_verilog_success_env,
    _sta_script_text,
    _stub_openroad_success,
    _write,
    _write_request,
)
from test_synthesize import _REAL_SKY130_VARIANT, HAVE_YOSYS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# The shape `write_verilog -noattr` gives instances of a parameterised black box.
_NETLIST = r"""module top(clk, a, b, y, z, w);
  input clk;
  input a;
  input b;
  output y;
  output z;
  output w;
  wire r0;
  wire r1;
  ram #(
    .P(32'sd4),
    .S("a)#(\"b")
  ) u0 (
    .clk(clk),
    .a(a),
    .y(r0)
  );
  ram #(
    .P(-32'sd9)
  ) \u1.x[0]  (
    .clk(clk),
    .a(b),
    .y(r1)
  );
  ram u2 (
    .clk(clk),
    .a(a),
    .y(w)
  );
  sky130_fd_sc_hd__dfxtp_1 _0_ (
    .CLK(clk),
    .D(r0),
    .Q(y)
  );
  sky130_fd_sc_hd__dfxtp_1 _1_ (
    .CLK(clk),
    .D(r1),
    .Q(z)
  );
endmodule
"""

_REMOVED = [
    {
        "module": "top",
        "instance": "u0",
        "cell": "ram",
        "parameters": [
            {"name": "P", "value": "32'sd4"},
            {"name": "S", "value": r'"a)#(\"b"'},
        ],
    },
    {
        "module": "top",
        "instance": "u1.x[0]",
        "cell": "ram",
        "parameters": [{"name": "P", "value": "-32'sd9"}],
    },
]

_CONSTRAINTS = {"clock_port": "clk", "clock_period_ns": 10}


def _sha256(path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


# -- the text rewrite -------------------------------------------------------- #


def test_only_the_override_blocks_change():
    text, removed = strip_parameter_overrides(_NETLIST)

    assert removed == _REMOVED
    expected = _NETLIST.replace(
        """#(
    .P(32'sd4),
    .S("a)#(\\"b")
  )""",
        " \n\n\n",
    ).replace(
        """#(
    .P(-32'sd9)
  )""",
        " \n\n",
    )
    assert text == expected
    # Line numbers in an engine diagnostic still match the supplied netlist.
    assert text.count("\n") == _NETLIST.count("\n")
    assert strip_parameter_overrides(text) == (text, [])


@pytest.mark.parametrize(
    "statement, instances, parameters",
    [
        pytest.param(
            "ram#(.P(1))u0(.a(a));",
            ["u0"],
            [("P", "1")],
            id="no-whitespace",
        ),
        pytest.param(
            'ram #(4, "x)") u0 (.a(a));',
            ["u0"],
            [(None, "4"), (None, '"x)"')],
            id="positional",
        ),
        pytest.param(
            "ram #(.A({4'h1, 4'h2}), .B($clog2(8)), .E()) u0 (.a(a));",
            ["u0"],
            [("A", "{4'h1, 4'h2}"), ("B", "$clog2(8)"), ("E", "")],
            id="nested-brackets",
        ),
        pytest.param(
            "\\my.ram  #(.\\P$ (2)) \\u#0  (.a(a));",
            ["u#0"],
            [("P$", "2")],
            id="escaped-names",
        ),
        pytest.param(
            "ram #(.P(2)) u0 [1:0] (.a(a)), u1 (.a(b));",
            ["u0", "u1"],
            [("P", "2")],
            id="array-and-list",
        ),
    ],
)
def test_override_forms(statement, instances, parameters):
    netlist = f"module top(input a, input b);\n  {statement}\nendmodule\n"

    text, removed = strip_parameter_overrides(netlist)

    assert [entry["instance"] for entry in removed] == instances
    for entry in removed:
        assert [(p["name"], p["value"]) for p in entry["parameters"]] == parameters
    assert "#(" not in text.replace("\\u#0", "")
    # Instance connections and names are untouched.
    assert text[text.index(instances[0]) :] == netlist[netlist.index(instances[0]) :]


@pytest.mark.parametrize(
    "netlist",
    [
        pytest.param(
            "module top(input a);\n  buf_1 u0 (.a(a));\nendmodule\n", id="plain"
        ),
        pytest.param("// ram #(.P(1)) u0 (\nmodule top; endmodule\n", id="line"),
        pytest.param("/* ram #(.P(1)) u0 ( */\nmodule top; endmodule\n", id="block"),
        pytest.param(
            'module top;\n  initial $display("ram #(.P(1)) u0 (");\nendmodule\n',
            id="string",
        ),
        pytest.param(
            '(* note = "a*) ram #(.P(1)) u0 (" *)\nmodule top; endmodule\n',
            id="attribute",
        ),
        pytest.param(
            "module top;\n  wire \\ram#(1)x ;\nendmodule\n", id="escaped-identifier"
        ),
        pytest.param(
            "module top(input a, output y);\n  and #(1) g0 (y, a, a);\nendmodule\n",
            id="gate-delay",
        ),
        pytest.param(
            "module top #(parameter W = 1) (input a);\nendmodule\n", id="module-header"
        ),
        pytest.param(
            "module top;\n  initial begin #(5) check(q); end\nendmodule\n",
            id="statement-delay",
        ),
        pytest.param(
            "module top;\n  ram #(.P(1) u0 (.a(a));\nendmodule\n", id="unbalanced"
        ),
    ],
)
def test_other_text_is_not_rewritten(netlist):
    assert strip_parameter_overrides(netlist) == (netlist, [])


def test_module_is_named_per_hierarchy_level():
    netlist = (
        "module leaf(input a);\n  ram #(.P(1)) u0 (.a(a));\nendmodule\n"
        "module top(input a);\n  ram #(.P(2)) u0 (.a(a));\nendmodule\n"
    )

    _, removed = strip_parameter_overrides(netlist)

    assert [(e["module"], e["instance"]) for e in removed] == [
        ("leaf", "u0"),
        ("top", "u0"),
    ]


# -- the derived file -------------------------------------------------------- #


def test_netlist_without_overrides_is_read_as_supplied(tmp_path):
    netlist = tmp_path / "top.v"
    netlist.write_text("module top; // ram #(.P(1)) u0 (\nendmodule\n")

    result = engine_netlist(str(netlist), str(tmp_path / "work"), error_cls=ValueError)

    assert (result.path, result.removed) == (str(netlist), [])
    assert result.report_fields(lambda path: {"path": path}) == {}
    assert not (tmp_path / "work").exists()


def test_derived_copy_keeps_every_other_byte(tmp_path):
    netlist = tmp_path / "top.v"
    supplied = b"// \xff\r\nmodule top;\r\n  ram #(.P(1)) u0 ();\r\nendmodule\r\n"
    netlist.write_bytes(supplied)

    result = engine_netlist(str(netlist), str(tmp_path / "work"), error_cls=ValueError)

    assert result.path == str(tmp_path / "work" / "top.engine.v")
    derived = tmp_path / "work" / "top.engine.v"
    assert derived.read_bytes() == supplied.replace(b"#(.P(1))", b" ")
    assert netlist.read_bytes() == supplied
    record = result.report_fields(lambda path: {"scope": "test"})["engine_netlist"]
    assert record["content_hash"] == _sha256(derived)
    assert record["scope"] == "test"


def test_unreadable_netlist_raises_the_callers_error(tmp_path):
    with pytest.raises(PostRouteStaError, match="could not prepare the netlist"):
        engine_netlist(
            str(tmp_path / "missing.v"), str(tmp_path), error_cls=PostRouteStaError
        )


# -- klt sta (stubbed engine) ------------------------------------------------ #


def test_sta_reads_the_derived_copy_and_records_it(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, macros=[{"cell": "ram"}]
    )
    supplied = tmp_path / "top.v"
    _write(supplied, _NETLIST)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    derived = tmp_path / ".klt" / "sta" / "top.engine.v"
    assert f"read_verilog {derived}" in _sta_script_text(tmp_path)
    assert derived.read_text() == strip_parameter_overrides(_NETLIST)[0]
    assert supplied.read_text() == _NETLIST
    assert report["provenance"]["input"]["content_hash"] == _sha256(supplied)
    record = report["engine_netlist"]
    assert set(record) == {
        "path",
        "scope",
        "content_hash",
        "removed_parameter_overrides",
    }
    assert record["content_hash"] == _sha256(derived)
    assert record["removed_parameter_overrides"] == _REMOVED
    assert report["blackboxed_cells"] == [{"cell": "ram"}]


def test_sta_without_overrides_reads_the_supplied_netlist(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    assert f"read_verilog {tmp_path / 'top.v'}" in _sta_script_text(tmp_path)
    assert "engine_netlist" not in report
    assert not (tmp_path / ".klt" / "sta" / "top.engine.v").exists()


def test_sta_check_and_relocated_rerun_match(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _write(tmp_path / "top.v", _NETLIST)
    _stub_openroad_success(monkeypatch)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(run_sta(request_path)))

    assert check_sta_report(str(report_path), request_path)["status"] == "match"
    rerun = rerun_sta_report(
        str(report_path), request_path, work_dir=str(tmp_path / "elsewhere")
    )
    assert rerun["status"] == "match", rerun["drift"]


def test_sta_engine_error_does_not_leak_the_derived_path(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _write(tmp_path / "top.v", _NETLIST)
    derived = tmp_path / ".klt" / "sta" / "top.engine.v"

    def fail(*args, **kwargs):
        raise PostRouteStaError(f"[ERROR STA-0171] {derived} line 9, syntax error")

    monkeypatch.setattr("klayout_tools.post_route_sta.run_openroad", fail)

    with pytest.raises(PostRouteStaError, match="line 9") as excinfo:
        run_sta(request_path)

    assert str(tmp_path) not in str(excinfo.value)


# -- klt synthesize's mapped-netlist STA ------------------------------------- #


@pytest.mark.parametrize("copied", [True, False])
def test_constrained_timing_names_what_sta_did_not_see(tmp_path, monkeypatch, copied):
    sta_report = {
        "geometry_source": "netlist_estimate",
        "worst_slack_ns": 1.0,
        "worst_hold_slack_ns": 0.5,
        "timing_status": "met",
        "multicycle_paths": [],
    }
    if copied:
        sta_report["engine_netlist"] = {"removed_parameter_overrides": _REMOVED}
    monkeypatch.setattr(
        "klayout_tools.post_route_sta.run_sta", lambda *args, **kwargs: sta_report
    )

    timing = constrained_timing_fields(
        {"clocks": [{"port": "clk", "period_ns": 2.0}]},
        netlist_path=str(tmp_path / "top_synth.v"),
        hdl_toplevel="top",
        cell_library="sky130_fd_sc_hd",
        corner="tt_025C_1v80",
        sta_macros=[],
        pdk_variant=None,
        pdk_root=None,
    )["constrained_timing"]

    assert timing.get("removed_parameter_overrides") == (_REMOVED if copied else None)


# -- klt place-and-route (stubbed engine) ------------------------------------ #


def test_place_and_route_reads_the_derived_copy(tmp_path, monkeypatch):
    request_path = _setup_pnr_env(
        tmp_path, monkeypatch, hdl_toplevel="top", target_stage="floorplan"
    )
    supplied = tmp_path / "gcd_synth.v"
    _write(supplied, _NETLIST)
    _stub_pnr_success(monkeypatch)

    report = run_place_and_route(request_path)

    out_dir = tmp_path / ".klt" / "place-and-route"
    derived = out_dir / "gcd_synth.engine.v"
    script = (out_dir / "pnr_top_floorplan.tcl").read_text()
    assert f"read_verilog {derived}" in script
    assert supplied.read_text() == _NETLIST
    assert report["provenance"]["input"]["content_hash"] == _sha256(supplied)
    assert report["engine_netlist"]["content_hash"] == _sha256(derived)
    assert report["engine_netlist"]["removed_parameter_overrides"] == _REMOVED


# -- live engines ------------------------------------------------------------ #


@_LIVE_ONLY
def test_live_sta_times_a_netlist_with_parameter_overrides(tmp_path):
    _write(tmp_path / "top.v", _NETLIST)
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _CONSTRAINTS,
        "macros": [{"cell": "ram"}],
    }
    request_path = _write_request(tmp_path / "request.json", request)

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert report["blackboxed_cells"] == [{"cell": "ram"}]
    assert report["engine_netlist"]["removed_parameter_overrides"] == _REMOVED
    assert (tmp_path / "top.v").read_text() == _NETLIST


@_LIVE_ONLY
def test_live_place_and_route_floorplans_parameterised_macros(tmp_path):
    pins = "".join(
        f"  PIN {name}\n    DIRECTION {direction} ;\n    PORT\n      LAYER met2 ;\n"
        f"      RECT 0 {y} 0.8 {y + 0.34} ;\n    END\n  END {name}\n"
        for name, direction, y in (
            ("clk", "INPUT", 2),
            ("a", "INPUT", 4),
            ("y", "OUTPUT", 6),
        )
    )
    _write(
        tmp_path / "ram.lef",
        "VERSION 5.7 ;\nMACRO ram\n  CLASS BLOCK ;\n  SIZE 10 BY 10 ;\n"
        f"{pins}END ram\nEND LIBRARY\n",
    )
    _write(tmp_path / "top.v", _NETLIST)
    request = {
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 80, 80],
            "core_area_um": [5.06, 5.44, 74.98, 73.44],
            "site": "unithd",
        },
        "constraints": _CONSTRAINTS,
        "macros": [
            {"instance": name, "lef": "ram.lef", "x_um": x, "y_um": x}
            for name, x in (("u0", 8), ("u1.x\\[0\\]", 30), ("u2", 52))
        ],
        "seed": 1,
        "target_stage": "floorplan",
    }
    request_path = _write_request(tmp_path / "request.json", request)

    report = run_place_and_route(request_path, pdk_variant="sky130A")

    assert report["stage_reached"] == "floorplan"
    assert report["engine_netlist"]["removed_parameter_overrides"] == _REMOVED


# Yosys only, so CI runs it without OpenROAD; the live STA test above covers
# the engine's side of the same contract.
@pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="needs yosys and a real sky130_fd_sc_hd liberty",
)
def test_live_synthesize_netlist_is_rewritten_and_stays_truthful(tmp_path):
    assert _REAL_SKY130_VARIANT is not None
    pdk_root, variant = _REAL_SKY130_VARIANT
    _write(
        tmp_path / "ram.v",
        '(* blackbox *)\nmodule ram #(parameter P = 1, parameter S = "x")\n'
        "  (input clk, input a, output y);\nendmodule\n",
    )
    _write(
        tmp_path / "top.v",
        "module top(input clk, input a, output reg y, output reg z);\n"
        "  wire r, q;\n"
        '  ram #(.P(4), .S("a)#b")) u0 (.clk(clk), .a(a), .y(r));\n'
        "  ram #(.P(9)) u1 (.clk(clk), .a(a), .y(q));\n"
        "  always @(posedge clk) begin y <= r; z <= q; end\nendmodule\n",
    )
    request_path = _write_request(
        tmp_path / "synth.json",
        {
            "sources": ["top.v"],
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {"clock_period_ns": 10},
            "macros": [{"cell": "ram", "verilog_blackbox": "ram.v"}],
            "run_id": "r1",
        },
    )

    synthesized = run_synthesize(
        request_path, verify_equivalence=False, pdk_root=pdk_root, pdk_variant=variant
    )

    netlist = tmp_path / ".klt" / "synthesize" / "r1" / "top_synth.v"
    supplied = netlist.read_text()
    result = engine_netlist(str(netlist), str(tmp_path / "work"), error_cls=ValueError)
    assert [(e["instance"], e["cell"]) for e in result.removed] == [
        ("u0", "ram"),
        ("u1", "ram"),
    ]
    assert [p["name"] for p in result.removed[0]["parameters"]] == ["P", "S"]
    assert netlist.read_text() == supplied
    assert f"sha256:{synthesized['netlist_sha256']}" == _sha256(netlist)
    report_path = tmp_path / "synth_report.json"
    report_path.write_text(json.dumps(synthesized))
    # `tmp_path` is outside any checkout, so the report cannot locate the
    # netlist itself; `netlist_override` is `--netlist`.
    checked = check_synthesize_report(
        str(report_path),
        request_path,
        pdk_root=pdk_root,
        pdk_variant=variant,
        netlist_override=str(netlist),
    )
    assert checked["status"] == "match", checked
