"""The pinned-engine regressions for the shared path-selector resolver of
``klt sta`` (issue #11865). The resolution block runs one bounded timing
query ahead of its loop: on OpenROAD 26Q3-1510 a pin's ``clocks`` property
is a clock-network search until some timing has run, which cost 40 s for two
``*`` ends on a 24,002-instance netlist and 4 s with the query. Two things
must not change with it, and these tests hold them on the real engine:

1. **The selector results.** A register is clocked when any of its pins
   carries a clock -- its own ``CLK`` included or not -- and is
   ``unclocked_register`` when none does.
2. **The order of timing preparation.** The query runs before ``read_spef``
   and before the exception blocks; the parasitics and the exceptions that
   follow still report the annotated numbers, never the unannotated ones
   the early run saw.

The offline halves -- the emitted block under ``tclsh`` and the emitted
line's place in the session -- live in ``test_sta_multicycle.py``,
``test_sta_exceptions_tcl.py`` and ``test_sta_multicycle_order.py``."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SPEF_FIXTURE = Path(__file__).parent / "fixtures" / "sta_electrical_checks"
_SELECTED = {"from": "ff1", "to_port": "q1"}
_QUERY = (
    "catch {find_timing_paths -path_delay max -group_path_count 1 "
    "-endpoint_path_count 1}"
)


def _netlist() -> str:
    """``ff_a`` is clocked by ``clk``. ``ff_b``'s clock pin hangs on the
    reset, which no clock reaches, but its ``D`` is tied to ``clk``: a pin
    with a clock on a register whose ``CLK`` has none. ``ff_c``'s pins carry
    no clock at all."""
    return """module top (clk, d_in, rst_n, q_a, q_b, q_c);
  input clk, d_in, rst_n;
  output q_a, q_b, q_c;
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(d_in), .Q(q_a));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(rst_n), .D(clk), .Q(q_b));
  sky130_fd_sc_hd__dfxtp_1 ff_c (.CLK(rst_n), .D(d_in), .Q(q_c));
endmodule
"""


@_LIVE_ONLY
def test_live_engine_register_clocked_through_a_data_pin_alone_is_selected(tmp_path):
    """The preserved selector result, on each of the four fields: ``ff_b``
    resolves as a register (its ``CLK`` has ``is_clock``) and as clocked
    (its ``D`` carries ``clk``), so a pattern still selects it -- where the
    session then rejects the entry, it is for the missing timed path, never
    as ``unclocked_register``. ``ff_c``, with no clock on any pin, is
    ``unclocked_register`` everywhere."""

    def run(folder: str, field: str, register: str, **extra) -> dict | str:
        (tmp_path / folder).mkdir()
        request = _write_request(
            tmp_path / folder / "request.json",
            {
                "verilog": _write(tmp_path / folder / "top.v", _netlist()),
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
                "constraints": {
                    "clock_port": "clk",
                    "clock_period_ns": 10.0,
                    "input_delay_ns": 0.1,
                    "output_delay_ns": 0.1,
                    field: [{"from": register, "to": "ff_a", **extra}],
                },
            },
        )
        try:
            return run_sta(request, pdk_variant="sky130A")
        except PostRouteStaError as error:
            return str(error).split(" -- openroad invocation")[0]

    (record,) = run("report_b", "report_paths", "ff_b")["selected_paths"]
    assert record["setup"]["status"] == record["hold"]["status"] == "no_paths"
    for field, extra in (
        ("multicycle_paths", {"setup": 2, "hold": 1}),
        ("path_delays", {"max": 3.0}),
        ("false_paths", {}),
    ):
        rejected = run(f"{field}_b", field, "ff_b", **extra)
        assert f"{field}[0] rejected:" in rejected
        assert "no timed path runs through it" in rejected
        assert "unclocked_register" not in rejected
        unclocked = run(f"{field}_c", field, "ff_c", **extra)
        assert unclocked.startswith(
            f"constraints.{field} rejected: constraints.{field}[0].from selects "
            "unclocked register 'ff_c'"
        )
    assert run("report_c", "report_paths", "ff_c").startswith(
        "constraints.report_paths rejected: constraints.report_paths[0].from "
        "selects unclocked register 'ff_c'"
    )


@_LIVE_ONLY
def test_live_engine_early_timing_run_leaves_the_annotated_numbers(tmp_path):
    """The order of timing preparation, DEF + SPEF: the query runs ahead of
    ``read_spef`` with the ``report_paths`` resolution, and the ``q1`` net's
    6 pF still moves every later number the way it did -- the selected path
    reports the annotated slack, not the unannotated one the early run saw,
    and the exceptions applied after the parasitics bound and measure that
    same annotated path."""

    def request(folder: str, *, spef: bool, **constraints) -> Path:
        req = {
            "def": str(_SPEF_FIXTURE / "top.def"),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "ff_n40C_1v95"},
            "constraints": {
                "clock_port": "clk",
                "clock_period_ns": 2.0,
                "input_delay_ns": 0.0,
                "output_delay_ns": 0.0,
                **constraints,
            },
        }
        if spef:
            req["spef"] = str(_SPEF_FIXTURE / "top.spef")
        (tmp_path / folder).mkdir()
        return _write_request(tmp_path / folder / "request.json", req)

    def selected(folder: str, *, spef: bool, **constraints) -> float:
        report = run_sta(
            request(folder, spef=spef, report_paths=[_SELECTED], **constraints),
            pdk_variant="sky130A",
        )
        return report["selected_paths"][0]["setup"]["slack_ns"]

    annotated = selected("annotated", spef=True)
    assert abs(annotated - selected("unannotated", spef=False)) > 0.1
    plain = run_sta(
        request("plain", spef=True, report_ports=["q1"]), pdk_variant="sky130A"
    )
    assert annotated == pytest.approx(
        plain["port_paths"]["q1"]["setup"]["slack_ns"], abs=1e-5
    )

    # every field at once: the resolutions and their queries bracket
    # read_spef, the exceptions follow the parasitics and see that design
    bounded = run_sta(
        request(
            "bounded",
            spef=True,
            report_paths=[_SELECTED],
            multicycle_paths=[{**_SELECTED, "setup": 2, "hold": 1}],
            path_delays=[{**_SELECTED, "max": 3.0}],
            false_paths=[{"from_port": "rst_n", "to": "ff1/RESET_B"}],
        ),
        pdk_variant="sky130A",
    )
    assert bounded["selected_paths"][0]["setup"]["slack_ns"] == pytest.approx(
        annotated + 3.0 - 2.0, abs=2e-5
    )
    assert bounded["path_delays"][0]["setup_slack_ns"] == pytest.approx(
        annotated + 1.0, abs=2e-5
    )
    assert bounded["multicycle_paths"][0]["setup_slack_ns"]["without"] == pytest.approx(
        annotated + 1.0, abs=2e-5
    )
    text = (tmp_path / "bounded" / ".klt" / "sta" / "sta_top.tcl").read_text()
    assert text.count(_QUERY) == 4  # one per field
    read_spef = text.index("read_spef ")
    assert text.index(_QUERY) < read_spef < text.rindex(_QUERY)
