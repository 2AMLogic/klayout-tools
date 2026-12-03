"""A data-enable flop under `options.initial_state` (issue #8857).

Lives beside `test_functional_verification_initial_state.py` because that
file is at its per-file size ratchet ceiling.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from klayout_tools.reset_coverage import sequential_elements
from test_functional_verification_initial_state import (
    MODELS,
    _request,
    _SeedRecordingRunner,
    _stage,
    _state,
    _stub,
)

# A sky130-shaped enable flop: D reaches the state UDP through the feedback
# mux DE ? D : Q, so the forced D is captured only while DE is 1.
ENABLE_FLOP_MODEL = """\
module sky130_fd_sc_hd__edfxtp_1 (Q, CLK, D, DE, VPWR, VGND, VPB, VNB);
  output Q; input CLK, D, DE, VPWR, VGND, VPB, VNB;
  wire buf_Q, d_int;
  assign d_int = DE ? D : Q;
  sky130_fd_sc_hd__udp_dff$PR_pp$PG$N dff0 (buf_Q, d_int, CLK, 1'b0, , VPWR, VGND);
  buf buf0 (Q, buf_Q);
endmodule
"""

ENABLE_FLOP = "  sky130_fd_sc_hd__edfxtp_1 f1 (.CLK(clk), .D(d1), .DE(q0), .Q(q1));\n"

# The plain flop's Q is the enable flop's DE -- the hold-or-update register
# synthesis maps to an enable flop.
DE_NETLIST = (
    """\
module top (clk, rst_n, d0, d1, q0, q1);
  input clk, rst_n, d0, d1; output q0, q1;
  sky130_fd_sc_hd__dfrtp_1 f0 (.CLK(clk), .D(d0), .RESET_B(rst_n), .Q(q0));
"""
    + ENABLE_FLOP
    + "endmodule\n"
)


def _stage_enable(tmp_path: Path, netlist: str = DE_NETLIST) -> Path:
    _stage(tmp_path)
    (tmp_path / "models.v").write_text(MODELS + ENABLE_FLOP_MODEL, encoding="utf-8")
    net = tmp_path / "de_net.v"
    net.write_text(netlist, encoding="utf-8")
    return net


def test_enable_flop_is_unsupported_beside_a_drivable_plain_flop(tmp_path):
    net = _stage_enable(tmp_path)
    drivable, unsupported = sequential_elements(
        str(net), [str(tmp_path / "models.v")], "top"
    )
    assert [
        (e["instance"], e["cell"], e["d_pin"], e["d_net"], e["capture_net"])
        for e in drivable
    ] == [("f0", "sky130_fd_sc_hd__dfrtp_1", "D", "d0", "clk")]
    assert unsupported == [
        {"instance": "f1", "cell": "sky130_fd_sc_hd__edfxtp_1", "reason": "enable_cell"}
    ]


@pytest.mark.parametrize(
    "initial_state",
    [
        {"mode": "random", "seeds": [1], "netlist": "de_net.v"},
        {"mode": "x", "netlist": "de_net.v"},
    ],
    ids=["random", "x"],
)
def test_enable_flop_is_a_named_request_error_in_both_modes(
    tmp_path, monkeypatch, initial_state
):
    """An enable flop captures D only while DE is 1, and a DE that is itself
    seeded state is still x at the capture edge -- the flop leaves the
    window unknown while the report would count it as driven. Both modes
    refuse it by name before any build or run, so no partial count is
    ever reported."""
    _stage_enable(tmp_path)
    runner = _SeedRecordingRunner()
    _stub(monkeypatch, runner)
    with pytest.raises(
        FunctionalVerificationError,
        match=r"cannot drive 1 state element\(s\): f1 "
        r"\(sky130_fd_sc_hd__edfxtp_1: enable_cell\)",
    ):
        run_functional_verification(_request(tmp_path, initial_state))
    assert runner.build_kwargs is None and runner.test_calls == []


def test_plain_flop_keeps_its_counts_with_the_enable_model_loaded(
    tmp_path, monkeypatch
):
    """Without the enable instance the same models and request run, and the
    report counts the plain flop's instance and D net as before."""
    _stage_enable(tmp_path, DE_NETLIST.replace(ENABLE_FLOP, ""))
    runner = _SeedRecordingRunner()
    _stub(monkeypatch, runner)
    report = run_functional_verification(_request(tmp_path, _state(netlist="de_net.v")))
    state = report["environment"]["initial_state"]
    assert state["state_elements"] == 1 and state["d_nets"] == 1
    shim = Path(runner.build_kwargs["sources"][-1]).read_text(encoding="utf-8")
    assert shim.count("force ") == 1 and "force top.f0.D = klt_bit_0;" in shim
