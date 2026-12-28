"""Both ``-min`` and ``-max`` on one ``sdc_check`` I/O-delay line (issue #10044)."""

from __future__ import annotations

import pytest

from klayout_tools._sta_sdc_check import parse_sdc
from test_sdc_check import _block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

HEAD = "create_clock -period 2 [get_ports clk[0]]\n"
REQUEST = dict(clocks=[{"port": "clk[0]", "period_ns": 2.0}], clock_port="clk[0]")

_BOTH_BOUNDS = [
    (
        "set_input_delay -min -max 0.15 -clock clk[0] [get_ports data[3]]",
        "set_input_delay -min 0.15 -clock clk[0] [get_ports data[3]]",
        ["min"],
    ),
    (
        "set_input_delay -max -min 0.15 -clock clk[0] [get_ports data[3]]",
        "set_input_delay -max 0.15 -clock clk[0] [get_ports data[3]]",
        ["max"],
    ),
    (
        "set_output_delay -min -max 0.6 -clock clk[0] [get_ports q[0]]",
        "set_output_delay -min 0.6 -clock clk[0] [get_ports q[0]]",
        ["min"],
    ),
    (
        "set_output_delay -max -min 0.6 -clock clk[0] [get_ports q[0]]",
        "set_output_delay 0.6 -clock clk[0] [get_ports q[0]]",
        ["min", "max"],
    ),
    (
        "set_input_delay -max -min 0.15 -clock clk[0] [get_ports d]",
        "set_input_delay -max 0.15 -clock clk[0] [get_ports d]",
        ["max"],
    ),
    (
        "set_output_delay -min -max 0.6 -clock clk[0] [all_outputs]",
        "set_output_delay 0.6 -clock clk[0] [all_outputs]",
        ["min", "max"],
    ),
]


@pytest.mark.parametrize(("both", "control", "sides"), _BOTH_BOUNDS)
def test_delay_with_both_min_and_max_stays_unchecked(tmp_path, both, control, sides):
    bad = _block(tmp_path, HEAD + both + "\n", **REQUEST)
    assert bad["unchecked"] == [
        {
            "command": both.split()[0],
            "line": 2,
            "reason": "unsupported option or argument form",
        }
    ]
    assert bad["unchecked_supported_count"] == 1
    (parsed,) = parse_sdc(control + "\n")[0]
    assert parsed["sides"] == sides
    good = _block(tmp_path, HEAD + control + "\n", **REQUEST)
    assert good["unchecked"] == []
    assert good["unchecked_supported_count"] == 0


def test_both_bounds_line_is_not_a_complete_match_for_a_min_only_request(tmp_path):
    out = _block(
        tmp_path,
        "create_clock -period 2 [get_ports clk]\n"
        "set_input_delay -min -max 0.15 -clock clk [get_ports d]\n",
        input_delays={"d": {"min_ns": 0.15}},
    )
    assert out["status"] == "match"
    assert out["mismatches"] == []
    assert out["unchecked_supported_count"] == 1
