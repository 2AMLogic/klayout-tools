"""Proof order, fallback and evidence for the transition-first request."""

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv_fsm_reset, equiv_sequential
from klayout_tools.cli import main
from klayout_tools.equiv import EquivError, run_equiv
from klayout_tools.equiv_transition import ANALYSIS_SCRIPT, PROOF_SCRIPT
from test_equiv_fsm_encoding import _COUNTER_MAP, _COUNTER_RTL, _RING_RTL
from test_equiv_transition import (
    _NEXT_STATE_GOLD,
    _OUTPUT_FAULT_GATE,
    STAGE1_SCRIPT,
    STAGE2_SCRIPT,
    _codes,
    _request,
)

needs_yosys = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")

_SHIFT = """\
module top(input clk, a, b, d, output q);
  wire en = a & b;
  wire e0 = en, e1 = en;
  reg [7:0] r;
  always @(posedge clk) begin
    if (e0) r[3:0] <= {r[2:0], d};
    if (e1) r[7:4] <= r[6:3];
  end
  assign q = r[7];
endmodule
"""


def _options(request, **fields):
    path = Path(request)
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))
    return request


@pytest.fixture
def calls(monkeypatch):
    launched = []
    real = equiv_sequential._run_yosys_subprocess

    def record(script, timeout_s, *args, **kwargs):
        launched.append((Path(script).name, timeout_s))
        return real(script, timeout_s, *args, **kwargs)

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", record)
    return launched


@needs_yosys
def test_buffer_tree_skips_stage1_even_with_an_existing_checkpoint(tmp_path, calls):
    buffered = _SHIFT.replace(
        "wire e0 = en, e1 = en;", "wire e0, e1; buf(e0,en), (e1,en);"
    )
    request = _request(tmp_path, _SHIFT, buffered)
    assert run_equiv(request)["status"] == "equivalent"
    _options(request, transition_first=True)
    for resume in (False, True):
        calls.clear()
        report = run_equiv(request, resume=resume)
        assert [name for name, _ in calls] == [ANALYSIS_SCRIPT, PROOF_SCRIPT]
        assert report["status"] == "equivalent"
        assert _codes(report) == ["equiv_transition_proven"]
        assert report["transition_check"]["registers"]["mapped"] == 8
        assert report["coverage"]["output_bits"]["count"] == 1
        assert report["coverage"]["equiv_cells"] is None
        assert report["coverage"]["registers"] is None
        assert all(
            report["artifacts"][key] is None
            for key in (
                "script_path",
                "netlist_path",
                "log_path",
                "stage2_script_path",
            )
        )
        assert not (Path(report["artifacts"]["attempt_dir"]) / STAGE1_SCRIPT).exists()
        if resume:
            assert report["resume"]["resumed_stage"] == 0


@needs_yosys
def test_output_fault_runs_transition_once_and_preserves_fallback_budgets(
    tmp_path, calls
):
    request = _options(
        _request(tmp_path, _NEXT_STATE_GOLD, _OUTPUT_FAULT_GATE),
        transition_first=True,
        timeout_s=17,
    )
    for resume in (False, True):
        calls.clear()
        report = run_equiv(request, resume=resume)
        scripts = [name for name, _ in calls]
        assert scripts[:2] == [ANALYSIS_SCRIPT, PROOF_SCRIPT]
        if resume:
            assert scripts[2:-1] == []
        else:
            assert calls[2] == (STAGE1_SCRIPT, 17)
            assert set(scripts[2:-1]) == {STAGE1_SCRIPT}
        assert calls[-1] == (STAGE2_SCRIPT, 17)
        assert report["status"] == "counterexample"
        assert report["transition_check"]["violations"] == ["out.y[0]"]
        assert _codes(report).count("equiv_transition_not_proven") == 1
        if resume:
            assert report["resume"]["resumed_stage"] == 1


@needs_yosys
def test_transition_first_requires_boolean(tmp_path):
    request = _options(_request(tmp_path, _SHIFT, _SHIFT), transition_first="false")
    with pytest.raises(EquivError, match="request.transition_first"):
        run_equiv(request)


@needs_yosys
@pytest.mark.parametrize("port", ["a", "q"])
def test_early_proof_validates_reset_input(tmp_path, calls, port):
    request = _options(
        _request(tmp_path, _SHIFT, _SHIFT),
        transition_first=True,
        reset={"input": port, "active_level": 1},
    )
    if port == "q":
        with pytest.raises(EquivError, match="request.reset.input"):
            run_equiv(request)
    else:
        assert run_equiv(request)["status"] == "equivalent"
    assert STAGE1_SCRIPT not in dict(calls)


@needs_yosys
def test_cli_text_points_at_the_early_proof(tmp_path, capsys):
    request = _options(_request(tmp_path, _SHIFT, _SHIFT), transition_first=True)
    assert main(["equiv", request, "--format", "text"]) == 0
    output = capsys.readouterr().out
    assert "transition script: " in output and PROOF_SCRIPT in output
    assert "transition log: " in output and "equiv_seq_transition.log" in output
    assert "script: None" not in output


@needs_yosys
@pytest.mark.parametrize("recoded", [True, False])
def test_fsm_map_still_requires_the_reset_base_case(tmp_path, calls, recoded):
    # The recoded pair needs stage 1's map. The identical counters prove by
    # transition alone, but a map for a missing register cannot prove a start.
    gate = _RING_RTL if recoded else _COUNTER_RTL
    encoding = (
        _COUNTER_MAP if recoded else _COUNTER_MAP.replace("top state", "top missing")
    )
    (tmp_path / "map.enc").write_text(encoding)
    request = _options(
        _request(tmp_path, _COUNTER_RTL, gate),
        fsm_encoding="map.enc",
        transition_first=True,
    )
    for resume in (False, True):
        calls.clear()
        report = run_equiv(request, resume=resume)
        scripts = [name for name, _ in calls]
        assert scripts.count(ANALYSIS_SCRIPT) == 1
        assert equiv_fsm_reset.ANALYSIS_SCRIPT in scripts
        assert (STAGE1_SCRIPT in scripts) == (recoded and not resume)
        analysis = Path(report["artifacts"]["attempt_dir"], ANALYSIS_SCRIPT).read_text()
        assert "-encfile" not in analysis
        if recoded:
            assert report["transition_check"]["status"] == "unsupported"
            assert report["reset_check"]["status"] == "proven"
            assert report["status"] == "equivalent"
        else:
            assert report["transition_check"]["status"] == "proven"
            assert report["reset_check"]["status"] == "inconclusive"
            assert report["status"] == "inconclusive"
