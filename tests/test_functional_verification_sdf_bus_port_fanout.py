"""Issue #11990: a nonzero `INTERCONNECT` from a fanned-out top-level input bus
bit is refused before the simulator build.

Icarus 13.0 inserts at most one interconnect modpath per such bit, for the
last load elaborated on it (#5705), so an entry onto an instance declared
earlier than another instance on the bit never annotates. The refusal is
one-sided: it fires only when the netlist shows such a later instance, and
everything else is left to the post-run diagnostic gate. The raw-simulator
tests below pin both directions against the same netlists and SDF text.
"""

from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification_sdf_pipeline import prepare_sdf_annotation

_CELLS = """\
module klt_buf (A, Y);
  input A;
  output Y;
  buf (Y, A);
  specify
    (A => Y) = (0, 0);
  endspecify
endmodule

module klt_and (A, B, Y);
  input A, B;
  output Y;
  and (Y, A, B);
  specify
    (A => Y) = (0, 0);
    (B => Y) = (0, 0);
  endspecify
endmodule

module klt_diode (A);
  input A;
endmodule

module klt_vec (D, Y);
  input [1:0] D;
  output Y;
  buf (Y, D[1]);
  specify
    (D *> Y) = (0, 0);
  endspecify
endmodule
"""

_TWO_SINKS = """\
  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));
  klt_buf buf_b (.A(in_bus[0]), .Y(o_b));
"""

#: Netlist body and nonzero sink of each shape Icarus rejects and klt refuses.
_REFUSED = {
    "two_sinks": (_TWO_SINKS, "inst_a.A"),
    "later_diode": (
        "  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));\n"
        "  klt_diode diode (.A(in_bus[0]));\n",
        "inst_a.A",
    ),
    "two_pins_not_last": (
        "  klt_and inst_a (.A(in_bus[0]), .B(in_bus[0]), .Y(o_a));\n"
        "  klt_buf buf_b (.A(in_bus[0]), .Y(o_b));\n",
        "inst_a.B",
    ),
}

#: Shapes Icarus annotates: none may be refused.
_ANNOTATES = {
    "fanout_one": ("  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));\n", "inst_a.A"),
    "last_declared": (_TWO_SINKS, "buf_b.A"),
    "other_bit": (
        "  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));\n"
        "  klt_buf buf_b (.A(in_bus[1]), .Y(o_b));\n",
        "inst_a.A",
    ),
    "later_load_through_alias": (
        "  wire w;\n  assign w = in_bus[0];\n"
        "  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));\n"
        "  klt_buf buf_b (.A(w), .Y(o_b));\n",
        "inst_a.A",
    ),
    "later_load_through_whole_bus": (
        "  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));\n"
        "  klt_vec vec (.D(in_bus), .Y(o_b));\n",
        "inst_a.A",
    ),
    "escaped_scalar_lookalike": (
        "  wire \\in_bus[0] ;\n"
        "  klt_buf inst_a (.A(in_bus[0]), .Y(o_a));\n"
        "  klt_buf buf_b (.A(\\in_bus[0] ), .Y(o_b));\n",
        "inst_a.A",
    ),
}


def _netlist(body: str) -> str:
    return (
        f"{_CELLS}\nmodule dut (in_bus, o_a, o_b);\n  input [1:0] in_bus;\n"
        f"  output o_a;\n  output o_b;\n{body}endmodule\n"
    )


def _entry(source: str, sink: str, delay: str = "1.000:2.000:3.000") -> str:
    return f"      (INTERCONNECT {source} {sink} ({delay}) ({delay}))\n"


def _sdf(*entries: str) -> str:
    return (
        '(DELAYFILE\n  (SDFVERSION "3.0")\n  (DESIGN "dut")\n  (DIVIDER .)\n'
        '  (TIMESCALE 1ns)\n  (CELL\n    (CELLTYPE "dut")\n    (INSTANCE)\n'
        f"    (DELAY (ABSOLUTE\n{''.join(entries)}    ))\n  )\n)\n"
    )


def _prepare(
    tmp_path: Path, netlist: str, sdf_text: str, *, corner: str = "typ", scope=None
) -> dict[str, int]:
    """Run the pre-build pipeline alone; return its drop counts."""
    source = tmp_path / "dut.v"
    source.write_text(netlist, encoding="utf-8")
    route = tmp_path / "route.sdf"
    route.write_text(sdf_text, encoding="utf-8")
    dropped: dict[str, int] = {}
    prepare_sdf_annotation(
        {"file": str(route), "corner": corner, "entries": "all", "scope": scope},
        engine_version="13.0",
        sources=[str(source)],
        hdl_toplevel="dut",
        verilog_tb=None,
        parameters={},
        user_build_args=[],
        output_dir=str(tmp_path / "out"),
        pre_dropped_counts=dropped,
        pre_dropped_arcs={},
    )
    return dropped


def _request(tmp_path: Path, netlist: str, sdf_text: str, testbench: str = "") -> str:
    (tmp_path / "dut.v").write_text(netlist, encoding="utf-8")
    (tmp_path / "route.sdf").write_text(sdf_text, encoding="utf-8")
    (tmp_path / "test_dut.py").write_text(testbench or "# stub\n", encoding="utf-8")
    request = {
        "engine": "icarus",
        "sources": ["dut.v"],
        "hdl_toplevel": "dut",
        "testbench": {"module": "test_dut"},
        "options": {"sdf": {"file": "route.sdf", "corner": "max"}},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


# -- the refusal ---------------------------------------------------------------


@pytest.mark.parametrize(
    "first, second, sdf_first, sdf_second",
    [
        ("\\sub/inst_a ", "\\sub/buf_b ", "sub\\/inst_a", "sub\\/buf_b"),
        ("inst_a", "buf_b", "inst_a", "buf_b"),
    ],
    ids=["escaped_slash", "plain"],
)
def test_two_sinks_are_refused_and_compilation_never_starts(
    tmp_path, monkeypatch, first, second, sdf_first, sdf_second
):
    netlist = _netlist(
        f"  klt_buf {first}(.A(in_bus[0]), .Y(o_a));\n"
        f"  klt_buf {second}(.A(in_bus[0]), .Y(o_b));\n"
    )
    sdf_text = _sdf(
        _entry("in_bus[0]", f"{sdf_first}.A", "0.0075:0.0077:0.0079"),
        _entry("in_bus[0]", f"{sdf_second}.A", "0.0017:0.0017:0.0017"),
    )
    runner = FakeCocotbRunner("")
    monkeypatch.setattr(
        fv,
        "_import_runner",
        lambda: types.SimpleNamespace(get_runner=lambda name: runner),
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.1.0")

    with pytest.raises(fv.FunctionalVerificationError) as excinfo:
        fv.run_functional_verification(_request(tmp_path, netlist, sdf_text))

    message = str(excinfo.value)
    sink = sdf_first.replace("\\", "")
    assert f"in_bus[0] → {sink}.A" in message
    assert "buf_b" not in message  # the last-declared instance annotates
    assert "insert a buffer" in message
    assert runner.build_kwargs is None


@pytest.mark.parametrize("shape", sorted(_REFUSED))
def test_earlier_load_of_a_shared_bit_is_refused(tmp_path, shape):
    body, sink = _REFUSED[shape]
    with pytest.raises(fv.FunctionalVerificationError, match="top-level input bus"):
        _prepare(tmp_path, _netlist(body), _sdf(_entry("in_bus[0]", sink)))


@pytest.mark.parametrize(
    "delay, corner", [("1:0:0", "typ"), ("0:1:0", "max"), ("0:0:1", "min")]
)
def test_nonzero_delay_outside_the_selected_corner_is_refused(tmp_path, delay, corner):
    sdf_text = _sdf(_entry("in_bus[0]", "inst_a.A", delay))
    with pytest.raises(fv.FunctionalVerificationError, match=r"in_bus\[0\] → inst_a"):
        _prepare(tmp_path, _netlist(_TWO_SINKS), sdf_text, corner=corner)


def test_refusal_keeps_the_drop_accounting(tmp_path):
    sdf_text = _sdf(
        _entry("in_bus[0]", "inst_a.A"), _entry("in_bus[0]", "buf_b.A", "0:0:0")
    )
    with pytest.raises(fv.FunctionalVerificationError) as excinfo:
        _prepare(tmp_path, _netlist(_TWO_SINKS), sdf_text)

    dropped = excinfo.value.details["sdf"]["dropped"]
    assert dropped[fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS]["count"] == 1


def test_all_zero_entries_keep_their_counted_drop_class(tmp_path):
    sdf_text = _sdf(
        _entry("in_bus[0]", "inst_a.A", "0:0:0"),
        _entry("in_bus[0]", "buf_b.A", "0:0:0"),
    )

    dropped = _prepare(tmp_path, _netlist(_TWO_SINKS), sdf_text)

    assert dropped == {fv.SDF_BUS_PORT_SOURCE_DROPPED_CLASS: 2}


def test_many_sinks_are_counted_past_the_first_five(tmp_path):
    body = "".join(
        f"  klt_buf u{index} (.A(in_bus[0]), .Y(w{index}));\n" for index in range(8)
    )
    sdf_text = _sdf(*(_entry("in_bus[0]", f"u{index}.A") for index in range(8)))
    with pytest.raises(fv.FunctionalVerificationError, match=r"u4\.A \(\+2 more\)"):
        _prepare(tmp_path, _netlist(body), sdf_text)


def test_ansi_header_netlist_is_refused(tmp_path):
    netlist = (
        f"{_CELLS}\nmodule dut (input wire [1:0] in_bus, output wire o_a,\n"
        f"            output wire o_b);\n{_TWO_SINKS}endmodule\n"
    )
    with pytest.raises(fv.FunctionalVerificationError, match=r"→ inst_a\.A"):
        _prepare(tmp_path, netlist, _sdf(_entry("in_bus[0]", "inst_a.A")))


def test_renamed_instance_is_named_as_the_netlist_spells_it(tmp_path):
    body = (
        "  klt_buf \\g.sub.u1 (.A(in_bus[0]), .Y(o_a));\n"
        "  klt_buf buf_b (.A(in_bus[0]), .Y(o_b));\n"
    )
    sdf_text = _sdf(_entry("in_bus[0]", "g\\.sub\\.u1.A"))
    with pytest.raises(fv.FunctionalVerificationError, match=r"→ g\.sub\.u1\.A"):
        _prepare(tmp_path, _netlist(body), sdf_text)


def test_scoped_annotation_reads_the_scope_modules_ports(tmp_path):
    netlist = _netlist(_TWO_SINKS).replace("module dut ", "module core ") + (
        "module dut (d, o_a, o_b);\n  input [1:0] d;\n  output o_a;\n"
        "  output o_b;\n  core u_core (.in_bus(d), .o_a(o_a), .o_b(o_b));\n"
        "endmodule\n"
    )
    sdf_text = _sdf(_entry("in_bus[0]", "inst_a.A"))
    with pytest.raises(fv.FunctionalVerificationError, match=r"in_bus\[0\] → inst_a"):
        _prepare(tmp_path, netlist, sdf_text, scope="u_core")


# -- left to the post-run gate --------------------------------------------------


@pytest.mark.parametrize("shape", sorted(_ANNOTATES))
def test_shapes_icarus_annotates_are_not_refused(tmp_path, shape):
    body, sink = _ANNOTATES[shape]
    _prepare(tmp_path, _netlist(body), _sdf(_entry("in_bus[0]", sink)))


@pytest.mark.parametrize(
    "body, sink",
    [
        # Which of one instance's pins survives depends on the cell model.
        (
            "  klt_and inst_a (.A(in_bus[0]), .B(in_bus[0]), .Y(o_a));\n",
            "inst_a.A",
        ),
        # A deeper destination than `<instance>.<pin>`.
        (_TWO_SINKS, "inst_a.inner.A"),
        # Attributes are outside the gate-level parser's grammar.
        ("  (* keep *)\n" + _TWO_SINKS, "inst_a.A"),
    ],
    ids=["two_pins_of_last_instance", "deeper_path", "unparseable_netlist"],
)
def test_unresolved_shapes_fall_through(tmp_path, body, sink):
    _prepare(tmp_path, _netlist(body), _sdf(_entry("in_bus[0]", sink)))


def test_commented_out_entry_is_not_refused(tmp_path):
    sdf_text = _sdf(
        "      // " + _entry("in_bus[0]", "inst_a.A").strip() + "\n",
        _entry("in_bus[0]", "buf_b.A"),
    )
    _prepare(tmp_path, _netlist(_TWO_SINKS), sdf_text)


# -- the simulator behavior the refusal rests on --------------------------------


def _raw_transcript(tmp_path: Path, body: str, sink: str) -> str:
    route = tmp_path / "route.sdf"
    route.write_text(_sdf(_entry("in_bus[0]", sink)), encoding="utf-8")
    (tmp_path / "dut.v").write_text(_netlist(body), encoding="utf-8")
    (tmp_path / "tb.v").write_text(
        "module tb;\n  reg [1:0] in_bus = 0;\n  wire o_a, o_b;\n"
        f'  initial $sdf_annotate("{route}", dut);\n'
        "  dut dut (.in_bus(in_bus), .o_a(o_a), .o_b(o_b));\n"
        "  initial #10 $finish;\nendmodule\n",
        encoding="utf-8",
    )
    vvp = str(tmp_path / "sim.vvp")
    build = ["iverilog", "-g2012", "-gspecify", "-ginterconnect", "-o", vvp]
    sources = [str(tmp_path / "dut.v"), str(tmp_path / "tb.v")]
    subprocess.run([*build, *sources], check=True, capture_output=True)
    run = subprocess.run(["vvp", vvp], check=True, capture_output=True, text=True)
    return run.stdout + run.stderr


@SKIP_NO_ICARUS
@pytest.mark.parametrize("shape", sorted(_REFUSED))
def test_real_icarus_rejects_every_refused_shape(tmp_path, shape):
    transcript = _raw_transcript(tmp_path, *_REFUSED[shape])
    assert "Could not find intermodpath!" in transcript


@SKIP_NO_ICARUS
@pytest.mark.parametrize("shape", sorted(_ANNOTATES))
def test_real_icarus_annotates_every_passed_shape(tmp_path, shape):
    transcript = _raw_transcript(tmp_path, *_ANNOTATES[shape])
    assert "intermodpath" not in transcript


_TIMED_TESTBENCH = """\
import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def test_annotated_delays_are_in_force(dut):
    dut.in_bus.value = 0
    await Timer(20, unit="ns")
    dut.in_bus.value = 3
    await Timer(2, unit="ns")
    assert dut.o_a.value == 1  # inst_a: the earlier load, no entry
    assert dut.o_b.value == 0  # buf_b: last-declared load, 5 ns
    assert dut.o_c.value == 0  # solo: fanout-1 bit, 5 ns
    await Timer(5, unit="ns")
    assert dut.o_b.value == 1
    assert dut.o_c.value == 1
"""


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_real_icarus_annotatable_bits_run_with_their_delays(tmp_path):
    netlist = _netlist(
        _TWO_SINKS + "  klt_buf solo (.A(in_bus[1]), .Y(o_c));\n"
    ).replace("o_b);\n  input", "o_b, o_c);\n  output o_c;\n  input")
    sdf_text = _sdf(
        _entry("in_bus[0]", "buf_b.A", "5:5:5"),
        _entry("in_bus[1]", "solo.A", "5:5:5"),
        # One entry stays out of the deferred bus-port file.
        _entry("buf_b.Y", "o_b", "0:0:0"),
    )

    report = fv.run_functional_verification(
        _request(tmp_path, netlist, sdf_text, _TIMED_TESTBENCH)
    )

    assert report["status"] == "pass"


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_integration_real_icarus_unresolved_shape_still_hits_the_gate(tmp_path):
    """Two pins of the last instance: not refused early, still not passed."""
    netlist = _netlist(
        "  klt_and inst_a (.A(in_bus[0]), .B(in_bus[0]), .Y(o_a));\n"
        "  klt_buf buf_b (.A(in_bus[1]), .Y(o_b));\n"
    )
    sdf_text = _sdf(_entry("in_bus[0]", "inst_a.A"), _entry("buf_b.Y", "o_b", "0:0:0"))
    testbench = _TIMED_TESTBENCH.split("    dut.in_bus")[0] + (
        "    await Timer(1, unit='ns')\n"
    )

    with pytest.raises(fv.FunctionalVerificationError) as excinfo:
        fv.run_functional_verification(_request(tmp_path, netlist, sdf_text, testbench))

    message = str(excinfo.value)
    assert "did not fully apply" in message
    assert "in_bus[0] → inst_a.A" in message
