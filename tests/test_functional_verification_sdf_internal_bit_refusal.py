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


# --------------------------------------------------------------------------- #
# Only the module that is compiled may cause a refusal.
# --------------------------------------------------------------------------- #

_BUS_BODY = (
    "  wire [3:0] nb;\n  klt_src u_src(.A(in), .Y(nb[2]));\n"
    "  klt_load u_l(.A(nb[2]), .Z(out1));\n"
)
_SCALAR_BODY = (
    "  wire w;\n  klt_src u_src(.A(in), .Y(w));\n  klt_load u_l(.A(w), .Z(out1));\n"
)
_ARC = f"(INTERCONNECT u_src.Y u_l.A {_DELAY})"


def _module(name: str, body: str) -> str:
    return f"module {name}(in, out1);\n  input in;\n  output out1;\n{body}endmodule\n"


@pytest.mark.parametrize(
    "lookalike",
    [
        pytest.param(_module("dut$alt", _BUS_BODY), id="dollar-suffix"),
        pytest.param(f"/*\n{_module('dut', _BUS_BODY)}*/\n", id="commented-out"),
        pytest.param(
            "".join(f"// {line}\n" for line in _module("dut", _BUS_BODY).splitlines()),
            id="line-commented",
        ),
        pytest.param(
            f"`ifdef KLT_UNSET\n{_module('dut', _BUS_BODY)}`endif\n", id="ifdef"
        ),
    ],
)
def test_a_lookalike_definition_does_not_refuse_the_scalar_module(tmp_path, lookalike):
    source = _CELLS + lookalike + _module("dut", _SCALAR_BODY)

    _reject(tmp_path, source, _sdf(_ARC))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            _module("dut$alt", _SCALAR_BODY) + _module("dut", _BUS_BODY),
            id="after-lookalike",
        ),
        pytest.param(
            f"`ifdef X\n`endif\n(* top = 1 *)\n{_module('dut', _BUS_BODY)}",
            id="attribute-after-closed-conditional",
        ),
        pytest.param(_module("\\dut ", _BUS_BODY), id="escaped-module-name"),
    ],
)
def test_the_one_active_definition_is_refused(tmp_path, source):
    with pytest.raises(FunctionalVerificationError, match=r"shared bit 'nb\[2\]'"):
        _reject(tmp_path, _CELLS + source, _sdf(_ARC))


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            f"`ifndef X\n{_module('dut', _BUS_BODY)}`endif\n", id="guarded-definition"
        ),
        pytest.param(
            _module("dut", f"`ifdef X\n`else\n{_BUS_BODY}`endif\n"),
            id="conditional-body",
        ),
        pytest.param(
            _module("dut", _BUS_BODY) + _module("dut", _SCALAR_BODY),
            id="two-definitions",
        ),
    ],
)
def test_an_ambiguous_definition_is_not_refused(tmp_path, source):
    _reject(tmp_path, _CELLS + source, _sdf(_ARC))


def test_scope_is_resolved_through_the_exact_bench_module(tmp_path):
    bench = "module {name};\n  wire in, o;\n  {child} u_dut(in, o);\nendmodule\n"
    source = (
        _CELLS
        + bench.format(name="tb$alt", child="other")
        + bench.format(name="tb", child="dut")
        + _module("dut", _BUS_BODY)
    )

    with pytest.raises(FunctionalVerificationError, match="shared bit"):
        fvib._reject_sdf_internal_bus_delays(
            _write(tmp_path / "route.sdf", _sdf(_ARC)),
            [_write(tmp_path / "dut.v", source)],
            "tb",
            "u_dut",
        )


def test_a_scalar_named_like_the_bit_does_not_hide_the_bus_arc(tmp_path):
    body = (
        "  wire [3:0] nb;\n  wire \\nb[2] ;\n"
        "  klt_src u_src(.A(in), .Y(nb[2]));\n"
        "  klt_load u_l(.A(nb[2]), .Z(out));\n"
        "  klt_load u_m(.A(\\nb[2] ), .Z());\n"
    )
    sdf = _sdf(_ARC, f"(INTERCONNECT u_src.Y u_m.A {_DELAY})")

    with pytest.raises(FunctionalVerificationError) as excinfo:
        _reject(tmp_path, _dut(body), sdf)

    assert "1 INTERCONNECT arc(s)" in str(excinfo.value)
    assert "u_src.Y → u_l.A (shared bit 'nb[2]')" in str(excinfo.value)
    assert "u_m.A" not in str(excinfo.value)


# --------------------------------------------------------------------------- #
# SDF spelling cannot bypass the refusal or lose the zero-delay count.
# --------------------------------------------------------------------------- #


def _lower_keywords(sdf: str) -> str:
    for word in ("DELAYFILE", "CELLTYPE", "CELL", "INSTANCE", "DELAY"):
        sdf = sdf.replace(f"({word}", f"( {word.lower()}")
    return sdf.replace("(ABSOLUTE", "(absolute").replace(
        "(INTERCONNECT", "(interconnect"
    )


@pytest.mark.parametrize(
    "respell",
    [
        pytest.param(
            lambda sdf: sdf.replace("(INTERCONNECT", "( INTERCONNECT"), id="space"
        ),
        pytest.param(
            lambda sdf: sdf.replace("(INTERCONNECT", "(\n  interconnect"),
            id="newline-lowercase",
        ),
        pytest.param(
            lambda sdf: sdf.replace("u_src.Y ", "u_src.Y /* load (1) */ "),
            id="comment-between-endpoints",
        ),
        pytest.param(
            lambda sdf: sdf.replace("u_src.Y ", "// source (\n u_src.Y // load\n "),
            id="line-comments",
        ),
        pytest.param(_lower_keywords, id="lowercase-file"),
    ],
)
def test_equivalent_spellings_are_refused_and_keep_the_zero_count(tmp_path, respell):
    sdf = respell(
        _sdf_text().replace(
            f"(INTERCONNECT u_src.Y u_l2.A ({_ZERO}) ({_ZERO}))",
            f"(INTERCONNECT u_src.Y u_l2.A {_DELAY})",
        )
    )

    with pytest.raises(FunctionalVerificationError) as excinfo:
        _reject(tmp_path, _DUT_V, sdf)

    assert "1 INTERCONNECT arc(s)" in str(excinfo.value)
    assert "u_src.Y → u_l2.A (shared bit 'soc_bus[3]')" in str(excinfo.value)
    dropped = excinfo.value.details["sdf"]["dropped"]
    assert dropped[fvib.SDF_INTERNAL_BUS_NET_DROPPED_CLASS]["count"] == 3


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


def _raw(tmp_path: Path, body: str, prelude: str = "") -> str:
    """Compile ``body`` with 5 ns from `u_src.Y` to `u_l.A`; return the log.
    ``prelude`` is extra source declared ahead of ``dut``."""
    ports = "in, " + ", ".join(f"out{i}" for i in range(1, 9))
    decls = "".join(f"  output out{i};\n" for i in range(1, 9))
    source = _specify(_dut(body, ports=ports, decls=decls))
    _write(
        tmp_path / "dut.v",
        source.replace("\nmodule dut(", f"\n{prelude}module dut("),
    )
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


@SKIP_NO_ICARUS
def test_real_icarus_delivers_the_scalar_delay_beside_a_lookalike(tmp_path):
    body = (
        "  wire w;\n  klt_src u_src(.A(in), .Y(w));\n  klt_load u_l(.A(w), .Z(out1));\n"
    )
    prelude = (
        "module dut$alt(in, out1);\n  input in;\n  output out1;\n"
        f"{_BUS_BODY}endmodule\n"
    )

    transcript = _raw(tmp_path, body, prelude=prelude)

    assert "intermodpath" not in transcript
    assert "ARRIVED 15" in transcript
    fvib._reject_sdf_internal_bus_delays(
        str(tmp_path / "route.sdf"), [str(tmp_path / "dut.v")], "dut", None
    )
