"""The limit census against a live OpenROAD + sky130A (issue #11278).

Each test is registered in the post-route-sta-live lane by ``_LIVE_ONLY``
(issue #7541) and skipped everywhere else.
"""

from pathlib import Path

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
#: Instance pins the sky130 deck gives no ``max_capacitance``: its inputs.
_NO_CAP_LIMIT = {
    "ff1/D",
    "ff1/RESET_B",
    "ff2/D",
    "lat/D",
    "u_icg/GATE",
    *_PORTS,
}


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
            **_census("pins", 21, 3, 12, None, 6),
            "unlimited_sample": cap["limit_census"]["unlimited_sample"],
        }
        assert len(cap["limit_census"]["unlimited_sample"]) == 5
        assert set(cap["limit_census"]["unlimited_sample"]) <= _NO_CAP_LIMIT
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
        "pins", 22, 2, 9, ["ff1/D", "ff1/RESET_B", "ff2/D", "ff2/RESET_B", "d1"], 11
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


@_LIVE_ONLY
def test_live_engine_limit_census_liberty_without_limits(tmp_path, monkeypatch):
    """The issue's case on the real engine: the sky130 deck with every
    ``max_transition``, ``max_capacitance`` and ``min_pulse_width``
    declaration removed. The three classes still read ``checked`` /
    ``violation_count: 0`` -- and now say the engine compared nothing,
    against the pins it could have."""
    from klayout_tools import post_route_sta

    liberty_path, _, _ = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    stripped = tmp_path / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    stripped.write_text(_strip_limits(Path(liberty_path).read_text()))
    real_resolve = post_route_sta._resolve_liberty
    monkeypatch.setattr(
        post_route_sta,
        "_resolve_liberty",
        lambda cell_library, corner, **kwargs: (
            str(stripped),
            *real_resolve(cell_library, corner, **kwargs)[1:],
        ),
    )
    request_path = _census_request(tmp_path, corner="tt_025C_1v80")

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["status"] == "ok"
    checks = report["electrical_checks"]
    for name in ("max_transition", "max_capacitance"):
        assert (checks[name]["coverage"], checks[name]["violation_count"]) == (
            "checked",
            0,
        )
        assert checks[name]["limit_census"] == {
            **_census("pins", 21, 0, 15, None, 6),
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
