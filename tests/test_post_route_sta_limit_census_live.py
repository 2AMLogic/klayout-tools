"""The limit census against a live OpenROAD + sky130A (issue #11278).

Each test is registered in the post-route-sta-live lane by ``_LIVE_ONLY``
(issue #7541) and skipped everywhere else.
"""

from pathlib import Path

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request
from test_post_route_sta_limit_census import _census

_FIXTURE = Path(__file__).parent / "fixtures" / "sta_electrical_checks"


#: Flops, a latch and a clock-gate on ``sky130_fd_sc_hd``: 13 instance pins
#: and 8 ports. Ideal clocks keep the ``clk`` net's pins and the gated clock
#: net's pins out of the maximum-limit checks (``clk``, ``u_icg/CLK``,
#: ``u_icg/GCLK``, ``ff1/CLK``, ``ff2/CLK``, ``lat/GATE``); the latch's
#: ``GATE`` declares a high pulse-width limit only; sky130 declares no
#: ``min_period`` anywhere.
_CENSUS_NETLIST = """module top (clk, en, d1, d2, rst_n, q1, q2, ql);
  input clk, en, d1, d2, rst_n;
  output q1, q2, ql;
  sky130_fd_sc_hd__dlclkp_1 u_icg (.CLK(clk), .GATE(en), .GCLK(gclk));
  sky130_fd_sc_hd__dfrtp_1 ff1 (.CLK(gclk), .D(d1), .RESET_B(rst_n), .Q(q1));
  sky130_fd_sc_hd__dfxtp_1 ff2 (.CLK(clk), .D(d2), .Q(q2));
  sky130_fd_sc_hd__dlxtp_1 lat (.D(d2), .GATE(gclk), .Q(ql));
endmodule
"""
_PORTS = {"clk", "en", "d1", "d2", "rst_n", "q1", "q2", "ql"}
#: Drivers the sky130 deck gives no ``max_capacitance``: the input ports
#: outside the ideal clock.
_NO_CAP_LIMIT = ["d1", "d2", "en", "rst_n"]


def _census_request(tmp_path: Path, **pdk: object) -> str:
    _write(tmp_path / "top.v", _CENSUS_NETLIST)
    return _write_request(
        tmp_path / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", **pdk},
            "constraints": {"clock_port": "clk", "clock_period_ns": 2.0},
        },
    )


@_LIVE_ONLY
def test_live_engine_limit_census_verilog_multi_corner(tmp_path):
    """A real ``verilog`` session at two corners: the census of each class
    matches the design, pin for pin, and ``min_period`` -- a class sky130
    never declares -- reads ``checked`` / ``violation_count: 0`` next to
    ``limited_count: 0``."""
    request_path = _census_request(tmp_path, corners=["tt_025C_1v80", "ss_100C_1v60"])

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert len(report["corners"]) == 2
    for corner in report["corners"]:
        checks = corner["electrical_checks"]
        slew = checks["max_transition"]
        assert (slew["coverage"], slew["violation_count"]) == ("checked", 0)
        assert slew["limit_census"] == {
            **_census("pins", 21, 8, 7, None, 6),
            "unlimited_sample": slew["limit_census"]["unlimited_sample"],
        }
        assert len(slew["limit_census"]["unlimited_sample"]) == 5
        assert set(slew["limit_census"]["unlimited_sample"]) <= _PORTS
        cap = checks["max_capacitance"]
        assert (cap["coverage"], cap["violation_count"]) == ("checked", 0)
        assert cap["limit_census"] == {
            **_census("pins", 21, 3, 4, None, 14),
            "unlimited_sample": cap["limit_census"]["unlimited_sample"],
        }
        assert sorted(cap["limit_census"]["unlimited_sample"]) == _NO_CAP_LIMIT
        assert checks["min_pulse_width"]["limit_census"] == _census(
            "checks", 6, 5, 1, ["lat/GATE (low)"], 0
        )
        period = checks["min_period"]
        assert (period["coverage"], period["violation_count"]) == ("checked", 0)
        assert period["limit_census"] == _census(
            "pins", 3, 0, 3, ["ff1/CLK", "ff2/CLK", "lat/GATE"], 0
        )


@_LIVE_ONLY
def test_live_engine_limit_census_def_mode_with_spef(tmp_path):
    """The same census from a routed DEF + SPEF session (the fixture of
    issue #3621), with its deliberate ``max_transition`` / ``max_capacitance``
    violator still counted."""
    for name in ("top.def", "top.spef", "request.json"):
        _write(tmp_path / name, (_FIXTURE / name).read_text(encoding="utf-8"))

    report = run_sta(str(tmp_path / "request.json"), pdk_variant="sky130A")

    checks = report["electrical_checks"]
    assert checks["parasitics_source"] == "spef"
    assert checks["max_transition"]["violation_count"] == 1
    assert checks["max_transition"]["limit_census"] == _census(
        "pins", 22, 6, 5, ["d1", "d2", "q1", "q2", "rst_n"], 11
    )
    assert checks["max_capacitance"]["violation_count"] == 1
    assert checks["max_capacitance"]["limit_census"] == _census(
        "pins", 22, 2, 3, ["d1", "d2", "rst_n"], 17
    )
    assert checks["min_pulse_width"]["limit_census"] == _census(
        "checks", 4, 4, 0, [], 0
    )
    assert checks["min_period"]["limit_census"] == _census(
        "pins", 2, 0, 2, ["ff1/CLK", "ff2/CLK"], 0
    )


def _strip_limits(liberty_text: str) -> str:
    """The same deck with every ``max_transition`` / ``max_capacitance``
    attribute (the library default included) and every ``min_pulse_width``
    timing group removed: a Liberty that declares no limit of three of the
    four classes anywhere. With only the per-pin attributes gone the library
    default ``default_max_transition`` still limits the three output pins the
    clock does not reach (measured on the real engine)."""
    kept: list[str] = []
    group: list[str] | None = None
    depth = 0
    for line in liberty_text.splitlines(keepends=True):
        stripped = line.strip()
        if group is not None:
            group.append(line)
            depth += line.count("{") - line.count("}")
            if depth == 0:
                if 'timing_type : "min_pulse_width"' not in "".join(group):
                    kept.extend(group)
                group = None
            continue
        if stripped.startswith("timing") and stripped.rstrip().endswith("{"):
            group = [line]
            depth = line.count("{") - line.count("}")
            continue
        if stripped.startswith(
            ("max_transition :", "max_capacitance :", "default_max_transition :")
        ):
            continue
        kept.append(line)
    return "".join(kept)


def test_strip_limits_removes_every_declaration_of_the_three_classes():
    stripped = _strip_limits(
        "library (x) {\n"
        "  default_max_transition : 1.5;\n"
        "  cell (a) {\n"
        "    pin (CLK) {\n"
        "      max_transition : 1.5;\n"
        "      timing () {\n"
        '        timing_type : "min_pulse_width";\n'
        "        rise_constraint (c) { values (1.0); }\n"
        "      }\n"
        "      timing () {\n"
        '        timing_type : "setup_rising";\n'
        "      }\n"
        "    }\n"
        "    pin (Q) {\n"
        "      max_capacitance : 0.2;\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    assert stripped == (
        "library (x) {\n"
        "  cell (a) {\n"
        "    pin (CLK) {\n"
        "      timing () {\n"
        '        timing_type : "setup_rising";\n'
        "      }\n"
        "    }\n"
        "    pin (Q) {\n"
        "    }\n"
        "  }\n"
        "}\n"
    )


def _rewrite_liberty(tmp_path: Path, monkeypatch, rewrite) -> None:
    """Make ``run_sta`` read the sky130 typical deck passed through
    ``rewrite``."""
    liberty_path, _, _ = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    edited = tmp_path / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    edited.write_text(rewrite(Path(liberty_path).read_text()))
    real_resolve = post_route_sta._resolve_liberty
    monkeypatch.setattr(
        post_route_sta,
        "_resolve_liberty",
        lambda cell_library, corner, **kwargs: (
            str(edited),
            *real_resolve(cell_library, corner, **kwargs)[1:],
        ),
    )


def _add_reset_min_period(liberty_text: str) -> str:
    """The same deck with a 1 ns ``min_period`` on ``dfrtp_1``'s ``RESET_B``."""
    cell = liberty_text.index('cell ("sky130_fd_sc_hd__dfrtp_1")')
    body = liberty_text.index("{", liberty_text.index('pin ("RESET_B")', cell)) + 1
    return liberty_text[:body] + "\nmin_period : 1.0;" + liberty_text[body:]


@_LIVE_ONLY
def test_live_engine_passing_min_period_matches_direct_report(tmp_path, monkeypatch):
    _rewrite_liberty(tmp_path, monkeypatch, _add_reset_min_period)
    request_path = _census_request(tmp_path, corner="tt_025C_1v80")
    _write(
        tmp_path / "top.v", _CENSUS_NETLIST.replace(".RESET_B(rst_n)", ".RESET_B(clk)")
    )
    period = run_sta(request_path, pdk_variant="sky130A")["electrical_checks"][
        "min_period"
    ]
    assert (period["coverage"], period["violation_count"]) == ("checked", 0)

    # Replay the same setup, then read the engine's row at the clocked reset.
    script = tmp_path / ".klt" / "sta" / "sta_top.tcl"
    prefix = script.read_text().split("report_worst_slack_metric -setup", 1)[0]
    direct = tmp_path / "direct.tcl"
    direct.write_text(
        prefix
        + "set_cmd_units -time ns\n"
        + "report_check_types -min_period -max_count 20 -digits 5\n"
    )
    result = post_route_sta.run_openroad(
        str(direct),
        str(tmp_path / "direct.json"),
        error_cls=post_route_sta.PostRouteStaError,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    [row] = [
        line.split() for line in result.stdout.splitlines() if line.endswith("(MET)")
    ]
    pin, _required, _actual, slack, _status = row
    assert (float(slack), pin) == (1.0, "ff1/RESET_B")
    assert (period["min_slack_ns"], period["min_slack_pin"]) == (float(slack), pin)


@_LIVE_ONLY
def test_live_engine_limit_census_clocked_reset_and_tie_cell(tmp_path, monkeypatch):
    """A clock on ``rst_n`` makes ``ff1/RESET_B`` a clock end the engine
    checks for pulse width and period, and a tie cell's constant outputs are
    drivers it never checks for capacitance."""
    _rewrite_liberty(tmp_path, monkeypatch, _add_reset_min_period)
    netlist = _CENSUS_NETLIST.replace("q1, q2, ql", "q1, q2, ql, qt").replace(
        "endmodule",
        "  sky130_fd_sc_hd__conb_1 tie (.HI(tie_hi), .LO(tie_lo));\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff3 (.CLK(clk), .D(tie_hi), .Q(qt));\n"
        "endmodule",
    )
    _write(tmp_path / "top.v", netlist)
    request_path = _write_request(
        tmp_path / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {
                "clocks": [
                    {"port": "clk", "period_ns": 2.0},
                    {"port": "rst_n", "period_ns": 0.15},
                ]
            },
        },
    )

    checks = run_sta(request_path, pdk_variant="sky130A")["electrical_checks"]

    cap = checks["max_capacitance"]["limit_census"]
    assert cap == {
        **_census("pins", 27, 4, 3, None, 20),
        "unlimited_sample": cap["unlimited_sample"],
    }
    assert sorted(cap["unlimited_sample"]) == ["d1", "d2", "en"]
    pulse = checks["min_pulse_width"]
    assert pulse["worst_pin"] == "ff1/RESET_B"
    assert pulse["limit_census"] == {
        **_census("checks", 10, 8, 2, None, 0),
        "unlimited_sample": pulse["limit_census"]["unlimited_sample"],
    }
    assert sorted(pulse["limit_census"]["unlimited_sample"]) == [
        "ff1/RESET_B (high)",
        "lat/GATE (low)",
    ]
    period = checks["min_period"]
    assert (period["violation_count"], period["worst_pin"]) == (1, "ff1/RESET_B")
    assert period["limit_census"] == {
        **_census("pins", 5, 1, 4, None, 0),
        "unlimited_sample": period["limit_census"]["unlimited_sample"],
    }


@_LIVE_ONLY
def test_live_engine_limit_census_liberty_without_limits(tmp_path, monkeypatch):
    """The issue's case on the real engine: the sky130 deck with every
    ``max_transition``, ``max_capacitance`` and ``min_pulse_width``
    declaration removed. The three classes still read ``checked`` /
    ``violation_count: 0`` -- and now say the engine compared nothing,
    against the pins it could have."""
    _rewrite_liberty(tmp_path, monkeypatch, _strip_limits)
    request_path = _census_request(tmp_path, corner="tt_025C_1v80")

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["status"] == "ok"
    checks = report["electrical_checks"]
    for name, unlimited, skipped in (
        ("max_transition", 15, 6),
        ("max_capacitance", 7, 14),
    ):
        assert (checks[name]["coverage"], checks[name]["violation_count"]) == (
            "checked",
            0,
        )
        assert checks[name]["limit_census"] == {
            **_census("pins", 21, 0, unlimited, None, skipped),
            "unlimited_sample": checks[name]["limit_census"]["unlimited_sample"],
        }
        assert len(checks[name]["limit_census"]["unlimited_sample"]) == 5
    assert checks["min_pulse_width"]["violation_count"] == 0
    assert checks["min_pulse_width"]["limit_census"] == _census(
        "checks",
        6,
        0,
        6,
        [
            "ff1/CLK (low)",
            "ff1/CLK (high)",
            "ff2/CLK (low)",
            "ff2/CLK (high)",
            "lat/GATE (low)",
        ],
        0,
    )
    # The class the stripped deck still leaves alone is unchanged.
    assert checks["min_period"]["limit_census"] == _census(
        "pins", 3, 0, 3, ["ff1/CLK", "ff2/CLK", "lat/GATE"], 0
    )
