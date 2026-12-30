"""Pair the Q bits of a state-preserving netlist with a separate Yosys proc run."""

import json
import re
import shutil
import subprocess

import pytest

from klayout_tools import env_provenance, synthesize
from test_synthesize import _REAL_SKY130_VARIANT, _base_request
from test_synthesize_preserve_state import (
    _TARGETS,
    _state_bits,
    _synthesize,
    needs_yosys,
)

_BUMP = """\
module ex(input clk, input rst_n, input en, input [3:0] a, output reg [3:0] q);
  function automatic [3:0] bump;
    input reg [3:0] x;
    reg [3:0] t;
    begin : body
      reg signed [31:0] i;
      t = x;
      for (i = 0; i < 4; i = i + 1) if (a[i]) t[i] = ~x[i];
      bump = t;
    end
  endfunction
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 4'd0;
    else if (en) q <= bump(q);
endmodule
"""
_TASK = r"""module top(input clk, input en, input [3:0] a, output reg [3:0] q);
  task automatic \$foo (input [3:0] x, output [3:0] y);
    reg [3:0] tmp;
    begin tmp = ~x; y = tmp; end
  endtask
  always @(posedge clk) begin
    \$foo (a,q);
    for (integer k = 0; k < 4; k = k + 1) if (en) q[k] <= a[k];
  end
endmodule
"""


def _write_function_design(root):
    # The same function name, source basename and call line in both modules.
    for directory, rtl in (
        (
            "src",
            _BUMP.replace("q);", "q, output [3:0] child_q);", 1).replace(
                "endmodule", "  leaf u(clk, rst_n, en, a, child_q);\nendmodule"
            ),
        ),
        ("child", _BUMP.replace("module ex(", "module leaf(")),
    ):
        (root / directory).mkdir(parents=True)
        (root / directory / "ex.v").write_text(rtl)
    return ["src/ex.v", "child/ex.v"]


def _function_run(root, sources, target, **extra):
    pdk = {"cell_library": "generic"}
    kwargs = {}
    if target == "sky130":
        pdk = {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"}
        kwargs["pdk_root"], kwargs["pdk_variant"] = _REAL_SKY130_VARIANT
    request = root / "request.json"
    request.write_text(
        json.dumps(
            _base_request(
                sources=sources,
                synthesis={"preserve_state": True},
                hdl_toplevel="ex",
                pdk=pdk,
                **extra,
            )
        )
    )
    return synthesize.run_synthesize(str(request), **kwargs)


def _proc_bits(root, sources):
    """The Q bits and names before mapping, directly from Yosys RTLIL."""
    script = [
        *(f"read_verilog {source}" for source in sources),
        "hierarchy -top ex",
        "proc",
        "write_json proc.json",
    ]
    subprocess.run(["yosys", "-Qq", "-p", "; ".join(script)], cwd=root, check=True)
    modules = json.loads((root / "proc.json").read_text())["modules"]
    found = {}
    for module, data in modules.items():
        driven = {
            bit
            for cell in data["cells"].values()
            if cell["type"] in {"$dff", "$adff"}
            for bit in cell["connections"]["Q"]
        }
        found[module] = sorted(
            f"{name}[{i}]"
            for name, net in data["netnames"].items()
            if not net["hide_name"]
            for i, bit in enumerate(net["bits"])
            if bit in driven
        )
    return found


@pytest.mark.parametrize("target", _TARGETS)
def test_every_function_bit_pairs_with_proc_in_both_modules(tmp_path, target):
    (tmp_path / ".git").mkdir()
    sources = _write_function_design(tmp_path)
    report = _function_run(tmp_path, sources, target)
    original = _proc_bits(tmp_path, sources)
    names = report["netlist_name_map"]
    assert {mod: len(bits) for mod, bits in original.items()} == {"ex": 48, "leaf": 48}
    mapped = _state_bits(tmp_path, report, target)
    assert mapped.keys() == original.keys()
    for module, bits in mapped.items():
        paired = []
        for bit in bits:
            name, index = bit.rsplit("[", 1)
            paired.append(f"{names.get(name, name)}[{index}")
        assert sorted(paired) == original[module]
    assert len(names) == 8  # argument, local, result and body.i in each module


@pytest.mark.parametrize("target", _TARGETS)
def test_task_and_for_header_bits_survive(tmp_path, target):
    report = _synthesize(
        tmp_path, _TASK, target, {"preserve_state": True}, name="task.sv"
    )
    bits = _state_bits(tmp_path, report, target)["top"]
    loop = next(bit.split("[")[0] for bit in bits if re.fullmatch(r"_\d+_\[0\]", bit))
    task = next(bit.removesuffix(".x[0]") for bit in bits if bit.endswith(".x[0]"))
    assert task.removeprefix("\\").startswith("$foo$func$task.sv:")
    expected = [
        f"{name}[{i}]"
        for name in ("q", f"{task}.x", f"{task}.y", f"{task}.tmp")
        for i in range(4)
    ]
    assert bits == sorted(expected + [f"{loop}[{i}]" for i in range(32)])


@needs_yosys
def test_name_map_and_netlist_do_not_depend_on_the_build_root(tmp_path):
    inside = tmp_path / "repo"
    inside.mkdir()
    (inside / ".git").mkdir()
    plain = tmp_path / "plain"
    outputs = []
    for root in (inside, plain):
        sources = _write_function_design(root)
        report = _function_run(root, sources, "generic")
        netlist = root / ".klt" / "synthesize" / report["run_id"] / "ex_synth.v"
        data = netlist.read_bytes()
        assert all(
            fragment not in data
            for fragment in (str(root).encode(), b"src/", b"child/")
        )
        names = report["netlist_name_map"]
        for source in sources:
            assert any(f"$func${source}:" in name for name in names.values())
        # A committed report names no host directory, in a repository or not.
        assert str(root) not in json.dumps(report)
        assert env_provenance.find_absolute_path_fields(report) == []
        outputs.append((data, report["netlist_sha256"], names))
    assert outputs[0] == outputs[1]


@needs_yosys
@pytest.mark.skipif(shutil.which("sv2v") is None, reason="requires sv2v")
def test_rerun_with_a_generated_source_rebuilds_the_name_map(tmp_path):
    (tmp_path / ".git").mkdir()
    sources = _write_function_design(tmp_path)
    report = _function_run(tmp_path, sources, "generic", sv_frontend="sv2v")
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(report))
    rerun = synthesize.rerun_synthesize_report(
        str(committed), str(tmp_path / "request.json")
    )
    assert rerun["status"] == "match", rerun
    fresh = rerun["fresh"]
    assert fresh["netlist_sha256"] == report["netlist_sha256"]
    assert fresh["netlist_name_map"].keys() == report["netlist_name_map"].keys()
    for run in (report, fresh):
        names = run["netlist_name_map"].values()
        assert names and all(f"/{run['run_id']}/ex_sv2v.v:" in name for name in names)
