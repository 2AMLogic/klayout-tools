"""The clock uncertainty report agrees with the Tcl applied in each corner,
on every clock the session creates (issue #10934)."""

import json
from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools._sta_clock_uncertainty import clock_uncertainty_block
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sta_script_text,
    _stub_openroad_clock_capture,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CORNERS = ("tt_025C_1v80", "ss_100C_1v60")
_SIDES = {"setup_ns": 0.1, "hold_ns": 0.04}
#: One clock of each kind a session creates, in creation order: the primary
#: port clock, a secondary port clock, a virtual clock, a generated clock
#: under its default name and a generated clock under an explicit name.
_CLOCKS = ["clk", "aux", "ext", "klt_gen_clk_0", "div"]
_CREATED = [
    "create_clock -name clk -period 2.0 [get_ports clk]",
    "create_clock -name aux -period 4.0 [get_ports aux]",
    "create_clock -name ext -period 8.0",
    "create_generated_clock -name klt_gen_clk_0 ",
    "create_generated_clock -name div ",
]
_PREFIX = "set_clock_uncertainty "


def _constraints(**overrides) -> dict:
    constraints = {
        "clocks": [
            {"port": "clk", "period_ns": 2.0},
            {"port": "aux", "period_ns": 4.0},
        ],
        "virtual_clocks": [{"name": "ext", "period_ns": 8.0}],
        "generated_clocks": [
            {"source": "clk", "pin": "div_ff/Q", "divide_by": 2},
            {"source": "aux", "pin": "div2/Q", "divide_by": 2, "name": "div"},
        ],
    }
    constraints.update(overrides)
    return constraints


def _lines(sides: dict[str, float]) -> list[str]:
    """The session's uncertainty lines for *sides*: one per side per clock."""
    return [
        f"{_PREFIX}-{side[:-3]} {value} [get_clocks {clock}]"
        for clock in _CLOCKS
        for side, value in sides.items()
    ]


def _uncertainty(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(_PREFIX)]


def _created_at(lines: list[str], clock: str) -> int:
    """Where the session creates *clock*."""
    created = _CREATED[_CLOCKS.index(clock)]
    if created.endswith("]"):
        return lines.index(created)
    return next(i for i, line in enumerate(lines) if line.startswith(created))


@pytest.mark.parametrize("multi_corner", [False, True])
@pytest.mark.parametrize(
    "sides, expected, commands",
    [
        ({"setup_ns": None}, {"applied": False}, []),
        ({"hold_ns": None}, {"applied": False}, []),
        ({"setup_ns": None, "hold_ns": None}, {"applied": False}, []),
        (
            {"setup_ns": None, "hold_ns": 0.125},
            {
                "applied": True,
                "setup_ns": None,
                "hold_ns": 0.125,
                "clocks": ["clk"],
            },
            ["set_clock_uncertainty -hold 0.125"],
        ),
        (
            {"setup_ns": 0, "hold_ns": None},
            {"applied": True, "setup_ns": 0.0, "hold_ns": None, "clocks": ["clk"]},
            ["set_clock_uncertainty -setup 0.0"],
        ),
    ],
)
def test_clock_uncertainty_echo(
    tmp_path, monkeypatch, multi_corner, sides, expected, commands
):
    setup = _setup_multi_corner_env if multi_corner else _setup_success_env
    request_path = setup(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(clock_uncertainty_ns=sides),
    )
    scripts = _stub_openroad_clock_capture(
        monkeypatch,
        {None: "propagated_buffered", "ss_100C_1v60": "propagated_buffered"},
    )

    assert run_sta(request_path)["clock_uncertainty"] == expected
    assert len(scripts) == (2 if multi_corner else 1)
    for script in scripts:
        assert [
            line.split(" [get_clocks")[0]
            for line in script.splitlines()
            if line.startswith(_PREFIX)
        ] == commands


def test_block_names_the_derated_clocks_only_when_applied():
    """``clocks`` lists every derated clock in creation order; a block no
    uncertainty was applied to stays ``{"applied": false}``, whatever clocks
    the request declares."""
    extras = post_route_sta._validate_clock_extras(_constraints())
    for uncertainty in (None, {"setup_ns": None}, {"setup_ns": None, "hold_ns": None}):
        assert clock_uncertainty_block("clk", uncertainty, extras) == {"applied": False}
    assert clock_uncertainty_block("clk", _SIDES, extras) == {
        "applied": True,
        **_SIDES,
        "clocks": _CLOCKS,
    }


@pytest.mark.parametrize("mode", ["def", "verilog"])
@pytest.mark.parametrize("sides", [_SIDES, 0.3], ids=["object", "scalar"])
def test_every_clock_of_the_session_is_derated(tmp_path, monkeypatch, mode, sides):
    """Issue #10934: one ``set_clock_uncertainty`` per side for the primary,
    secondary, virtual and generated clocks, each after its clock is created,
    and nothing else in the session changes."""
    setup = _setup_success_env if mode == "def" else _setup_verilog_success_env
    values = (
        {"setup_ns": sides, "hold_ns": sides} if isinstance(sides, float) else sides
    )
    request_path = setup(
        tmp_path, monkeypatch, constraints=_constraints(clock_uncertainty_ns=sides)
    )
    _stub_openroad_success(monkeypatch)
    report = run_sta(request_path)
    lines = _sta_script_text(tmp_path).splitlines()

    assert report["clock_uncertainty"] == {"applied": True, **values, "clocks": _CLOCKS}
    assert _uncertainty(lines) == _lines(values)
    for line in _uncertainty(lines):
        clock = line.split("[get_clocks ")[1].rstrip("]")
        assert _created_at(lines, clock) < lines.index(line)

    setup(tmp_path, monkeypatch, constraints=_constraints())
    run_sta(request_path)
    assert [line for line in lines if not line.startswith(_PREFIX)] == (
        _sta_script_text(tmp_path).splitlines()
    )


def test_every_corner_session_derates_each_clock(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints(clock_uncertainty_ns=0.3)
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert report["clock_uncertainty"] == {
        "applied": True,
        "setup_ns": 0.3,
        "hold_ns": 0.3,
        "clocks": _CLOCKS,
    }
    for corner in _CORNERS:
        lines = _sta_script_text(tmp_path, f"sta_top__{corner}.tcl").splitlines()
        assert _uncertainty(lines) == _lines({"setup_ns": 0.3, "hold_ns": 0.3})


_DIVIDER = Path(__file__).parent / "fixtures" / "sta_generated_clocks" / "divider.def"


def _divider(tmp_path, name: str, **extra) -> dict:
    """Time `divider.def` on the real engine: `sink_ff` is clocked by the
    generated clock `klt_gen_clk_0` and `slow_q` is its output."""
    request = {
        "def": str(_DIVIDER),
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {
            "clock_port": "clk",
            "clock_period_ns": 10.0,
            "input_delay_ns": 0.0,
            "output_delay_ns": 0.0,
            "generated_clocks": [{"source": "clk", "pin": "div_ff/Q", "divide_by": 2}],
            "report_ports": ["slow_q"],
            "report_instances": ["sink_ff"],
            **extra,
        },
    }
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return run_sta(str(path), pdk_variant="sky130A")


def _divider_paths(report: dict) -> dict[tuple[str, str], float]:
    """``(endpoint, side) -> slack`` of the `clk`-launched path into
    `sink_ff/D`, which the generated clock captures, and of the generated
    clock's output path through `slow_q`."""
    rows = [
        (report["instance_paths"]["sink_ff"]["into"], "sink_ff/D"),
        (report["port_paths"]["slow_q"], "slow_q"),
    ]
    for row, endpoint in rows:
        assert (row["setup"]["status"], row["setup"]["endpoint"]) == ("ok", endpoint)
    return {
        (endpoint, side): row[side]["slack_ns"]
        for row, endpoint in rows
        for side in ("setup", "hold")
    }


@_LIVE_ONLY
def test_live_engine_uncertainty_derates_the_generated_domain(tmp_path):
    """The generated clock's own line derates the paths it captures: the
    engine applies a clock's uncertainty on the capture side, so each of the
    two paths loses exactly the requested value on both sides."""
    control = _divider_paths(_divider(tmp_path, "control"))
    derated = _divider(tmp_path, "derated", clock_uncertainty_ns=0.3)

    assert derated["clock_uncertainty"] == {
        "applied": True,
        "setup_ns": 0.3,
        "hold_ns": 0.3,
        "clocks": ["clk", "klt_gen_clk_0"],
    }
    assert _divider_paths(derated) == {
        key: pytest.approx(slack - 0.3, abs=1e-4) for key, slack in control.items()
    }
