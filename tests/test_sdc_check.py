"""``request.sdc_check`` drift reader for ``klt sta`` (issue #5236)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools._sta_sdc_check import parse_sdc, sdc_drift_block
from klayout_tools.post_route_sta import PostRouteStaError, run_sta

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCKS = [{"port": "clk", "period_ns": 2.0}]


def _block(tmp_path: Path, sdc: str, **kw):
    path = tmp_path / "c.sdc"
    path.write_text(sdc, encoding="utf-8")
    args = dict(
        request_dir=str(tmp_path),
        clocks=CLOCKS,
        clock_port="clk",
        input_delay_ns=None,
        output_delay_ns=None,
        input_delays=None,
        output_delays=None,
        clock_uncertainty=None,
    )
    args.update(kw)
    return sdc_drift_block(str(path), **args)


def test_match_with_hash_and_comments(tmp_path):
    out = _block(
        tmp_path,
        "# header\n\ncreate_clock -name clk -period 2.0 \\\n  [get_ports clk]\n",
    )
    assert out["status"] == "match"
    assert out["mismatches"] == [] and out["unchecked"] == []
    assert out["unchecked_supported_count"] == 0
    assert out["path"]["content_hash"].startswith("sha256:")


def test_period_drift_and_missing_clock(tmp_path):
    out = _block(tmp_path, "create_clock -name clk -period 2.5 [get_ports clk]\n")
    assert out["status"] == "drift"
    (m,) = out["mismatches"]
    assert (m["command"], m["subject"], m["sdc_value"], m["request_value"]) == (
        "create_clock",
        "clk",
        2.5,
        2.0,
    )
    assert _block(tmp_path, "")["mismatches"][0]["sdc_value"] is None


def test_scalar_and_per_port_delays(tmp_path):
    sdc = (
        "set_input_delay 0.5 -clock clk [all_inputs]\n"
        "set_input_delay 0.9 -max -clock clk [get_ports a]\n"
        "set_output_delay 0.2 -clock clk [all_outputs]\n"
    )
    ok = _block(
        tmp_path,
        "create_clock -period 2.0 [get_ports clk]\n" + sdc,
        input_delay_ns=0.5,
        output_delay_ns=0.2,
        input_delays={"a": {"max_ns": 0.9, "min_ns": 0.5}},
    )
    assert ok["status"] == "match"  # a.min is covered by the all_inputs line
    drift = _block(
        tmp_path,
        "create_clock -period 2.0 [get_ports clk]\n" + sdc,
        input_delay_ns=0.5,
        output_delay_ns=0.2,
        input_delays={"a": {"max_ns": 0.9, "min_ns": 0.4}},
    )
    assert [(m["subject"], m["bound"]) for m in drift["mismatches"]] == [("a", "min")]
    bad = _block(
        tmp_path,
        "create_clock -period 2.0 [get_ports clk]\n" + sdc,
        input_delay_ns=0.5,
        output_delay_ns=0.3,
        input_delays={"a": {"max_ns": 0.9}},
    )
    got = [(m["command"], m["subject"], m["request_value"]) for m in bad["mismatches"]]
    assert got[:1] == [("set_input_delay", "a", None)]
    assert got[1:] == [("set_output_delay", "*", 0.3)] * 2


def test_uncertainty(tmp_path):
    base = "create_clock -period 2.0 [get_ports clk]\n"
    ok = _block(
        tmp_path,
        base + "set_clock_uncertainty 0.1 [get_clocks clk]\n",
        clock_uncertainty={"setup_ns": 0.1, "hold_ns": 0.1},
    )
    assert ok["status"] == "match"
    bad = _block(
        tmp_path,
        base + "set_clock_uncertainty -setup 0.2 clk\n",
        clock_uncertainty={"setup_ns": 0.1, "hold_ns": 0.1},
    )
    assert {m["bound"] for m in bad["mismatches"]} == {"setup", "hold"}


def test_unchecked_commands_listed_by_name():
    cmds, unchecked = parse_sdc(
        "set_multicycle_path 2 -to x\n"
        "set_input_delay 1 -add_delay -clock clk [all_inputs]\n"
        "set_input_delay $v -clock clk [all_inputs]\n"
        "create_clock -period 1 -waveform {0 0.5} [get_ports c]\n"
    )
    assert cmds == []
    assert [u["command"] for u in unchecked] == [
        "set_multicycle_path",
        "set_input_delay",
        "set_input_delay",
        "create_clock",
    ]


def _request(tmp_path: Path, **extra) -> str:
    (tmp_path / "top.def").write_text("# def\n", encoding="utf-8")
    req = {
        "def": "top.def",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {"clock_port": "clk", "clock_period_ns": 2.0},
        **extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(req), encoding="utf-8")
    return str(path)


def test_run_sta_missing_or_malformed_field_is_request_error(tmp_path):
    with pytest.raises(PostRouteStaError, match="sdc_check file not found"):
        run_sta(_request(tmp_path, sdc_check={"path": "nope.sdc"}))
    with pytest.raises(PostRouteStaError, match="sdc_check must be an object"):
        run_sta(_request(tmp_path, sdc_check="a.sdc"))


def test_run_sta_attaches_block_only_when_requested(tmp_path, monkeypatch):
    monkeypatch.setattr(post_route_sta, "_dispatch_sta", lambda **_: {"status": "ok"})
    assert "sdc_drift" not in run_sta(_request(tmp_path))
    (tmp_path / "c.sdc").write_text(
        "create_clock -name clk -period 2.0 [get_ports clk]\n", encoding="utf-8"
    )
    out = run_sta(_request(tmp_path, sdc_check={"path": "c.sdc"}))
    assert out["sdc_drift"]["status"] == "match"
    assert out["sdc_drift"]["unchecked_supported_count"] == 0


_UNCHECKED_SDC = (
    "create_clock -name clk -period 20.0000 [get_ports {clk}]\n"
    "set_input_delay 4.0000 -clock [get_clocks {clk}] -add_delay [get_ports {ena}]\n"
    "set_output_delay 4.0000 -clock [get_clocks {clk}] "
    "-add_delay [get_ports {uo_out[0]}]\n"
)


@pytest.mark.parametrize("parsed_period", [None, 21.0])
def test_unchecked_forms_only_suppress_inferred_absence(tmp_path, parsed_period):
    sdc = _UNCHECKED_SDC
    if parsed_period is not None:
        sdc += f"create_clock -period {parsed_period} [get_ports clk]\n"
    result = _block(
        tmp_path,
        sdc,
        clocks=[{"port": "clk", "period_ns": 20.0}],
        input_delay_ns=4.0,
        output_delay_ns=4.0,
    )
    assert result["unchecked"] == [
        {"command": cmd, "line": line, "reason": "unsupported option or argument form"}
        for line, cmd in enumerate(
            ("create_clock", "set_input_delay", "set_output_delay"), 1
        )
    ]
    assert result["unchecked_supported_count"] == 3
    if parsed_period is None:
        assert result["mismatches"] == []
        assert result["status"] == "match"
    else:
        assert result["mismatches"] == [
            {
                "command": "create_clock",
                "subject": "clk",
                "sdc_value": 21.0,
                "request_value": 20.0,
                "line": 4,
            }
        ]
        assert result["status"] == "drift"


@pytest.mark.parametrize("unchecked_input", [False, True])
def test_missing_clock_and_delays_are_command_specific(tmp_path, unchecked_input):
    sdc = "set_input_delay $value -clock clk [all_inputs]\n" if unchecked_input else ""
    result = _block(tmp_path, sdc, input_delay_ns=4.0, output_delay_ns=4.0)
    missing = [("create_clock", None)]
    if not unchecked_input:
        missing.extend([("set_input_delay", "min"), ("set_input_delay", "max")])
    missing.extend([("set_output_delay", "min"), ("set_output_delay", "max")])
    assert [(m["command"], m.get("bound")) for m in result["mismatches"]] == missing
    assert all(m["sdc_value"] is None for m in result["mismatches"])
    assert result["status"] == "drift"


def test_unchecked_uncertainty_keeps_parsed_sdc_only_value(tmp_path):
    sdc = (
        "create_clock -period 2 [get_ports clk]\n"
        "set_clock_uncertainty -setup $jitter [get_clocks clk]\n"
        "set_clock_uncertainty -hold 0.3 [get_clocks clk]\n"
    )
    result = _block(tmp_path, sdc, clock_uncertainty={"setup_ns": 0.1})
    assert [u["line"] for u in result["unchecked"]] == [2]
    assert result["unchecked_supported_count"] == 1
    assert result["mismatches"] == [
        {
            "command": "set_clock_uncertainty",
            "subject": "clk",
            "sdc_value": 0.3,
            "request_value": None,
            "line": 3,
            "bound": "hold",
        }
    ]
    assert result["status"] == "drift"


def test_unchecked_input_keeps_wildcard_comparison_with_port_override(tmp_path):
    sdc = (
        "create_clock -period 2 [get_ports clk]\n"
        "set_input_delay 0.5 -clock clk [all_inputs]\n"
        "set_input_delay $unresolved -clock clk [get_ports b]\n"
    )
    result = _block(
        tmp_path, sdc, input_delay_ns=0.5, input_delays={"a": {"min_ns": 0.4}}
    )
    assert [
        (m["subject"], m["bound"], m["sdc_value"], m["request_value"])
        for m in result["mismatches"]
    ] == [("a", "max", 0.5, None), ("a", "min", 0.5, 0.4)]


@pytest.mark.parametrize("direction", ["input", "output"])
@pytest.mark.parametrize(
    "entry_clock,explicit,expected",
    [
        ("dqs", None, [("min", None), ("max", None)]),
        ("dqs", "min_only", [("max", None)]),
        ("dqs", "correct", []),
        ("dqs", "wrong", [("min", -0.1), ("max", 0.1)]),
        (None, None, [("min", 0.2), ("max", 0.2)]),
    ],
)
def test_per_port_delay_coverage_is_specific_to_port_bound_and_clock(
    tmp_path, direction, entry_clock, explicit, expected
):
    command = f"set_{direction}_delay"
    sdc = (
        "create_clock -period 2 [get_ports clk]\n"
        "create_clock -period 2 [get_ports dqs]\n"
        f"{command} 0.2 -clock clk [all_{direction}s]\n"
    )
    entry = {"min_ns": -0.1, "max_ns": 0.1}
    if entry_clock:
        entry["clock"] = entry_clock
    if explicit:
        reference = "clk" if explicit == "wrong" else "dqs"
        sdc += f"{command} -min -0.1 -clock {reference} [get_ports d0]\n"
        if explicit != "min_only":
            sdc += f"{command} -max 0.1 -clock {reference} [get_ports d0]\n"
    # dqs is background: its agreeing entry keeps [all_inputs] from reporting
    # the secondary clock port it leaves out (issue #10687).
    delays = {"d0": entry, "dqs": {"min_ns": 0.2, "max_ns": 0.2}}
    out = _block(
        tmp_path,
        sdc,
        clocks=[*CLOCKS, {"port": "dqs", "period_ns": 2.0}],
        **{f"{direction}_delay_ns": 0.2, f"{direction}_delays": delays},
    )
    assert out["status"] == ("drift" if expected else "match")
    assert [(m["bound"], m["sdc_value"]) for m in out["mismatches"]] == expected
    for m in out["mismatches"]:
        assert (m["command"], m["subject"]) == (command, "d0")
        assert m["request_value"] == entry[f"{m['bound']}_ns"]
        if explicit == "wrong":
            assert (m["sdc_clock"], m["request_clock"]) == ("clk", "dqs")


def test_getter_names_keep_literal_bus_brackets():
    commands, unchecked = parse_sdc(
        "set_input_delay  -clock clk -min 0.15 [get_ports data[3]]\n"
        "set_output_delay -clock clk -max 0.60 [get_ports q[0]]\n"
        "set_clock_uncertainty -setup 0.1 [get_clocks clk[0]]\n"
        "create_clock -period 2.0 [get_ports clk[0]]\n"
        "set_input_delay -clock clk[0] \\\n  -max 0.3 [get_ports mem[1][0]]\n"
        "create_clock -name div[1] -period 4.0 [get_ports clk[0]]\n"
    )
    assert unchecked == []
    assert commands[4]["clock"] == "clk[0]"
    assert [(c["cmd"], c["subject"], c["line"]) for c in commands] == [
        ("set_input_delay", "data[3]", 1),
        ("set_output_delay", "q[0]", 2),
        ("set_clock_uncertainty", "clk[0]", 3),
        ("create_clock", "clk[0]", 4),
        ("set_input_delay", "mem[1][0]", 5),
        ("create_clock", "div[1]", 7),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "set_input_delay 0.15 -clock clk [get_ports {data[3]}]",
        "set_input_delay 0.15 -clock clk [get_ports data[3] q[0]]",
        "set_input_delay 0.15 -clock clk [get_ports data[3]",
        "set_input_delay 0.15 -clock clk [get_ports [get_pins data[3]]]",
        "set_input_delay 0.15 -clock clk [expr 1 + 2]",
        "set_clock_uncertainty 0.1 [get_clocks {clk[0]}]",
        "create_clock -period 2.0 [get_ports clk]]",
        "create_clock -name clk -period 2 [get_ports [all_inputs]]",
        "set_input_delay 0.15 -clock clk [get_ports data[all_inputs]]",
        "set_output_delay 0.6 -clock clk [get_ports [all_outputs]]",
        "set_clock_uncertainty 0.1 [get_clocks [all_clocks]]",
        "set_input_delay 0.15 -clock [get_clocks clk] [get_ports data[3]]",
        "create_clock -name clk[all_clocks] -period 2 [get_ports clk]",
        "create_clock [get_ports clk[0]]-period 2",
        "set_input_delay 0.15 [get_ports data[3]]-clock clk",
        "set_output_delay 0.6 [get_ports q[0]]-clock clk",
        "set_clock_uncertainty 0.1 [get_clocks clk[0]]-setup",
    ],
)
def test_getter_forms_the_reader_cannot_bound_stay_unchecked(tmp_path, line):
    out = _block(tmp_path, line)
    assert out["unchecked_supported_count"] == 1
    assert out["unchecked"] == [
        {
            "command": line.split()[0],
            "line": 1,
            "reason": "unsupported option or argument form",
        }
    ]


_BUS_SDC = (
    "create_clock -name clk -period 2.0 [get_ports clk]\n"
    "create_clock -name clk_pix -period 2.0 [get_ports clk_pix]\n"
    "set_input_delay  -clock clk_pix -min 0.15 [get_ports data[3]]\n"
    "set_output_delay -clock clk     -max 0.60 [get_ports q[0]]\n"
)
_BUS_DELAYS = dict(
    clocks=[*CLOCKS, {"port": "clk_pix", "period_ns": 2.0}],
    input_delays={"data[3]": {"min_ns": 0.15, "clock": "clk_pix"}},
    output_delays={"q[0]": {"max_ns": 0.6}},
)


def test_bus_bit_delays_match_then_report_drift_with_subject_and_line(tmp_path):
    ok = _block(tmp_path, _BUS_SDC, **_BUS_DELAYS)
    assert ok["status"] == "match"
    assert ok["mismatches"] == [] and ok["unchecked"] == []
    assert ok["unchecked_supported_count"] == 0
    changed = _block(
        tmp_path,
        _BUS_SDC,
        **{**_BUS_DELAYS, "output_delays": {"q[0]": {"max_ns": 0.7}}},
    )
    assert changed["status"] == "drift"
    assert all(
        (m["command"], m["subject"], m["bound"], m["sdc_value"], m["request_value"])
        == ("set_output_delay", "q[0]", "max", 0.6, 0.7)
        for m in changed["mismatches"]
    )
    (sourced,) = [m for m in changed["mismatches"] if "line" in m]
    assert sourced == {
        "command": "set_output_delay",
        "subject": "q[0]",
        "bound": "max",
        "sdc_value": 0.6,
        "request_value": 0.7,
        "line": 4,
    }
    changed = _block(
        tmp_path,
        _BUS_SDC,
        **{
            **_BUS_DELAYS,
            "input_delays": {"data[3]": {"min_ns": 0.25, "clock": "clk_pix"}},
        },
    )
    (sourced,) = [m for m in changed["mismatches"] if "line" in m]
    assert (sourced["subject"], sourced["line"], sourced["sdc_value"]) == (
        "data[3]",
        3,
        0.15,
    )
    assert sourced["request_value"] == 0.25


def test_unchecked_supported_count_counts_only_checked_subset_commands(tmp_path):
    out = _block(
        tmp_path,
        "create_clock -period 2.0 [get_ports clk]\n"
        "set_input_delay 1 -add_delay -clock clk [all_inputs]\n"
        "set_output_delay 1.0 [all_outputs]\n"
        "set_clock_transition 0.15 [get_clocks clk]\n",
    )
    assert [(u["line"], u["reason"]) for u in out["unchecked"]] == [
        (2, "unsupported option or argument form"),
        (3, "unsupported option or argument form"),
        (4, "command not in the checked subset"),
    ]
    assert out["unchecked_supported_count"] == 2
    assert out["status"] == "match"


def test_parsed_drift_stays_visible_beside_unchecked_lines(tmp_path):
    out = _block(
        tmp_path,
        "create_clock -period 2.5 [get_ports clk]\n"
        "set_input_delay $v -clock clk [all_inputs]\n"
        "set_case_analysis 0 mode\n",
        input_delay_ns=4.0,
    )
    assert out["status"] == "drift"
    assert [(m["command"], m["sdc_value"]) for m in out["mismatches"]] == [
        ("create_clock", 2.5)
    ]
    assert out["unchecked_supported_count"] == 1


# (flag of the other command, the same line with the command's own flag): the
# delays read only -min/-max and set_clock_uncertainty only -setup/-hold, so a
# flag from the other pair must leave the line unchecked, not be dropped.
_OTHER_COMMANDS_FLAG = [
    (
        "set_input_delay -setup -min 0.15 -clock clk[0] [get_ports data[3]]",
        "set_input_delay -min 0.15 -clock clk[0] [get_ports data[3]]",
    ),
    (
        "set_input_delay -hold -max 0.15 -clock clk[0] [get_ports data[3]]",
        "set_input_delay -max 0.15 -clock clk[0] [get_ports data[3]]",
    ),
    (
        "set_output_delay -setup -min 0.6 -clock clk[0] [get_ports q[0]]",
        "set_output_delay -min 0.6 -clock clk[0] [get_ports q[0]]",
    ),
    (
        "set_output_delay -hold -max 0.6 -clock clk[0] [get_ports q[0]]",
        "set_output_delay -max 0.6 -clock clk[0] [get_ports q[0]]",
    ),
    (
        "set_clock_uncertainty -min 0.1 [get_clocks clk[0]]",
        "set_clock_uncertainty -setup 0.1 [get_clocks clk[0]]",
    ),
    (
        "set_clock_uncertainty -max 0.1 [get_clocks clk[0]]",
        "set_clock_uncertainty -hold 0.1 [get_clocks clk[0]]",
    ),
    (  # scalar names took the same path before bus bits were readable
        "set_input_delay -setup 0.15 -clock clk[0] [get_ports d]",
        "set_input_delay 0.15 -clock clk[0] [get_ports d]",
    ),
    (
        "set_output_delay -hold 0.6 -clock clk[0] [all_outputs]",
        "set_output_delay 0.6 -clock clk[0] [all_outputs]",
    ),
    (
        "set_clock_uncertainty -max 0.1 clk[0]",
        "set_clock_uncertainty -hold 0.1 clk[0]",
    ),
]


@pytest.mark.parametrize(("wrong", "valid"), _OTHER_COMMANDS_FLAG)
def test_flag_of_the_other_command_pair_stays_unchecked(tmp_path, wrong, valid):
    head = "create_clock -period 2 [get_ports clk[0]]\n"
    request = dict(clocks=[{"port": "clk[0]", "period_ns": 2.0}], clock_port="clk[0]")
    bad = _block(tmp_path, head + wrong + "\n", **request)
    assert bad["unchecked"] == [
        {
            "command": wrong.split()[0],
            "line": 2,
            "reason": "unsupported option or argument form",
        }
    ]
    assert bad["unchecked_supported_count"] == 1
    # The valid control reads the same line, so the reason is the flag alone.
    good = _block(tmp_path, head + valid + "\n", **request)
    assert good["unchecked"] == []
    assert good["unchecked_supported_count"] == 0
