"""Scoped alias normalization must use the module whose pins the SDF names."""

import pytest

from klayout_tools.functional_verification import FunctionalVerificationError
from test_functional_verification_sdf_output_alias import DELAY, ZERO, _request
from test_functional_verification_sdf_scope_ports import _prepare

_CLASS = "zero_delay_alias_port_interconnect"
_ARC = "INTERCONNECT u_q.out y[0]"
_SIBLING = "INTERCONNECT u_q.out u_g2.in"


def _stage(tmp_path, wiring, delay, *, shadow=False, scope="u_dut"):
    _request(tmp_path, wiring, delays=(delay, ZERO))
    design = tmp_path / "design.v"
    if wiring == "separate_cell":
        # y[0] has its own assign, y[1] has just its cell driver. This is a
        # valid mixed drive pattern that cannot use the whole-vector rewrite.
        design.write_text(design.read_text().replace("assign y[1] = b1;", ""))
    body = "bus_fanout_out u_dut (.d(d), .y(y));"
    if shadow:
        body = (
            "wire [1:0] bits; wire mirror;\n"
            "bus_fanout_out u_dut (.d(d), .y(bits));\n"
            "assign y[0] = mirror; assign mirror = bits[0];\n"
            "klt_buf shadow (.in(bits[1]), .out(y[1]));"
        )
    tb = tmp_path / "tb.v"
    tb.write_text(
        f"module tb (input wire d, output wire [1:0] y);\n{body}\nendmodule\n"
    )
    route = tmp_path / "route.sdf"
    route.write_text(
        "".join(
            line
            for line in route.read_text().splitlines(keepends=True)
            if "INTERCONNECT u_q1.out y[1]" not in line
        )
    )
    sdf = {"file": str(route), "corner": "typ", "entries": "all"}
    if scope:
        sdf["scope"] = scope
    return sdf, [str(tb), str(design)]


def test_zero_delay_dut_alias_is_dropped(tmp_path):
    sdf, sources = _stage(tmp_path, "separate_cell", ZERO)
    _, counts, annotated = _prepare(sdf, sources, tmp_path / "out")
    assert counts == {_CLASS: 1}
    assert _ARC not in annotated
    assert _SIBLING in annotated


def test_nonzero_dut_alias_is_refused_before_build(tmp_path):
    sdf, sources = _stage(tmp_path, "separate_cell", DELAY)
    with pytest.raises(FunctionalVerificationError, match=r"u_q\.out.*y\[0\]"):
        _prepare(sdf, sources, tmp_path / "out")


@pytest.mark.parametrize("delay", [ZERO, DELAY])
def test_alias_only_in_bench_preserves_dut_arc(tmp_path, delay):
    sdf, sources = _stage(tmp_path, "direct", delay, shadow=True)
    _, counts, annotated = _prepare(sdf, sources, tmp_path / "out")
    assert _CLASS not in counts
    assert f"{_ARC} {delay}" in annotated
    assert _SIBLING in annotated


def test_rewrite_uses_the_scoped_dut(tmp_path):
    sdf, sources = _stage(tmp_path, "separate", DELAY)
    prepared, counts, annotated = _prepare(sdf, sources, tmp_path / "out")
    assert _CLASS not in counts
    assert [(row["port"], row["bits"]) for row in prepared.output_concat] == [("y", 2)]
    assert f"{_ARC} {DELAY}" in annotated


@pytest.mark.parametrize("scope", ["tb", "missing"])
def test_fallback_keeps_the_bench_alias(tmp_path, scope):
    sdf, sources = _stage(tmp_path, "direct", ZERO, shadow=True, scope=scope)
    _, counts, annotated = _prepare(sdf, sources, tmp_path / "out")
    assert counts == {_CLASS: 1}
    assert _ARC not in annotated
    assert _SIBLING in annotated


def test_unwrapped_alias_keeps_its_zero_delay_drop(tmp_path):
    sdf, sources = _stage(tmp_path, "separate_cell", ZERO, scope=None)
    design = tmp_path / "design.v"
    design.write_text(design.read_text().replace("module bus_fanout_out", "module tb"))
    route = tmp_path / "route.sdf"
    route.write_text(route.read_text().replace('"bus_fanout_out"', '"tb"'))
    _, counts, annotated = _prepare(sdf, [sources[1]], tmp_path / "out")
    assert counts == {_CLASS: 1}
    assert _ARC not in annotated
    assert _SIBLING in annotated
