"""Check renamed route ports against fixture pairs and a real OpenROAD round trip."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_verilog import audit_verilog_port_bindings
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("connected", [False, True], ids=["invalid", "connected"])
@pytest.mark.parametrize("binding", ["bit-select", "constant-name"])
def test_route_verifies_port_binding_operands(
    tmp_path, monkeypatch, capsys, binding, connected
):
    request = _setup_success_env(tmp_path, monkeypatch)
    if binding == "bit-select":
        pin, net, direction = "q", "w[2]", "OUTPUT"
        packed_range = "2:1" if connected else "1:0"
        verilog = (
            f"module gcd(a,q); input [1:0] a; output q; wire [{packed_range}] w;"
            "assign w = a; assign q = w[2]; endmodule\n"
        )
    else:
        pin, net, direction = "__CONST0__", "w", "INPUT"
        driver = pin if connected else "1'b0"
        verilog = (
            "module gcd(__CONST0__,q); input __CONST0__; output q; wire w;"
            f"assign w = {driver}; assign q = w; endmodule\n"
        )
    _stub_openroad_success(
        monkeypatch,
        def_text=f"PINS 1 ;\n- {pin} + NET {net} + DIRECTION {direction} ;\nEND PINS\n",
        verilog_text=verilog,
    )
    _stub_merge_def_to_gds(monkeypatch)
    status = main(["place-and-route", request, "--format", "json"])
    output = capsys.readouterr()
    if connected:
        assert status == 0
        assert Path(json.loads(output.out)["verilog_path"]).read_text() == verilog
    else:
        assert status == 1
        assert output.out == ""
        error = json.loads(output.err)["error"]
        assert error["step"] == "verilog_port_bindings"
        assert f"{pin} -> {net}" in error["message"]


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("body", "connected"),
    [
        pytest.param(
            r"wire \a/*tap*/ ; assign \a/*tap*/ = b; assign w = \a/*tap*/ ;",
            False,
            id="block-comment-in-escaped-name",
        ),
        pytest.param(
            "wire \\tap//x ;\nassign \\tap//x = a; assign w = \\tap//x ;",
            True,
            id="line-comment-in-escaped-name",
        ),
        pytest.param(
            r"wire \gen.endmodule.tap ; assign w = /* endmodule */ a;",
            True,
            id="endmodule-in-escaped-name",
        ),
        pytest.param(
            "assign w = 1'b0; assign w = a;", False, id="tie-off-before-alias"
        ),
        pytest.param("assign w = a; assign w = 1'b0;", False, id="tie-off-after-alias"),
        pytest.param(
            "wire tap; assign tap = a; assign tap = b; assign tap = a; assign w = tap;",
            False,
            id="conflict-in-assignment-chain",
        ),
        pytest.param("assign w = a;", True, id="single-driver"),
    ],
)
def test_route_verifies_escaped_names_and_assignment_drivers(
    tmp_path, monkeypatch, capsys, body, connected
):
    request = _setup_success_env(tmp_path, monkeypatch)
    verilog = (
        "module gcd(a,b,q); input a,b; output q; wire w;\n"
        f"{body}\nassign q = w;\nendmodule\n"
    )
    _check_input_binding(request, monkeypatch, capsys, verilog, connected)


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("body", "connected"),
    [
        pytest.param("output a; input b; wire w; assign a = b;", False, id="output"),
        pytest.param("inout a; input b; wire w;", False, id="inout"),
        pytest.param("input b; wire a,w;", False, id="missing-direction"),
        pytest.param("input a,b; supply0 w;", False, id="supply0"),
        pytest.param("input a,b; supply1 w;", False, id="supply1"),
        pytest.param("input a,b; wire w = b;", False, id="initialized-net"),
        pytest.param("input a,b; wire w, spare = b;", True, id="unrelated-initializer"),
        pytest.param("input a,b; wire w; TIE u(.Y(w));", False, id="cell-output"),
        pytest.param("input a,b; wire w; TIE u(.IO(w));", False, id="cell-inout"),
        pytest.param("input a,b; wire w; UNKNOWN u(.A(w));", False, id="unknown-pin"),
        pytest.param("input a,b; wire w; TIE u(.Y(a));", False, id="driven-input"),
        pytest.param("input a,b; wire w; assign a = b;", False, id="assigned-input"),
        pytest.param("input a,b; wire w; TIE u(.A(w));", True, id="cell-load"),
        pytest.param("input a,b; wire w;", True, id="single-driver-input"),
    ],
)
def test_route_verifies_pin_direction_and_drivers(
    tmp_path, monkeypatch, capsys, body, connected
):
    request = _setup_success_env(tmp_path, monkeypatch)
    cell_lef = next((tmp_path / "install").rglob("sky130_fd_sc_hd.lef"))
    cell_lef.write_text(
        "MACRO TIE\n PIN A\n  DIRECTION INPUT ;\n END A\n"
        " PIN Y\n  DIRECTION OUTPUT ;\n END Y\n"
        " PIN IO\n  DIRECTION INOUT ;\n END IO\nEND TIE\n"
    )
    verilog = (
        f"module gcd(a,b,q); output q; {body} assign w = a; assign q = w; endmodule\n"
    )
    _check_input_binding(request, monkeypatch, capsys, verilog, connected)


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("alias", "extra_driver", "connected"),
    [
        pytest.param("w[0]", "", True, id="single-driver"),
        pytest.param("w[1'b0]", "", True, id="alternate-alias"),
        pytest.param(
            "tap[-1]", r"assign w[0] = {\tap [1'sb1]};", True, id="escaped-rhs-select"
        ),
        pytest.param("w[0]", "assign w[1'b0] = 1'b0;", False, id="based-index"),
        pytest.param("w[0]", "assign w[00] = 1'b0;", False, id="leading-zero"),
        pytest.param("w[0]", "assign {w [ +00 ]} = 1'b0;", False, id="concat-sink"),
        pytest.param("w[0]", "assign w[1-1] = 1'b0;", False, id="unknown-index"),
        pytest.param("w[0]", "TIE u(.Y({w[2'h0]}));", False, id="cell-output"),
        pytest.param("w[0]", "assign w[2'd1] = 1'b0;", True, id="other-bit"),
    ],
)
def test_route_resolves_equivalent_bit_selects(
    tmp_path, monkeypatch, capsys, alias, extra_driver, connected
):
    request = _setup_success_env(tmp_path, monkeypatch)
    verilog = (
        "module gcd(a,q); input a; output q; wire [1:0] w; wire [0:-1] tap;\n"
        f"assign {alias} = a; {extra_driver} assign q = w[0]; endmodule\n"
    )
    _check_input_binding(request, monkeypatch, capsys, verilog, connected, net="w[0]")


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("index", "connected"), [("12'h0x1", False), ("12'h001", True)]
)
def test_route_checks_hex_bit_select_binding(
    tmp_path, monkeypatch, capsys, index, connected
):
    request = _setup_success_env(tmp_path, monkeypatch)
    verilog = (
        "module gcd(a,q); input a; output q; wire [3:0] w;\n"
        f"assign w[{index}] = a; assign q = w[1]; endmodule\n"
    )
    _check_input_binding(request, monkeypatch, capsys, verilog, connected, net="w[1]")


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("second_pin", "direction", "connected"),
    [
        pytest.param("D[1]", "INPUT", True, id="input-bus"),
        pytest.param("D[1]", "OUTPUT", False, id="mixed-directions"),
        pytest.param("D[2]", "INPUT", False, id="gap"),
        pytest.param("D", "INPUT", False, id="scalar-collision"),
        pytest.param("D[00]", "INPUT", False, id="duplicate-index"),
    ],
)
def test_route_verifies_vector_cell_loads(
    tmp_path, monkeypatch, capsys, second_pin, direction, connected
):
    request = _setup_success_env(tmp_path, monkeypatch)
    cell_lef = next((tmp_path / "install").rglob("sky130_fd_sc_hd.lef"))
    cell_lef.write_text(
        "MACRO LOAD\n PIN D[0]\n  DIRECTION INPUT ;\n END D[0]\n"
        f" PIN {second_pin}\n  DIRECTION {direction} ;\n END {second_pin}\n"
        " PIN Y\n  DIRECTION OUTPUT ;\n END Y\nEND LOAD\n"
    )
    verilog = (
        "module gcd(a,q); input a; output q; wire [1:0] w;\n"
        "assign w[0] = a; assign w[1] = 1'b0; LOAD u(.D(w), .Y(q)); endmodule\n"
    )
    _check_input_binding(request, monkeypatch, capsys, verilog, connected, net="w[0]")


def _check_input_binding(request, monkeypatch, capsys, verilog, connected, *, net="w"):
    _stub_openroad_success(
        monkeypatch,
        def_text=f"PINS 1 ;\n- a + NET {net} + DIRECTION INPUT ;\nEND PINS\n",
        verilog_text=verilog,
    )
    _stub_merge_def_to_gds(monkeypatch)
    status = main(["place-and-route", request, "--format", "json"])
    output = capsys.readouterr()
    if connected:
        assert status == 0
        assert Path(json.loads(output.out)["verilog_path"]).read_text() == verilog
    else:
        assert status == 1
        assert output.out == ""
        error = json.loads(output.err)["error"]
        assert error["step"] == "verilog_port_bindings"
        assert f"a -> {net}" in error["message"]


def test_port_bindings_check_direction_bits_and_module_scope(tmp_path):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        "PINS 4 ;\n- a[0] + NET w[1] + DIRECTION INPUT ;\n"
        "- a[1] + NET w[0]\n  + DIRECTION INPUT ;\n"
        "- q + NET n + DIRECTION OUTPUT ;\n- clk + NET clk ;\nEND PINS\n"
    )
    module = (
        "module top(a,q,clk); input [1:0] a; input clk; output q;wire [1:0] w; wire n;"
    )
    verilog.write_text(
        module.replace("module top(", "module other(")
        + "assign w[0] = a[1]; endmodule\n"
        + module
        + "// assign w[0] = a[1];\nassign w[1] = a[0]; assign n = q; endmodule\n"
    )
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    message = str(exc.value)
    assert "a[1] -> w[0]" in message and "q -> n" in message
    assert "a[0]" not in message and "clk" not in message

    verilog.write_text(module + "assign w = {a[0], a[1]}; assign q = n; endmodule\n")
    original = verilog.read_bytes()
    audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert verilog.read_bytes() == original


def test_escaped_literal_is_distinct_from_vector_bit(tmp_path):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        "PINS 2 ;\n- y + NET bus[0] + DIRECTION OUTPUT ;\n"
        r"- z + NET bus\[0\] + DIRECTION OUTPUT ;"
        "\nEND PINS\n"
    )
    verilog.write_text(
        r"module top(y,z); output y,z; wire [1:0] bus; wire \bus[0] ;"
        r"assign y = \bus[0] ; assign z = \bus[0] ; endmodule"
    )
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert "y -> bus[0]" in str(exc.value)
    assert "z ->" not in str(exc.value)


def test_vector_bit_is_distinct_from_def_escaped_literal(tmp_path):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        "PINS 1 ;\n- z + NET " r"bus\[0\]" " + DIRECTION OUTPUT ;\nEND PINS\n"
    )
    verilog.write_text(
        "module top(z); output z; wire [1:0] bus; assign z = bus[0]; endmodule"
    )
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert r"z -> bus\[0\]" in str(exc.value)


_RENAMED_BUS_BIT = r"\b[0]7 "


@pytest.mark.parametrize("direction", ["OUTPUT", "INPUT"])
def test_bare_bracket_net_name_binds_bus_bit_port(tmp_path, direction):
    """A renamed net reaches the DEF with bare brackets (``b[0]7``) but the
    Verilog as an escaped identifier, so the two spellings must compare
    equal; scalar and ordinary vector-bit bindings keep working."""
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        f"PINS 3 ;\n- c + NET c7 + DIRECTION {direction} ;\n"
        f"- d[1] + NET w[3] + DIRECTION {direction} ;\n"
        f"- b[0] + NET b[0]7 + DIRECTION {direction} ;\nEND PINS\n"
    )
    sinks = ("c", "d[1]", "b[0]")
    sources = ("c7", "w[3]", _RENAMED_BUS_BIT)
    if direction == "INPUT":
        sinks, sources = sources, sinks
    port = direction.lower()
    verilog.write_text(
        f"module top(c,d,b); {port} c; {port} [1:0] d; {port} [1:0] b;"
        f" wire c7; wire [3:0] w; wire {_RENAMED_BUS_BIT};"
        + "".join(f"assign {s} = {t};" for s, t in zip(sinks, sources, strict=True))
        + " endmodule\n"
    )
    audit_verilog_port_bindings(str(deffile), str(verilog), "top")


@pytest.mark.parametrize("direction", ["OUTPUT", "INPUT"])
@pytest.mark.parametrize(
    ("assignment", "connected"),
    [
        pytest.param("{port} = {net}", True, id="alias"),
        pytest.param("b[1] = {net}", False, id="missing"),
        pytest.param("{net} = {port}", False, id="reversed"),
        pytest.param(r"{port} = \b[0]8 ;", False, id="other-net"),
        pytest.param("{port} = b[1]", False, id="other-bit"),
    ],
)
def test_bare_bracket_net_needs_the_matching_alias(
    tmp_path, direction, assignment, connected
):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        f"PINS 1 ;\n- b[0] + NET b[0]7 + DIRECTION {direction} ;\nEND PINS\n"
    )
    port, net = ("b[0]", _RENAMED_BUS_BIT)
    if direction == "INPUT":
        port, net = net, port
    verilog.write_text(
        f"module top(b); {direction.lower()} [1:0] b;"
        rf" wire {_RENAMED_BUS_BIT}; wire \b[0]8 ;"
        f" assign {assignment.format(port=port, net=net)} endmodule\n"
    )
    if connected:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
        return
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert "b[0] -> b[0]7" in str(exc.value)


def test_openroad_renamed_bus_bit_net_is_bound():
    """Replay a real OpenROAD ``26Q3-1510-g6cb3f2b704`` pair: a net renamed
    in OpenDB to ``io_q[0]134`` leaves ``write_def`` with bare brackets and
    ``write_verilog`` as ``\\io_q[0]134`` (issue #10885)."""
    capture = Path(__file__).parent / "fixtures" / "place_and_route"
    stem = capture / "openroad_26Q3-1510_renamed_bus_bit"
    audit_verilog_port_bindings(f"{stem}.def", f"{stem}.v", "top", [f"{stem}.lef"])


def test_out_of_range_bit_cannot_link_assignments(tmp_path):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        "PINS 2 ;\n- y + NET a + DIRECTION OUTPUT ;\n"
        "- z + NET a + DIRECTION OUTPUT ;\nEND PINS\n"
    )
    verilog.write_text(
        "module top(a,y,z); input a; output y,z; wire [0:1] w;"
        "assign w[2] = a; assign y = {w[2]};"
        "assign w[1] = a; assign z = {w[1]}; endmodule\n"
    )
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    assert "y -> a" in str(exc.value)
    assert "z ->" not in str(exc.value)


def test_competing_cell_drivers_only_invalidate_affected_bits(tmp_path):
    deffile, verilog = tmp_path / "top.def", tmp_path / "top.v"
    deffile.write_text(
        "PINS 4 ;\n- a[0] + NET w[0] + DIRECTION INPUT ;\n"
        "- a[1] + NET w[1] + DIRECTION INPUT ;\n"
        "- q[0] + NET n[0] + DIRECTION OUTPUT ;\n"
        "- q[1] + NET n[1] + DIRECTION OUTPUT ;\nEND PINS\n"
    )
    verilog.write_text(
        "module top(a,q); input [1:0] a; output [1:0] q; wire [1:0] w,tap,n;"
        "assign tap = a; assign w = tap; assign q = n;"
        "CELL u0(.Y(n)); CELL u1(.Y({tap[1],n[1]})); endmodule\n"
    )
    with pytest.raises(PlaceAndRouteError) as exc:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top")
    message = str(exc.value)
    assert "a[1] -> w[1]" in message and "q[1] -> n[1]" in message
    assert "a[0]" not in message and "q[0]" not in message


_PORTS = ("in_a[0]", "in_b[0]", "in_a[1]", "in_b[1]")
_PERMUTATION = "{b[1], a[1], b[0], a[0]}"
_LIBERTY = """library (tiny) {
  delay_model : table_lookup;
  time_unit : "1ns"; capacitive_load_unit (1,pf);
  input_threshold_pct_rise : 50; output_threshold_pct_rise : 50;
  input_threshold_pct_fall : 50; output_threshold_pct_fall : 50;
  slew_lower_threshold_pct_rise : 20; slew_upper_threshold_pct_rise : 80;
  slew_lower_threshold_pct_fall : 20; slew_upper_threshold_pct_fall : 80;
  cell (INV) {
    pin (A) { direction : input; }
    pin (Y) { direction : output; function : "!A"; }
  }
}"""
_LEF = """VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
LAYER M1 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 1 ; WIDTH 0.1 ; END M1
MACRO INV
  CLASS CORE ; SIZE 1 BY 1 ;
  PIN A
    DIRECTION INPUT ; PORT LAYER M1 ; RECT 0 0 0.1 0.1 ; END
  END A
  PIN Y
    DIRECTION OUTPUT ; PORT LAYER M1 ; RECT 0.5 0.5 0.6 0.6 ; END
  END Y
END INV
END LIBRARY
"""


def _openroad(tmp_path, netlist, commands):
    script = tmp_path / "run.tcl"
    script.write_text(
        f"read_lef cells.lef\nread_liberty cells.lib\nread_verilog {netlist}\n"
        f"link_design top\n{commands}\n"
    )
    run = subprocess.run(
        ["openroad", "-no_init", "-exit", str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return run.stdout


@pytest.mark.parametrize("prefix", ["", "(* keep = 1 *) "])
def test_local_cell_definition_can_drive_a_lef_input(tmp_path, prefix):
    deffile, verilog, lef = (
        tmp_path / "top.def",
        tmp_path / "top.v",
        tmp_path / "cells.lef",
    )
    deffile.write_text("PINS 1 ;\n- a + NET w + DIRECTION INPUT ;\nEND PINS\n")
    lef.write_text(_LEF)
    top = "module top(a); input a; wire w; INV u0(.A(w)); assign w=a; endmodule\n"
    verilog.write_text(top)
    audit_verilog_port_bindings(str(deffile), str(verilog), "top", [str(lef)])
    verilog.write_text(
        top + prefix + "module INV(A); output A; assign A=1'b0; endmodule\n"
    )
    with pytest.raises(PlaceAndRouteError, match="a -> w"):
        audit_verilog_port_bindings(str(deffile), str(verilog), "top", [str(lef)])


@pytest.mark.skipif(
    not shutil.which("openroad") or os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1",
    reason="requires OpenROAD",
)
@pytest.mark.parametrize("feedthrough", [True, False], ids=["submodule", "flat"])
def test_openroad_port_bindings(tmp_path, feedthrough):
    (tmp_path / "cells.lib").write_text(_LIBERTY)
    (tmp_path / "cells.lef").write_text(_LEF)
    module = (
        "module top(input [1:0] in_a, in_b, output [3:0] out_q);\nwire [3:0] bus_w;\n"
    )
    if feedthrough:
        module = (
            "module pass_mod(input [1:0] a, b, output [3:0] y);\n"
            f"assign y = {_PERMUTATION}; endmodule\n"
            + module
            + "pass_mod u_pass(.a(in_a), .b(in_b), .y(bus_w));\n"
        )
    else:
        module += "assign bus_w = {in_b[1], in_a[1], in_b[0], in_a[0]};\n"
    (tmp_path / "top.v").write_text(
        module
        + "".join(f"INV u{i} (.A(bus_w[{i}]), .Y(out_q[{i}]));\n" for i in range(4))
        + "endmodule\n"
    )
    _openroad(tmp_path, "top.v", "write_def out.def\nwrite_verilog out.v")
    deffile, verilog = tmp_path / "out.def", tmp_path / "out.v"
    original = verilog.read_bytes()

    # Re-link the emitted Verilog in a fresh database. OpenDB independently
    # tells us which ports still drive their intended inverter on this version.
    inspect = """
set block [ord::get_db_block]
set i 0
foreach pin {{in_a[0]} {in_b[0]} {in_a[1]} {in_b[1]}} {
  set port_net [[$block findBTerm $pin] getNet]
  set cell_net [[[$block findInst u$i] findITerm A] getNet]
  if {$port_net == "NULL" || $cell_net == "NULL"
      || [$port_net getName] ne [$cell_net getName]} {
    puts "MISSING $pin"
  }
  incr i
}
"""
    result = _openroad(tmp_path, "out.v", inspect)
    missing = [pin for pin in _PORTS if f"MISSING {pin}" in result]
    cell_lefs = [str(tmp_path / "cells.lef")]
    if missing:
        assert feedthrough
        with pytest.raises(PlaceAndRouteError) as exc:
            audit_verilog_port_bindings(str(deffile), str(verilog), "top", cell_lefs)
        assert all(pin in str(exc.value) for pin in missing)
    else:
        audit_verilog_port_bindings(str(deffile), str(verilog), "top", cell_lefs)
    assert verilog.read_bytes() == original
