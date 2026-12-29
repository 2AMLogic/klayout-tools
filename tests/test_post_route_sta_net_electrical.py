"""``klt sta`` ``constraints.report_nets`` -> ``net_electrical`` (issue #11998).

``fixtures/sta_net_electrical/engine_block.txt`` is the record block a real
OpenROAD ``26Q3-1510-g6cb3f2b704`` session printed for :data:`_SELECTIONS` on
the netlist of ``test_post_route_sta_net_electrical_live.py`` at sky130A
``tt_025C_1v80``. The damaged and partial records further down are
synthesized.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.cli import main
from klayout_tools.cli.sta_net_electrical_text import print_net_electrical
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_net_electrical import (
    _BEGIN,
    _END,
    _RECORD,
    net_electrical_corner_field,
    net_electrical_lines,
    validate_report_nets,
)
from test_post_route_sta import (
    _make_pdk_install,
    _setup_success_env,
    _setup_verilog_success_env,
    _stub_openroad_capture,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BLOCK = (
    Path(__file__).parent / "fixtures" / "sta_net_electrical" / "engine_block.txt"
).read_text(encoding="utf-8")

_SELECTIONS = [
    {"net": "ctrl_a"},
    {"pin": "u_b/X"},
    {"pin": "ctrl"},
    {"net": "clk_b"},
    {"pin": "u_tie/HI"},
    {"net": "unused_in"},
    {"net": "nope"},
    {"pin": "load_b/A"},
    {"net": "floating"},
    {"net": "contended"},
    {"pin": "u_m1/X"},
    {"pin": "u_tie2/LO"},
]

_MEASUREMENTS = (
    "load_count",
    "capacitance_pf",
    "worst_rise_slew",
    "worst_fall_slew",
    "max_capacitance",
    "max_transition",
)


def _results(stdout: str = _BLOCK, selections: list | None = None) -> list:
    selections = _SELECTIONS if selections is None else selections
    return net_electrical_corner_field(stdout, selections)["net_electrical"]


# -- a captured engine session ---------------------------------------------- #


def test_captured_session_answers_every_selection_in_request_order():
    results = _results()

    assert [r["index"] for r in results] == list(range(len(_SELECTIONS)))
    assert [r["selection"] for r in results] == _SELECTIONS
    assert [r["status"] for r in results] == [
        *["measured"] * 6,
        "not_found",
        "not_a_driver",
        "no_driver",
        "multiple_drivers",
        "measured",
        "unconnected",
    ]


def test_captured_heavy_branch_lists_every_violator():
    heavy = _results()[0]

    loads = [f"load_a{i}/A" for i in range(10)]
    assert (heavy["driver_pin"], heavy["net"]) == ("u_a/X", "ctrl_a")
    assert (heavy["load_count"], heavy["capacitance_pf"]) == (10, 0.34999)
    assert heavy["worst_rise_slew"] == {
        "status": "measured",
        "value_ns": 4.01425,
        "pin": "load_a0/A",
    }
    assert heavy["worst_fall_slew"]["value_ns"] == 1.77476
    assert heavy["max_capacitance"] == {
        "status": "violated",
        "unit": "pF",
        "checked_pin_count": 1,
        "violation_count": 1,
        "violators": [{"pin": "u_a/X", "value": 0.34999, "limit": 0.13002}],
        "unlimited_pins": [],
        "skipped_pins": [],
    }
    slew = heavy["max_transition"]
    assert (slew["status"], slew["violation_count"]) == ("violated", 11)
    assert [row["pin"] for row in slew["violators"]] == [*loads, "u_a/X"]


def test_captured_passing_net_is_met_with_an_empty_violator_list():
    light = _results()[1]

    for key in ("max_capacitance", "max_transition"):
        assert light[key]["status"] == "met"
        assert light[key]["violators"] == []
        assert light[key]["violation_count"] == 0


def test_captured_port_driver_has_no_limit_and_a_measured_zero_slew():
    port = _results()[2]

    assert (port["driver_pin"], port["load_count"]) == ("ctrl", 1)
    assert port["worst_rise_slew"] == {
        "status": "measured",
        "value_ns": 0.0,
        "pin": "ctrl",
    }
    cap = port["max_capacitance"]
    assert (cap["status"], cap["unlimited_pins"]) == ("not_checked", ["ctrl"])
    assert (cap["violation_count"], cap["violators"]) == (None, None)
    slew = port["max_transition"]
    assert (slew["status"], slew["unlimited_pins"]) == ("partial", ["ctrl"])


def test_captured_ideal_clock_and_constant_pins_are_skipped_not_zero():
    clock, constant = _results()[3:5]

    for edge in ("worst_rise_slew", "worst_fall_slew"):
        assert clock[edge] == {"status": "ideal_clock", "value_ns": None, "pin": None}
        assert constant[edge] == {"status": "constant", "value_ns": None, "pin": None}
    assert clock["capacitance_pf"] > 0
    for key in ("max_capacitance", "max_transition"):
        assert clock[key]["status"] == "not_checked"
        assert clock[key]["violators"] is None
        assert clock[key]["unlimited_pins"] == []
        assert {p["reason"] for p in clock[key]["skipped_pins"]} == {"ideal_clock"}
    assert constant["max_capacitance"]["skipped_pins"] == [
        {"pin": "u_tie/HI", "reason": "constant"}
    ]
    # The engine compares constant pins for maximum transition.
    assert constant["max_transition"]["status"] == "met"


def test_captured_measured_zero_and_unresolved_selections():
    results = _results()

    unused = results[5]
    assert (unused["load_count"], unused["capacitance_pf"]) == (0, 0.0)
    for result in [r for r in results if r["status"] != "measured"]:
        assert result["reason"]
        assert result["driver_pin"] is None
        assert all(result[key] is None for key in _MEASUREMENTS)
    assert "u_m0/X, u_m1/X" in results[9]["reason"]
    assert results[10]["driver_pin"] == "u_m1/X"


# -- partial, damaged and absent engine output ------------------------------ #


def _block(*records: tuple[str, ...]) -> str:
    body = "".join("\t".join((_RECORD, "0", *record)) + "\n" for record in records)
    return f"{_BEGIN}\n{body}{_END}\n"


def _pin(
    name: str,
    *,
    driver: str = "0",
    ideal: str = "0",
    logic: str = "X",
    rise: str = "0.1",
    fall: str = "0.2",
) -> tuple[str, ...]:
    load = "0" if driver == "1" else "1"
    return ("pin", name, driver, load, ideal, logic, rise, fall)


def _table(record_class: str, *rows: str) -> list[tuple[str, str, str]]:
    lines = ["max slew", "", "Pin    Limit    Slew    Slack", "-" * 30, *rows]
    return [("row", record_class, line) for line in lines]


_NET = (
    ("net", "n"),
    ("cap", "0.01"),
    _pin("u/X", driver="1"),
    _pin("v/A"),
)
_MET_CAP = _table("cap", "u/X 0.5 0.01 0.49 (MET)")


def _one(*records: tuple[str, ...], done: bool = True) -> dict:
    closing = (("done",),) if done else ()
    return _results(_block(*records, *closing), [{"net": "n"}])[0]


def test_unlimited_pins_without_a_table_are_not_a_pass():
    result = _one(*_NET)

    for key, pins in (("max_capacitance", ["u/X"]), ("max_transition", ["u/X", "v/A"])):
        assert result[key]["status"] == "not_checked"
        assert result[key]["unlimited_pins"] == pins
        assert result[key]["violators"] is None


def test_only_the_capacitance_check_skips_a_constant_pin():
    result = _one(
        ("net", "n"), ("cap", "0"), _pin("u/X", driver="1", logic="0"), _pin("v/A")
    )

    assert result["max_capacitance"]["skipped_pins"] == [
        {"pin": "u/X", "reason": "constant"}
    ]
    assert result["max_transition"]["unlimited_pins"] == ["u/X", "v/A"]
    assert result["max_transition"]["skipped_pins"] == []


@pytest.mark.parametrize(
    "rows",
    [
        [("row", "slew", "v/A 1.5 0.1 1.4 (MET)")],
        _table("slew", "v/A 1.5 0..1 1.4 (MET)"),
        _table("slew", "v/A 1.5 0.1 1.4 (MET)x/A 1.5 0.1 1.4 (MET)"),
        _table("slew", "v/A 1e999 0.1 1.4 (MET)"),
        _table("slew", "other/A 1.5 0.1 1.4 (MET)"),
        [("check_error", "slew")],
    ],
    ids=["no-rule", "bad-number", "spliced", "overflow", "other-net", "raised"],
)
def test_an_unreadable_table_is_unavailable_not_an_empty_list(rows):
    result = _one(*_NET, *_MET_CAP, *rows)

    assert result["status"] == "measured"
    assert result["max_capacitance"]["status"] == "met"
    assert result["max_transition"] == {
        "status": "unavailable",
        "unit": "ns",
        "checked_pin_count": None,
        "violation_count": None,
        "violators": None,
        "unlimited_pins": None,
        "skipped_pins": None,
    }


@pytest.mark.parametrize("slew", ["", "nan", "x"])
def test_one_unreadable_slew_leaves_the_worst_unknown(slew):
    result = _one(
        ("net", "n"), ("cap", "0"), _pin("u/X", driver="1"), _pin("v/A", rise=slew)
    )

    assert result["worst_rise_slew"] == {
        "status": "unavailable",
        "value_ns": None,
        "pin": None,
    }
    assert result["worst_fall_slew"]["status"] == "measured"


@pytest.mark.parametrize("cap", [("cap", "inf"), ("cap", ""), ("other",)])
def test_an_unreadable_capacitance_is_null_not_zero(cap):
    result = _one(("net", "n"), cap, _pin("u/X", driver="1"))

    assert (result["load_count"], result["capacitance_pf"]) == (0, None)


@pytest.mark.parametrize(
    ("records", "done", "reason"),
    [
        (_NET, False, "incomplete"),
        ((("error", "boom"),), False, "engine query failed: boom"),
        ((("pin", "u/X", "1"),), True, "unreadable pin record"),
        (((_pin("u/X", driver="2"),)), True, "unreadable pin record"),
        ((), True, "net record is absent"),
    ],
)
def test_a_broken_selection_is_unavailable(records, done, reason):
    result = _one(*records, done=done)

    assert result["status"] == "unavailable"
    assert reason in result["reason"]
    assert all(result[key] is None for key in _MEASUREMENTS)


def test_a_driver_pin_absent_from_its_net_is_unavailable():
    block = _block(*_NET, ("done",))

    assert _results(block, [{"pin": "w/X"}])[0]["status"] == "unavailable"


def test_an_absent_block_marks_every_selection_unavailable():
    results = _results("nothing")

    assert [r["status"] for r in results] == ["unavailable"] * len(_SELECTIONS)


# -- request validation and script ------------------------------------------ #


@pytest.mark.parametrize("value", [None, []])
def test_omitted_and_empty_selections_are_none(value):
    constraints = {} if value is None else {"report_nets": value}

    assert validate_report_nets(constraints, False) is None
    assert net_electrical_lines(None) == []
    assert net_electrical_corner_field(_BLOCK, None) == {}


@pytest.mark.parametrize(
    "value",
    [
        "n",
        {},
        False,
        ["n"],
        [{}],
        [{"pin": "u/X", "net": "n"}],
        [{"port": "n"}],
        [{"net": ""}],
        [{"net": " n"}],
        [{"net": "a\tb"}],
        [{"pin": 3}],
        [{"net": "n"}, {"net": "n"}],
    ],
)
def test_a_malformed_value_is_a_request_error_naming_the_field(value):
    with pytest.raises(PostRouteStaError, match=r"request\.constraints\.report_nets"):
        validate_report_nets({"report_nets": value}, False)


def test_names_are_quoted_as_literal_tcl_words():
    lines = net_electrical_lines([{"net": "bus[0]"}, {"pin": "a$b/X"}])

    assert any(r"[list 0 net bus\[0\] 1 pin a\$b/X]" in line for line in lines)


def _script(**extra: object) -> list[str]:
    return post_route_sta._sta_netlist_script_lines(
        verilog_path="top.v",
        hdl_toplevel="top",
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        liberty_path="deck.lib",
        clock_port="clk",
        clock_period_ns=1.0,
        **extra,
    )


def test_script_is_unchanged_without_selections():
    assert _script() == _script(report_nets=None)
    block = net_electrical_lines([{"net": "n"}])
    selected = _script(report_nets=[{"net": "n"}])
    start = selected.index(block[1]) - 1
    assert selected[start : start + len(block)] == block
    assert [*selected[:start], *selected[start + len(block) :]] == _script()


# -- run_sta and the CLI ---------------------------------------------------- #


def _append_block(monkeypatch) -> None:
    """Make every stubbed engine run also print the captured record block."""
    inner = post_route_sta.subprocess.run

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if completed.stdout and post_route_sta._WORST_PATHS_BEGIN in completed.stdout:
            completed.stdout += _BLOCK
        return completed

    patch_openroad_run(monkeypatch, run)


def _boundary_request(tmp_path, monkeypatch, pdk=None, **constraints) -> str:
    overrides = {"pdk": pdk} if pdk else {}
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints={"clock_port": "clk", "clock_period_ns": 2.0, **constraints},
        **overrides,
    )
    return request_path


def test_run_sta_single_corner_response(tmp_path, monkeypatch):
    request_path = _boundary_request(tmp_path, monkeypatch, report_nets=_SELECTIONS)
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_block(monkeypatch)

    report = run_sta(request_path)

    assert "proc klt_net_measure" in scripts[0]
    assert report["net_electrical"] == _results()


def test_run_sta_every_corner_entry_carries_the_results(tmp_path, monkeypatch):
    corners = ["tt_025C_1v80", "ss_100C_1v60"]
    request_path = _boundary_request(
        tmp_path,
        monkeypatch,
        pdk={"cell_library": "sky130_fd_sc_hd", "corners": corners},
        report_nets=_SELECTIONS,
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner="ss_100C_1v60")
    _stub_openroad_capture(
        monkeypatch, {name: "boundary_tt_025C_1v80" for name in corners}
    )
    _append_block(monkeypatch)

    report = run_sta(request_path)

    assert "net_electrical" not in report
    assert [c["net_electrical"] for c in report["corners"]] == [_results()] * 2


def test_run_sta_omitted_field_adds_no_key(tmp_path, monkeypatch):
    request_path = _boundary_request(tmp_path, monkeypatch)
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})

    report = run_sta(request_path)

    assert "net_electrical" not in report
    assert "klt_net_" not in scripts[0]


def test_run_sta_rejects_the_key_in_def_mode(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "report_nets": [{"net": "n"}],
        },
    )

    with pytest.raises(PostRouteStaError, match="report_nets is supported only with"):
        run_sta(request_path)


def test_cli_text_output_renders_the_block(tmp_path, monkeypatch, capsys):
    request_path = _boundary_request(tmp_path, monkeypatch, report_nets=_SELECTIONS)
    _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_block(monkeypatch)

    assert main(["sta", request_path, "--format", "text"]) == 0

    out = capsys.readouterr().out
    assert (
        "net_electrical[0] net=ctrl_a: driver=u_a/X net=ctrl_a loads=10 "
        "capacitance_pf=0.34999" in out
    )
    assert "worst_rise_slew: 4.01425 ns at load_a0/A" in out
    assert "u_a/X: value=0.34999 limit=0.13002 pF" in out
    assert "net_electrical[3] net=clk_b: driver=u_cb/X" in out
    assert "worst_fall_slew: ideal_clock" in out
    assert "max_capacitance: not_checked (checked=0, unlimited=0, skipped=1)" in out
    assert "net_electrical[6] net=nope: not_found" in out


def test_text_output_marks_unavailable_measurements(capsys):
    result = _one(("net", "n"), _pin("u/X", driver="1"), ("check_error", "slew"))

    print_net_electrical([result], indent="")

    out = capsys.readouterr().out
    assert "capacitance_pf=unavailable" in out
    assert "max_transition: unavailable" in out
