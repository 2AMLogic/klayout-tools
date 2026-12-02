"""SDF instance pins and internal nets are relative to the annotated DUT."""

import json
import re
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification import run_functional_verification
from test_functional_verification_sdf_internal_bit_select import _DUT_V, _sdf_text
from test_functional_verification_sdf_internal_bit_select_live import (
    _TESTBENCH_PY,
    _compile_and_run,
    _raw_tb_v,
)
from test_functional_verification_sdf_scope_ports import _prepare

_CLASS = "zero_delay_internal_bus_net_interconnect"
_BUS_ARCS = {("u_src.Y", f"u_l{i}.A") for i in range(1, 5)}
_SCALAR_ARCS = {("u_w.Y", f"u_w{i}.A") for i in range(1, 5)}


def _stage(tmp_path, *, tied=False, shadow=False):
    outputs = [f"out{i}" for i in range(1, 9)]
    ports = ", ".join(outputs)
    directions = "\n".join(f"output {name};" for name in outputs)
    bindings = ", ".join(f".{p}({p})" for p in outputs)
    connection = "1'b0" if tied else "in"
    # On the bench, the instance names used by the scalar DUT arcs instead
    # meet on a bit of a bus. They must have no influence on DUT-relative SDF.
    decoys = ""
    if shadow:
        decoys = (
            "wire [3:0] soc_bus;\n"
            "klt_src u_w (.A(in), .Y(soc_bus[2]));\n"
            + "".join(
                f"wire spare{i}; klt_load u_w{i} (.A(soc_bus[2]), .Z(spare{i}));\n"
                for i in range(1, 5)
            )
        )
    bench = tmp_path / "tb.v"
    bench.write_text(
        f"module tb (in, {ports});\ninput in;\n{directions}\n"
        f"{decoys}dut u_dut (.in({connection}), {bindings});\nendmodule\n"
    )
    dut = tmp_path / "dut.v"
    dut.write_text(_DUT_V)
    route = tmp_path / "route.sdf"
    route.write_text(_sdf_text())
    sdf = {"file": str(route), "corner": "typ", "entries": "all", "scope": "u_dut"}
    return sdf, [str(bench), str(dut)]


def _arcs(text):
    return set(re.findall(r"\(INTERCONNECT\s+(\S+)\s+(\S+)", text))


@pytest.mark.parametrize(
    ("tied", "shadow"), [(False, False), (True, False), (False, True)]
)
def test_only_internal_dut_bus_entries_are_dropped(tmp_path, tied, shadow):
    sdf, sources = _stage(tmp_path, tied=tied, shadow=shadow)
    _, counts, annotated = _prepare(sdf, sources, tmp_path / "out")

    original = _arcs(Path(sdf["file"]).read_text())
    assert counts == {_CLASS: 4}
    assert original - _arcs(annotated) == _BUS_ARCS
    assert _arcs(annotated) == _SCALAR_ARCS


@SKIP_NO_COCOTB
@SKIP_NO_ICARUS
def test_wrapped_dut_runs_after_four_raw_annotation_errors(tmp_path):
    sdf, sources = _stage(tmp_path)
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "dut.v").write_text(_DUT_V)
    (raw / "tb.v").write_text(_raw_tb_v(sdf["file"]))
    transcript = _compile_and_run(raw)
    assert transcript.count("Could not insert intermodpath!") == 4
    assert "DONE" in transcript

    (tmp_path / "test_dut.py").write_text(
        _TESTBENCH_PY
        + "    for i in range(1, 9):\n"
        + '        assert int(getattr(dut, f"out{i}").value) == 1\n'
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "icarus",
                "sources": sources,
                "hdl_toplevel": "tb",
                "testbench": {"module": "test_dut"},
                "options": {"sdf": sdf},
            }
        )
    )
    report = run_functional_verification(str(request))
    assert report["status"] == "pass"
    assert report["environment"]["sdf"]["dropped"][_CLASS]["count"] == 4
