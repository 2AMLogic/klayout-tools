"""Issue #11977: refuse a non-zero `INTERCONNECT` delay across one bit of an
internal bus before the Icarus build.

Icarus 13.0 compiles and runs such a test, then rejects every one of those
entries, so the run was only refused after the simulation. The refusal reads
a narrower pin map than #6075's zero-delay drop, because it must never fire
on a run that would have annotated: the live tests here pin the shapes it
leaves alone (a scalar net literally named ``\\nb[2]``, the bit of a one-bit
vector) and the workaround its message names.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import functional_verification_sdf_internal_bus as fvib
from klayout_tools.functional_verification_base import FunctionalVerificationError
from klayout_tools.functional_verification_sdf_pipeline import prepare_sdf_annotation
from test_functional_verification_sdf_internal_bit_select import (
    _DUT_V,
    _sdf_text,
    _write,
)
from test_functional_verification_sdf_internal_bit_select_live import (
    _compile_and_run,
    _raw_tb_v,
)

_ZERO = "0.000:0.000:0.000"
_DELAY = "(0.000962:0.000978:0.000995) (0.000956:0.000974:0.000992)"

_CELLS = """\
module klt_src (A, Y);
  input A;
  output Y;
  assign Y = A;
endmodule

module klt_load (A, Z);
  input A;
  output Z;
  assign Z = A;
endmodule
"""


def _dut(body: str, ports: str = "in, out", decls: str = "  output out;\n") -> str:
    return f"{_CELLS}\nmodule dut({ports});\n  input in;\n{decls}{body}endmodule\n"


def _sdf(*entries: str) -> str:
    body = "\n".join(f"      {entry}" for entry in entries)
    return f"""\
(DELAYFILE
  (SDFVERSION "3.0")
  (DESIGN "dut")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL
    (CELLTYPE "dut")
    (INSTANCE)
    (DELAY (ABSOLUTE
{body}
    ))
  )
)
"""


def _reject(tmp_path: Path, dut: str, sdf: str, scope: str | None = None) -> None:
    fvib._reject_sdf_internal_bus_delays(
        _write(tmp_path / "route.sdf", sdf),
        [_write(tmp_path / "dut.v", dut)],
        "dut",
        scope,
    )


@pytest.mark.parametrize(
    ("net", "bit", "driver", "load"),
    [
        (
            "  wire [3:0] \\u_rq/_14471_ ;\n",
            "\\u_rq/_14471_ [2]",
            "u_rq/_27901_",
            "u_rq/_29109_",
        ),
        ("  wire [3:0] nb;\n", "nb[2]", "u_src", "u_l"),
    ],
    ids=["escaped-slash", "plain"],
)
def test_nonzero_entry_is_refused_naming_pins_and_bit(tmp_path, net, bit, driver, load):
    def name(instance: str) -> str:
        return f"\\{instance} " if "/" in instance else instance

    dut = _dut(
        f"{net}  klt_src {name(driver)}(.A(in), .Y({bit}));\n"
        f"  klt_load {name(load)}(.A({bit}), .Z(out));\n"
    )
    source = driver.replace("/", "\\/") + ".Y"
    destination = load.replace("/", "\\/") + ".A"

    with pytest.raises(FunctionalVerificationError) as excinfo:
        _reject(tmp_path, dut, _sdf(f"(INTERCONNECT {source} {destination} {_DELAY})"))

    declared = bit.removeprefix("\\").replace(" ", "")
    assert f"{source} → {destination} (shared bit '{declared}')" in str(excinfo.value)
    assert "before the build" in str(excinfo.value)
    assert not excinfo.value.details  # no zero-delay drop to account for


@pytest.mark.parametrize(
    "delay",
    [
        "(0.000:0.000:0.001) (0.000:0.000:0.000)",
        "(0.000:0.000:0.000) (0.001:0.000:0.000)",
    ],
    ids=["max-rise", "min-fall"],
)
def test_mixed_net_refuses_any_nonzero_member_and_counts_zero_drops(tmp_path, delay):
    """Any member counts, whatever corner the run selects; the three all-zero
    entries keep their #6075 accounting on the refusal."""
    sdf = _sdf_text().replace(
        f"(INTERCONNECT u_src.Y u_l2.A ({_ZERO}) ({_ZERO}))",
        f"(INTERCONNECT u_src.Y u_l2.A {delay})",
    )

    with pytest.raises(FunctionalVerificationError) as excinfo:
        _reject(tmp_path, _DUT_V, sdf)

    message = str(excinfo.value)
    assert "1 INTERCONNECT arc(s)" in message
    assert "u_src.Y → u_l2.A (shared bit 'soc_bus[3]')" in message
    assert "u_l1" not in message
    dropped = excinfo.value.details["sdf"]["dropped"]
    assert dropped[fvib.SDF_INTERNAL_BUS_NET_DROPPED_CLASS]["count"] == 3


def test_message_lists_five_arcs_and_counts_the_rest(tmp_path):
    body = "  wire [1:0] nb;\n  klt_src u_src(.A(in), .Y(nb[1]));\n"
    body += "".join(f"  klt_load u_l{i}(.A(nb[1]), .Z());\n" for i in range(7))
    sdf = _sdf(*(f"(INTERCONNECT u_src.Y u_l{i}.A {_DELAY})" for i in range(7)))

    with pytest.raises(FunctionalVerificationError, match=r"\(\+2 more\)"):
        _reject(tmp_path, _dut(body), sdf)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "  wire w;\n  klt_src u_src(.A(in), .Y(w));\n"
            "  klt_load u_l(.A(w), .Z(out));\n",
            id="scalar",
        ),
        pytest.param(
            "  wire \\nb[2] ;\n  klt_src u_src(.A(in), .Y(\\nb[2] ));\n"
            "  klt_load u_l(.A(\\nb[2] ), .Z(out));\n",
            id="scalar-named-like-a-bit",
        ),
        pytest.param(
            "  wire [0:0] nb;\n  klt_src u_src(.A(in), .Y(nb[0]));\n"
            "  klt_load u_l(.A(nb[0]), .Z(out));\n",
            id="one-bit-vector",
        ),
        pytest.param(
            "  wire [3:0] nb;\n  klt_src u_src(.A(in), .Y(nb[1]));\n"
            "  klt_load u_l(.A(nb[2]), .Z(out));\n",
            id="different-bits",
        ),
    ],
)
def test_other_nets_are_not_refused(tmp_path, body):
    _reject(tmp_path, _dut(body), _sdf(f"(INTERCONNECT u_src.Y u_l.A {_DELAY})"))


def test_port_bits_and_unresolved_endpoints_are_not_refused(tmp_path):
    body = (
        "  klt_src u_src(.A(in), .Y(out[1]));\n"
        "  klt_load u_l(.A(out[1]), .Z(out[0]));\n"
    )
    dut = _dut(body, decls="  output [1:0] out;\n")
    _reject(tmp_path, dut, _sdf(f"(INTERCONNECT u_src.Y u_l.A {_DELAY})"))

    _reject(
        tmp_path,
        _DUT_V,
        _sdf(
            f"(INTERCONNECT u_src.Y out1 {_DELAY})",
            f"(INTERCONNECT u_src.Y blk.u_l1.A {_DELAY})",
            f"(INTERCONNECT u_src.Y u_missing.A {_DELAY})",
        ),
    )


def test_unresolvable_scope_and_unparsed_module_are_not_refused(tmp_path):
    sdf = _sdf_text(internal_bus_delay="1.0:1.0:1.0")
    _reject(tmp_path, _DUT_V, sdf, scope="u_no_such_instance")
    behavioural = _DUT_V.replace("assign a = in;", "assign a = in & in;")
    _reject(tmp_path, behavioural, sdf)


def test_prepare_refuses_before_writing_any_build_scaffolding(tmp_path):
    out = tmp_path / "out"
    sdf = {
        "file": _write(
            tmp_path / "route.sdf", _sdf_text(internal_bus_delay="1.0:1.0:1.0")
        ),
        "corner": "typ",
        "entries": "all",
    }

    with pytest.raises(FunctionalVerificationError, match="shared bit"):
        prepare_sdf_annotation(
            sdf,
            engine_version="13.0",
            sources=[_write(tmp_path / "dut.v", _DUT_V)],
            hdl_toplevel="dut",
            verilog_tb=None,
            parameters={},
            user_build_args=[],
            output_dir=str(out),
            pre_dropped_counts={},
            pre_dropped_arcs={},
        )

    assert [path.name for path in out.iterdir()] == ["klt_sdf_snapshot.sdf"]


# --------------------------------------------------------------------------- #
# Measured against raw Icarus: what the refusal leaves alone, and its advice.
# --------------------------------------------------------------------------- #


def _specify(source: str) -> str:
    """Give the two cells the path delays the raw build needs."""
    for pin in ("Y", "Z"):
        source = source.replace(
            f"  assign {pin} = A;\n",
            f"  assign {pin} = A;\n  specify\n    (A => {pin}) = (0.0, 0.0);\n"
            "  endspecify\n",
        )
    return source


def _raw(tmp_path: Path, body: str) -> str:
    """Compile ``body`` with 5 ns from `u_src.Y` to `u_l.A`; return the log."""
    ports = "in, " + ", ".join(f"out{i}" for i in range(1, 9))
    decls = "".join(f"  output out{i};\n" for i in range(1, 9))
    _write(tmp_path / "dut.v", _specify(_dut(body, ports=ports, decls=decls)))
    sdf = _write(
        tmp_path / "route.sdf",
        _sdf("(INTERCONNECT u_src.Y u_l.A (5.0:5.0:5.0) (5.0:5.0:5.0))"),
    )
    tb = _raw_tb_v(sdf).replace(
        "  initial begin\n    #10 in = 1;",
        '  always @(posedge o1) $display("ARRIVED %0t", $time);\n'
        "  initial begin\n    #10 in = 1;",
    )
    _write(tmp_path / "tb.v", tb.replace("#5 $display", "#20 $display"))
    return _compile_and_run(tmp_path)


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "  wire \\nb[2] ;\n  klt_src u_src(.A(in), .Y(\\nb[2] ));\n"
            "  klt_load u_l(.A(\\nb[2] ), .Z(out1));\n",
            id="scalar-named-like-a-bit",
        ),
        pytest.param(
            "  wire [0:0] nb;\n  klt_src u_src(.A(in), .Y(nb[0]));\n"
            "  klt_load u_l(.A(nb[0]), .Z(out1));\n",
            id="one-bit-vector",
        ),
        pytest.param(
            "  wire [3:0] nb;\n  wire w;\n  assign nb[2] = w;\n"
            "  klt_src u_src(.A(in), .Y(w));\n  klt_load u_l(.A(w), .Z(out1));\n",
            id="workaround-scalar-feeds-the-bus",
        ),
    ],
)
def test_real_icarus_annotates_the_nets_left_alone(tmp_path, body):
    transcript = _raw(tmp_path, body)

    assert "intermodpath" not in transcript
    assert "ARRIVED 15" in transcript


@SKIP_NO_ICARUS
def test_real_icarus_rejects_the_refused_shape_through_an_alias(tmp_path):
    body = (
        "  wire [3:0] nb;\n  wire w;\n  assign w = nb[2];\n"
        "  klt_src u_src(.A(in), .Y(nb[2]));\n  klt_load u_l(.A(w), .Z(out1));\n"
    )

    assert "Could not find intermodpath!" in _raw(tmp_path, body)
    with pytest.raises(FunctionalVerificationError, match=r"shared bit 'nb\[2\]'"):
        _reject(
            tmp_path,
            _dut(body, ports="in, out1", decls="  output out1;\n"),
            _sdf(f"(INTERCONNECT u_src.Y u_l.A {_DELAY})"),
        )
