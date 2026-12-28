"""``klt synthesize --verify-equivalence --equiv-engine yosys-sequential`` on
a design whose state machine Yosys re-encodes (issue #10176).

``synth`` recodes every FSM it detects, so the netlist's state register is
not the RTL's and the sequential gate, which pairs registers by name, failed
a correct synthesis run. The run now writes the recoding as
``<top>_fsm.enc`` (``synth -encfile``), reports it as ``fsm_encoding_path``
and hands it to the gate. Real Yosys, a real liberty and the real pipeline,
mirroring ``tests/test_synthesize_equiv_gate.py``'s own tier: the gate
passes the recoded design, fails hard on the issue's own state-D mutant
(the ``and2`` driving one state bit's D input replaced by an ``or2``, which
reaches a two-hot code and diverges from the RTL on ``din = 1, 1, 0``), and
reports no map when there is no state machine.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import test_synthesize_equiv_gate
from klayout_tools import synthesize, synthesize_abc
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from klayout_tools.synthesize_equiv_declarations import build_equiv_request
from test_synthesize_equiv_gate import (
    _ADDER4_RTL,
    _REAL_CELL_LIBRARY,
    _netlist_path_from_script,
    _synth_netlist_path,
    _write,
    _write_request,
)

# The gate module's own skip guards (a real Yosys, iverilog and liberty) and
# its PDK fixture, imported rather than duplicated: a test module in this
# repo does not re-derive the host's cell library.
pytestmark = test_synthesize_equiv_gate.pytestmark
_pdk_env = test_synthesize_equiv_gate._pdk_env

# The issue's reproducer: a three-state sequence detector. `synth` recodes
# `state` from two bits to one-hot, so the netlist has four registers where
# the RTL has three.
_SEQDET_RTL = """\
module seqdet(input clk, input rst_n, input din, output reg hit);
  reg [1:0] state;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      state <= 2'd0;
      hit   <= 1'b0;
    end else begin
      hit <= 1'b0;
      if (state == 2'd0) begin
        if (din) state <= 2'd1;
      end else if (state == 2'd1) begin
        if (din) state <= 2'd2;
        else     state <= 2'd0;
      end else if (state == 2'd2) begin
        if (!din) begin
          state <= 2'd0;
          hit   <= 1'b1;
        end
      end else begin
        state <= 2'd0;
      end
    end
endmodule
"""

#: The one ``and2`` of the synthesized detector drives one state bit's D
#: input (``din & state[0]``). The issue's mutant swaps it for an ``or2`` on
#: the same pins -- every library here names both cells with the same pins
#: -- which reaches a two-hot code and diverges from the RTL on 1, 1, 0.
_STATE_D_AND_RE = re.compile(r"__and2_(\d+) (\w+) \(")


def _seqdet_request(directory: Path) -> str:
    _, _, cell_library, corner = _REAL_CELL_LIBRARY
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / "seqdet.v", _SEQDET_RTL)
    return _write_request(
        directory / "synth.json",
        {
            "sources": ["seqdet.v"],
            "hdl_toplevel": "seqdet",
            "pdk": {"cell_library": cell_library, "corner": corner},
        },
    )


def _fsm_encoding_path(request_path: str, report: dict) -> Path:
    field = report["fsm_encoding_path"]
    assert field is not None, "a recoded design reports its encoding map"
    return Path(
        _synth_netlist_path(request_path, "seqdet", report["run_id"])
    ).with_name("seqdet_fsm.enc")


# --------------------------------------------------------------------------- #
# Without Yosys: the response field and the gate's request
# --------------------------------------------------------------------------- #


def _response_with_map(tmp_path: Path, text: str | None) -> dict:
    response = {
        "hdl_toplevel": "seqdet",
        "netlist_path": None,
        "script_path": None,
        "run_script_path": None,
        "provenance": {},
    }
    netlist = tmp_path / "seqdet_synth.v"
    netlist.write_text("", encoding="utf-8")
    if text is not None:
        netlist.with_name("seqdet_fsm.enc").write_text(text, encoding="utf-8")
    synthesize_abc.record_fsm_encoding(response, str(netlist), repo_root=None)
    return response


def test_response_reports_the_map_in_key_order_or_null(tmp_path):
    response = _response_with_map(tmp_path, ".fsm seqdet state\n.map 00 --1\n")
    assert list(response) == [
        "hdl_toplevel",
        "netlist_path",
        "script_path",
        "run_script_path",
        "fsm_encoding_path",
        "provenance",
    ]
    assert response["fsm_encoding_path"] == {
        "path": None,
        "scope": "external",
    }
    # No state machine: Yosys left an empty file, and nothing is reported.
    assert _response_with_map(tmp_path, " \n")["fsm_encoding_path"] is None
    assert _response_with_map(tmp_path, None)["fsm_encoding_path"] is None


def _gate_request(tmp_path: Path, engine: str | None, text: str | None) -> dict:
    netlist = tmp_path / "seqdet_synth.v"
    netlist.write_text("", encoding="utf-8")
    if text is not None:
        netlist.with_name("seqdet_fsm.enc").write_text(text, encoding="utf-8")
    return build_equiv_request(
        sources=[str(tmp_path / "seqdet.v")],
        hdl_toplevel="seqdet",
        netlist_path=str(netlist),
        liberty_path=str(tmp_path / "lib.lib"),
        engine=engine,
        parameters=None,
        defines=None,
        macro_inputs=(),
    )


@pytest.mark.parametrize("engine", ["yosys", None])
def test_gate_request_names_no_map_for_the_combinational_engine(tmp_path, engine):
    request = _gate_request(tmp_path, engine, ".fsm seqdet state\n.map 00 --1\n")
    assert "fsm_encoding" not in request


def test_gate_request_names_the_map_for_the_sequential_engine(tmp_path):
    encoding = str(tmp_path / "seqdet_fsm.enc")
    request = _gate_request(
        tmp_path, "yosys-sequential", ".fsm seqdet state\n.map 00 1\n"
    )
    assert request["fsm_encoding"] == encoding
    assert _gate_request(tmp_path, "yosys-sequential", "") == {
        "gold": {"sources": [str(tmp_path / "seqdet.v")], "top": "seqdet"},
        "gate": {
            "sources": [str(tmp_path / "seqdet_synth.v")],
            "top": "seqdet",
            "liberty": str(tmp_path / "lib.lib"),
        },
        "engine": "yosys-sequential",
    }


# --------------------------------------------------------------------------- #
# Real Yosys and a real liberty, through the pipeline
# --------------------------------------------------------------------------- #


def test_sequential_gate_proves_a_recoded_design(tmp_path, _pdk_env):
    request = _seqdet_request(tmp_path)

    report = run_synthesize(
        request, verify_equivalence=True, equiv_engine="yosys-sequential"
    )

    assert report["status"] == "ok"
    assert report["equivalence"]["status"] == "equivalent"
    assert report["equivalence"]["engine"] == "yosys-sequential"
    encoding = _fsm_encoding_path(request, report)
    assert encoding.read_text(encoding="utf-8").startswith(".fsm seqdet state\n")
    gate_request = json.loads(
        (
            Path(_synth_netlist_path(request, "seqdet", report["run_id"])).parent
            / "equiv_request_seqdet.json"
        ).read_text(encoding="utf-8")
    )
    assert gate_request["fsm_encoding"] == str(encoding)


#: The detector with its reset synchronous (issue #10270): both registers are
#: plain flip-flops and the reset is a term of their next-state logic, so
#: nothing in the netlist names it.
_SYNC_SEQDET_RTL = _SEQDET_RTL.replace("posedge clk or negedge rst_n", "posedge clk")


def test_sequential_gate_proves_a_recoded_design_with_a_synchronous_reset(
    tmp_path, _pdk_env
):
    """The base case finds the reset by what it does -- held active, with the
    clock ticking, it drives the state registers from every initial state --
    and proves the recoded netlist from the start it gives."""

    request = _seqdet_request(tmp_path)
    _write(tmp_path / "seqdet.v", _SYNC_SEQDET_RTL)

    report = run_synthesize(
        request, verify_equivalence=True, equiv_engine="yosys-sequential"
    )

    assert report["status"] == "ok"
    # Only a proven reset base case lets a recoded pair reach `equivalent`.
    assert report["equivalence"]["status"] == "equivalent"
    encoding = _fsm_encoding_path(request, report)
    assert encoding.read_text(encoding="utf-8") == (
        ".fsm seqdet state\n.map 00 --1\n.map 10 -1-\n.map 01 1--\n"
    )


#: The detector with its register named as Yosys names one inside a generate
#: block (``g[0].state``) and as an escaped identifier (``fsm-reg``).
_GENERATED_RTL = _SEQDET_RTL.replace(
    "  reg [1:0] state;\n",
    "  genvar i;\n  generate for (i = 0; i < 1; i = i + 1) begin : g\n"
    "  reg [1:0] state;\n",
).replace("endmodule", "  end endgenerate\nendmodule")
_ESCAPED_RTL = _SEQDET_RTL.replace("state", "\\fsm-reg ")
#: ``(* keep *)`` on the state register: the script's ``proc``/``setattr`` pair
#: (issue #10908) marks its flops before ``synth``, which still recodes them.
_KEEP_RTL = _SEQDET_RTL.replace("  reg [1:0] state;", "  (* keep *) reg [1:0] state;")


@pytest.mark.parametrize(
    ("rtl", "name"),
    [
        (_GENERATED_RTL, "g[0].state"),
        (_ESCAPED_RTL, "fsm-reg"),
        (_KEEP_RTL, "state"),
    ],
)
def test_sequential_gate_reads_the_names_synth_writes(tmp_path, _pdk_env, rtl, name):
    request = _seqdet_request(tmp_path)
    _write(tmp_path / "seqdet.v", rtl)

    report = run_synthesize(
        request, verify_equivalence=True, equiv_engine="yosys-sequential"
    )

    assert report["equivalence"]["status"] == "equivalent"
    encoding = _fsm_encoding_path(request, report)
    assert encoding.read_text(encoding="utf-8").startswith(f".fsm seqdet {name}\n")


def test_sequential_gate_fails_hard_on_the_state_d_mutant(
    tmp_path, monkeypatch, _pdk_env
):
    good_request = _seqdet_request(tmp_path / "good")
    good = run_synthesize(good_request)
    netlist = Path(_synth_netlist_path(good_request, "seqdet", good["run_id"]))
    original = netlist.read_text(encoding="utf-8")
    matches = _STATE_D_AND_RE.findall(original)
    assert len(matches) == 1, original
    mutant = _STATE_D_AND_RE.sub(r"__or2_\1 \2 (", original)
    assert mutant != original

    target_request = _seqdet_request(tmp_path / "target")
    real_run_yosys = synthesize._run_yosys

    def _seed_mutant(script_path: str, **kwargs) -> str:
        log_text = real_run_yosys(script_path, **kwargs)
        text = Path(script_path).read_text(encoding="utf-8")
        if not any(
            line.startswith("write_verilog -noattr ") for line in text.splitlines()
        ):
            return log_text
        Path(_netlist_path_from_script(script_path)).write_text(
            mutant, encoding="utf-8"
        )
        return log_text

    monkeypatch.setattr(synthesize, "_run_yosys", _seed_mutant)
    with pytest.raises(SynthesizeError, match="NOT equivalent|did not reach a verdict"):
        run_synthesize(
            target_request, verify_equivalence=True, equiv_engine="yosys-sequential"
        )


def test_no_state_machine_reports_no_map(tmp_path, _pdk_env):
    _, _, cell_library, corner = _REAL_CELL_LIBRARY
    _write(tmp_path / "adder4.v", _ADDER4_RTL)
    request = _write_request(
        tmp_path / "synth.json",
        {
            "sources": ["adder4.v"],
            "hdl_toplevel": "adder4",
            "pdk": {"cell_library": cell_library, "corner": corner},
        },
    )

    report = run_synthesize(request, verify_equivalence=True)

    assert report["status"] == "ok"
    assert report["fsm_encoding_path"] is None
    # Yosys leaves an empty file behind; the gate's request names no map.
    encfile = Path(_synth_netlist_path(request, "adder4", report["run_id"])).with_name(
        "adder4_fsm.enc"
    )
    assert encfile.read_text(encoding="utf-8") == ""
    gate_request = json.loads(
        (encfile.parent / "equiv_request_adder4.json").read_text(encoding="utf-8")
    )
    assert "fsm_encoding" not in gate_request


def test_synthesis_script_records_the_map_beside_the_netlist(tmp_path, _pdk_env):
    request = _seqdet_request(tmp_path)
    report = run_synthesize(request)

    run_dir = Path(_synth_netlist_path(request, "seqdet", report["run_id"])).parent
    for name in ("synth_seqdet.ys", "synth_seqdet.run.ys"):
        text = (run_dir / name).read_text(encoding="utf-8")
        assert re.search(r"^synth -top seqdet -encfile \S*seqdet_fsm\.enc$", text, re.M)
    # The map is an output: the netlist itself is what it was without it.
    assert (run_dir / "seqdet_fsm.enc").read_text(encoding="utf-8") == (
        ".fsm seqdet state\n.map 00 --1\n.map 10 -1-\n.map 01 1--\n"
    )
