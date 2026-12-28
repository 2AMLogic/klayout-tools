"""The pinned-engine regressions for the endpoint-selected ``klt sta`` timing
exceptions (issue #11551), gated on a real ``openroad`` and the sky130A PDK
like every live ``klt sta`` test: a clock-domain-crossing pointer bounded by
an absolute delay that a period change leaves alone, the clock-latency
exclusion making a difference only where there is latency, and a shared
reset whose recovery/removal check is cut at one destination while the other
stays timed. The stubbed-engine integration lives in
``test_sta_exceptions_run.py``."""

from __future__ import annotations

import pytest

from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _CLOCK_CAPTURES,
    _LIVE_ONLY,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# -- live engine (openroad on PATH + PDK_ROOT with sky130A) ------------------ #


def _cdc_netlist() -> str:
    """A two-clock block: ``gray_a[1:0]`` on ``clk_a`` crosses into
    ``gray_b[1:0]`` on ``clk_b`` (a Gray pointer's first stage), and ``rst_n``
    drives the data and the async reset of ``r0`` (domain ``a``) and of
    ``r1`` (domain ``b``), so the reset has a recovery/removal check at two
    destinations."""
    return """module top (clk_a, clk_b, d_a, rst_n, q_b0, q_b1, q_a0, q_a1);
  input clk_a, clk_b, d_a, rst_n;
  output q_b0, q_b1, q_a0, q_a1;
  wire w_a0, w_a1;
  sky130_fd_sc_hd__dfxtp_1 gray_a0 (.CLK(clk_a), .D(d_a), .Q(w_a0));
  sky130_fd_sc_hd__dfxtp_1 gray_a1 (.CLK(clk_a), .D(d_a), .Q(w_a1));
  sky130_fd_sc_hd__dfxtp_1 gray_b0 (.CLK(clk_b), .D(w_a0), .Q(q_b0));
  sky130_fd_sc_hd__dfxtp_1 gray_b1 (.CLK(clk_b), .D(w_a1), .Q(q_b1));
  sky130_fd_sc_hd__dfrtp_1 r0 (.CLK(clk_a), .D(rst_n), .RESET_B(rst_n), .Q(q_a0));
  sky130_fd_sc_hd__dfrtp_1 r1 (.CLK(clk_b), .D(rst_n), .RESET_B(rst_n), .Q(q_a1));
endmodule
"""


_LIVE_CONSTRAINTS = {
    "clocks": [
        {"port": "clk_a", "period_ns": 10.0},
        {"port": "clk_b", "period_ns": 10.0},
    ],
    "input_delays": {
        "d_a": {"min_ns": 0.1, "max_ns": 0.3},
        "rst_n": {"min_ns": 0.3, "max_ns": 0.8},
    },
    "report_paths": [
        {"from": "gray_a*", "to": "gray_b*"},
        {"from_port": "rst_n", "to": "r0/RESET_B"},
        {"from_port": "rst_n", "to": "r1/RESET_B"},
    ],
}
_POINTER = {"from": "gray_a*", "to": "gray_b*"}


def _cdc_request(folder, **constraints) -> str:
    folder.mkdir(exist_ok=True)
    _write(folder / "cdc.v", _cdc_netlist())
    return _write_request(
        folder / "request.json",
        {
            "verilog": "cdc.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {**_LIVE_CONSTRAINTS, **constraints},
        },
    )


def _selected(report: dict, index: int) -> dict:
    return report["selected_paths"][index]


@_LIVE_ONLY
def test_live_engine_path_delays_bound_the_selected_paths_absolutely(tmp_path):
    """The pointer's register-to-register paths are bounded by the delay, not
    by the clock edges: the bounded setup slack is the unbounded one plus
    ``max - period``, so it moves one for one with ``max``, does not move
    when the period does, and ``min`` moves the hold side the other way. The
    latency flag is accepted and changes nothing under ideal clocks."""
    plain = run_sta(_cdc_request(tmp_path / "plain"), pdk_variant="sky130A")
    pointer = _selected(plain, 0)
    for side in ("setup", "hold"):
        assert pointer[side]["status"] == "ok"
        assert pointer[side]["endpoint"] in ("gray_b0/D", "gray_b1/D")

    def bounded(folder: str, *, period: float = 10.0, **entry) -> dict:
        clocks = [
            {"port": "clk_a", "period_ns": period},
            {"port": "clk_b", "period_ns": period},
        ]
        request_path = _cdc_request(
            tmp_path / folder,
            path_delays=[{**_POINTER, "max": 3.0, "min": 0.1, **entry}],
            clocks=clocks,
        )
        report = run_sta(request_path, pdk_variant="sky130A")
        assert report["path_delays"][0]["matched_endpoints"] == 2
        return report

    tight = bounded("tight", ignore_clock_latency=True)
    (record,) = tight["path_delays"]
    assert record["ignore_clock_latency"] is True and record["min"] == 0.1
    script = (tmp_path / "tight" / ".klt" / "sta" / "sta_cdc.tcl").read_text()
    assert (
        "set_max_delay 3.0 -ignore_clock_latency -from $klt_pd_from(0) "
        "-to $klt_pd_to(0)" in script
    )
    assert (
        "set_min_delay 0.1 -ignore_clock_latency -from $klt_pd_from(0) "
        "-to $klt_pd_to(0)" in script
    )
    assert record["setup_slack_ns"] == pytest.approx(
        pointer["setup"]["slack_ns"] - 7.0, abs=2e-5
    )
    assert record["hold_slack_ns"] == pytest.approx(
        pointer["hold"]["slack_ns"] - 0.1, abs=2e-5
    )
    # the reported selection is the bounded one
    assert _selected(tight, 0)["setup"]["slack_ns"] == pytest.approx(
        record["setup_slack_ns"]
    )

    wider = bounded("wider", ignore_clock_latency=True, max=4.0, min=0.5)
    (moved,) = wider["path_delays"]
    assert moved["setup_slack_ns"] == pytest.approx(
        record["setup_slack_ns"] + 1.0, abs=2e-5
    )
    assert moved["hold_slack_ns"] == pytest.approx(
        record["hold_slack_ns"] - 0.4, abs=2e-5
    )

    slower = bounded("slower", period=20.0, ignore_clock_latency=True)
    (same,) = slower["path_delays"]
    assert same["setup_slack_ns"] == pytest.approx(record["setup_slack_ns"], abs=2e-5)

    flags = bounded("flags")
    (unflagged,) = flags["path_delays"]
    assert unflagged["ignore_clock_latency"] is False
    assert unflagged["setup_slack_ns"] == pytest.approx(
        record["setup_slack_ns"], abs=2e-5
    )
    assert (
        "-ignore_clock_latency"
        not in (tmp_path / "flags" / ".klt" / "sta" / "sta_cdc.tcl").read_text()
    )

    max_only = run_sta(
        _cdc_request(tmp_path / "max_only", path_delays=[{**_POINTER, "max": 3.0}]),
        pdk_variant="sky130A",
    )
    (record,) = max_only["path_delays"]
    assert record["min"] is None
    # an omitted min leaves the clock-relative hold check in force
    assert record["hold_slack_ns"] == pytest.approx(
        pointer["hold"]["slack_ns"], abs=2e-5
    )


@_LIVE_ONLY
def test_live_engine_path_delays_exclude_clock_latency_only_when_asked(tmp_path):
    """DEF mode, propagated clocks: ``ff1`` launches through one more buffer
    than ``ff2`` captures with, so a plain ``set_max_delay`` spends bound on
    the launch clock's insertion delay and ``-ignore_clock_latency`` does
    not. Under ideal clocks the two agree."""
    fixture = _CLOCK_CAPTURES["defs"]["buffered"]
    # ff1/Q drives ff2/D as well as the q1 port (one net: a pin on a second
    # net is dropped by the reader); d2 keeps its pin only.
    netlist = fixture.replace(
        "    - d2 ( PIN d2 ) ( ff2 D ) + USE SIGNAL ;\n",
        "    - d2 ( PIN d2 ) + USE SIGNAL ;\n",
    ).replace("( PIN q1 ) ( ff1 Q )", "( PIN q1 ) ( ff1 Q ) ( ff2 D )")
    assert "- d2 ( PIN d2 ) + USE" in netlist and "( ff1 Q ) ( ff2 D )" in netlist

    def case(name: str, *, propagated: bool, ignore: bool) -> dict:
        work = tmp_path / name
        work.mkdir()
        _write(work / "top.def", netlist)
        request_path = _write_request(
            work / "request.json",
            {
                "def": "top.def",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
                "constraints": {
                    "clock_port": "clk",
                    "clock_period_ns": 10.0,
                    "input_delay_ns": 0.0,
                    **({"propagated_clock": True} if propagated else {}),
                    "path_delays": [
                        {
                            "from": "ff1",
                            "to": "ff2",
                            "max": 3.0,
                            "ignore_clock_latency": ignore,
                        }
                    ],
                },
            },
        )
        report = run_sta(request_path, pdk_variant="sky130A")
        (record,) = report["path_delays"]
        assert record["matched_endpoints"] == 1 and record["hold_slack_ns"] is not None
        script = (work / ".klt" / "sta" / "sta_top.tcl").read_text()
        assert (
            "set_max_delay 3.0"
            + (" -ignore_clock_latency" if ignore else "")
            + " -from $klt_pd_from(0) -to $klt_pd_to(0)"
            in script
        )
        return report

    plain = case("plain", propagated=True, ignore=False)["path_delays"][0][
        "setup_slack_ns"
    ]
    excluded = case("excluded", propagated=True, ignore=True)["path_delays"][0][
        "setup_slack_ns"
    ]
    assert 0 < excluded - plain < 2.0
    ideal_plain = case("ideal_plain", propagated=False, ignore=False)["path_delays"][0][
        "setup_slack_ns"
    ]
    ideal_excluded = case("ideal_excluded", propagated=False, ignore=True)[
        "path_delays"
    ][0]["setup_slack_ns"]
    assert ideal_plain == pytest.approx(ideal_excluded, abs=1e-9)


@_LIVE_ONLY
def test_live_engine_false_paths_cut_one_destination_of_a_shared_reset(tmp_path):
    """``rst_n`` has a recovery/removal check at ``r0`` (domain ``a``) and at
    ``r1`` (domain ``b``). Cutting ``rst_n -> r1`` removes the selected
    check -- ``r1/RESET_B`` has no timed path left -- while ``r0``'s check
    keeps its uncut slack. The two selector errors the issue asked for are
    request errors naming the entry."""
    plain = run_sta(_cdc_request(tmp_path / "plain"), pdk_variant="sky130A")
    at_r0, at_r1 = _selected(plain, 1), _selected(plain, 2)
    for name, record in (("r0", at_r0), ("r1", at_r1)):
        # the reset's checks are recovery (max) and removal (min) at RESET_B
        assert record["setup"]["check_type"] == "recovery"
        assert record["hold"]["check_type"] == "removal"
        for side in ("setup", "hold"):
            assert record[side]["status"] == "ok"
            assert record[side]["endpoint"] == f"{name}/RESET_B"

    cut_dir = tmp_path / "cut"
    cut = run_sta(
        _cdc_request(cut_dir, false_paths=[{"from_port": "rst_n", "to": "r1"}]),
        pdk_variant="sky130A",
    )
    script = (cut_dir / ".klt" / "sta" / "sta_cdc.tcl").read_text()
    assert "set_false_path -from $klt_fp_from(0) -to $klt_fp_to(0)" in script
    # the register selection covers its data pin as well as its reset pin
    data_pin = [{"from_port": "rst_n", "to": "r1/D"}]
    for folder, cuts, status in (
        ("data_plain", [], "ok"),
        ("data_cut", [{"from_port": "rst_n", "to": "r1"}], "no_paths"),
    ):
        probe = run_sta(
            _cdc_request(tmp_path / folder, report_paths=data_pin, false_paths=cuts),
            pdk_variant="sky130A",
        )
        for side in ("setup", "hold"):
            assert _selected(probe, 0)[side]["status"] == status
    assert cut["false_paths"] == [
        {"index": 0, "from_port": "rst_n", "through": None, "to": "r1"}
    ]
    for side in ("setup", "hold"):
        assert _selected(cut, 2)[side]["status"] == "no_paths"
    kept = _selected(cut, 1)
    for side in ("setup", "hold"):
        assert kept[side]["status"] == "ok"
        assert kept[side]["slack_ns"] == pytest.approx(
            at_r0[side]["slack_ns"], abs=1e-9
        )
    # The completeness results are retained -- and do not show this cut:
    # although r1's pins have no timed path left, the engine does not list
    # them as unconstrained under a ``-from ... -to ...`` exception (see docs).
    assert cut["constraint_completeness"] == plain["constraint_completeness"]
    assert "path_delays" not in cut

    with pytest.raises(PostRouteStaError, match="no timed path runs through it"):
        run_sta(
            _cdc_request(
                tmp_path / "unconnected",
                false_paths=[{"from_port": "rst_n", "to": "gray_b0"}],
            ),
            pdk_variant="sky130A",
        )
    with pytest.raises(
        PostRouteStaError, match=r"false_paths\[0\]\.to matches no register or pin"
    ):
        run_sta(
            _cdc_request(
                tmp_path / "unresolved",
                false_paths=[{"from_port": "rst_n", "to": "r9"}],
            ),
            pdk_variant="sky130A",
        )
    with pytest.raises(
        PostRouteStaError, match=r"path_delays\[0\] rejected: the selection"
    ):
        run_sta(
            _cdc_request(
                tmp_path / "no_path", path_delays=[{**_POINTER, "to": "r*", "max": 1.0}]
            ),
            pdk_variant="sky130A",
        )
