"""A gate-level request consuming the pinned ASAP7 model root (issue #8772).

The downstream half of ``test_pdk_asap7_models.py``: ``klt
functional-verification`` resolves the five models from the acquired root
through the ``request.pdk`` descriptor route, from a project that holds none
of them. Same hermetic upstream (fixture bytes whose digests replace the real
pin table); needs ``iverilog``/``vvp``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools.cli import main
from klayout_tools.pdk_asap7_models import PinnedModel
from test_pdk_asap7_models import LIBRARY, _run_json, isolate, make_upstream


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    isolate(monkeypatch, tmp_path)


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    return make_upstream(tmp_path, monkeypatch)


GATE_NETLIST = """`timescale 1ns/10ps
// Gate-level AND2 + INV: y = a & b, n = ~y.
module nand2_gate(input a, input b, output y, output n);
  wire mid;
  AND2x2_ASAP7_75t_R u_and (.Y(mid), .A(a), .B(b));
  INVx2_ASAP7_75t_R u_inv (.Y(n), .A(mid));
  assign y = mid;
endmodule
"""
# Four vectors, each checked against the AND and the inverter.
BENCH = """`timescale 1ns/10ps
module tb_nand2;
  reg a, b;
  wire y, n;
  integer errors = 0;
  nand2_gate dut(.a(a), .b(b), .y(y), .n(n));
  task check(input exp);
    begin
      #1;
      if (y !== exp || n !== !exp) begin
        $display("FAIL: a=%b b=%b y=%b n=%b want y=%b", a, b, y, n, exp);
        errors = errors + 1;
      end
    end
  endtask
  initial begin
    a = 0; b = 0; check(0);
    a = 0; b = 1; check(0);
    a = 1; b = 0; check(0);
    a = 1; b = 1; check(1);
    if (errors == 0) $display("PASS");
    $finish;
  end
endmodule
"""


# --- the downstream interface, from a separate project ------------------------


def _write_project(project: Path, root: str, *, vectors: str = BENCH) -> Path:
    project.mkdir()
    (project / "nand2_gate.v").write_text(GATE_NETLIST)
    (project / "tb_nand2.v").write_text(vectors)
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    request = project / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.functional_verification.request/1",
                "engine": "icarus",
                "sources": ["nand2_gate.v", "tb_nand2.v"],
                "hdl_toplevel": "nand2_gate",
                "testbench": {
                    "verilog_top": "tb_nand2",
                    "pass_marker": "PASS",
                    "fail_marker": "FAIL",
                },
                "pdk": {"variant": "asap7", "root": root, "cell_library": LIBRARY},
            }
        )
    )
    return request


def _acquire(tmp_path, capsys, upstream) -> tuple[list[PinnedModel], str]:
    url, pins = upstream
    code, acquired, _ = _run_json(capsys, tmp_path / "cache", "--from", url)
    assert code == 0
    return list(pins), acquired["root"]


@SKIP_NO_ICARUS
def test_gate_level_request_resolves_the_models_from_a_separate_project(
    tmp_path, capsys, upstream, monkeypatch
):
    pins, root = _acquire(tmp_path, capsys, upstream)
    _write_project(tmp_path / "chip-block", root)
    monkeypatch.chdir(tmp_path / "chip-block")

    code = main(["functional-verification", "request.json", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert code == 0 and report["status"] == "pass"
    assert (report["test_count"], report["passed_count"]) == (1, 1)
    assert report["tests"][0]["name"] == "tb_nand2"
    sources = report["environment"]["sources"]
    assert sources[:5] == [
        {"path": None, "scope": "external", "sha256": pin.sha256} for pin in pins
    ]
    assert [s["path"] for s in sources[5:]] == ["nand2_gate.v", "tb_nand2.v"]
    # Nothing from the shared root was copied into the project.
    assert not list((tmp_path / "chip-block").rglob("asap7sc7p5t_*.v"))


@SKIP_NO_ICARUS
def test_same_harness_fails_when_one_vector_expects_the_wrong_output(
    tmp_path, capsys, upstream, monkeypatch
):
    pins, root = _acquire(tmp_path, capsys, upstream)
    _write_project(
        tmp_path / "chip-block", root, vectors=BENCH.replace("check(1);", "check(0);")
    )
    monkeypatch.chdir(tmp_path / "chip-block")

    code = main(["functional-verification", "request.json", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert code == 3 and report["status"] == "fail"
    assert report["tests"][0]["error_type"] == "VerilogBenchFailure"
    assert "fail_marker" in report["tests"][0]["error_message"]
    assert [s["sha256"] for s in report["environment"]["sources"][:5]] == [
        pin.sha256 for pin in pins
    ]
