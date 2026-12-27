"""The ``io_constraints`` echo of ``klt sta`` (issue #11279).

A report states the I/O delays and output loads every analyzed corner
applied, so a reader need not keep the request beside it to know what
constrained the numbers. ``post_route_sta_io_constraints._io_constraints_block``
builds the block from the validated values and the response header hoists it
once to the top level of both response shapes. Lives in its own module, and
imports the shared request / stub helpers from ``tests.test_post_route_sta``
unchanged, so that size-baselined file does not grow.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from klayout_tools import post_route_sta_io_constraints
from klayout_tools.cli import main
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sta_script_text,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)
from test_post_route_sta_derived_input_delay import _CONSTRAINTS as _DERIVED
from test_post_route_sta_derived_input_delay import _stub_derived

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_KEYS = (
    "input_delay_ns",
    "output_delay_ns",
    "input_delays",
    "output_delays",
    "output_load_pf",
    "output_loads",
)
_UNSET = dict.fromkeys(_KEYS)
_PLAIN = {"clock_port": "clk", "clock_period_ns": 2.0}
_CONSTRAINTS = {
    "clocks": [{"port": "clk", "period_ns": 2.0}, {"port": "dqs", "period_ns": 2.0}],
    "input_delay_ns": 0.0,
    "output_delay_ns": 0.1,
    "input_delays": {
        "a_in": {"min_ns": 0.3, "max_ns": 0.6},
        "bus[1]": {"min_ns": -0.2},
        "d[0]": {"clock": "dqs", "max_ns": 0.1},
    },
    "output_delays": {"q_a": {"max_ns": 0.5}, "q_b": {"min_ns": 0, "max_ns": 0}},
    "output_load_pf": 0.02,
    "output_loads": {"tmds[0]": 0.05, "tmds[1]": 0},
}

_ECHO = {
    "input_delay_ns": 0.0,
    "output_delay_ns": 0.1,
    "input_delays": {
        "a_in": {"min_ns": 0.3, "max_ns": 0.6},
        "bus[1]": {"min_ns": -0.2},
        "d[0]": {"max_ns": 0.1, "clock": "dqs"},
    },
    "output_delays": {"q_a": {"max_ns": 0.5}, "q_b": {"min_ns": 0.0, "max_ns": 0.0}},
    "output_load_pf": 0.02,
    "output_loads": {"tmds[0]": 0.05, "tmds[1]": 0.0},
}

_BUS1_MIN = (
    "set_input_delay -min -0.2 -clock clk [dict get $klt_ports_by_name bus\\[1\\]]"
)
_D0_MAX = "set_input_delay -max 0.1 -clock dqs [dict get $klt_ports_by_name d\\[0\\]]"


def _values(**overrides) -> SimpleNamespace:
    """A constraints record whose echoed fields are all unset, save ``overrides``."""
    values = {
        "input_delay_ns": None,
        "output_delay_ns": None,
        "input_delays": None,
        "output_delays": None,
        "boundary": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _script_lines(script: str, port_tcl: str) -> list[str]:
    suffix = f"[dict get $klt_ports_by_name {port_tcl}]"
    return [line for line in script.splitlines() if line.endswith(suffix)]


def test_block_echoes_the_validated_values():
    block = post_route_sta_io_constraints._io_constraints_block(
        _values(
            input_delay_ns=0.0,
            output_delay_ns=0.1,
            input_delays={"a_in": {"min_ns": 0.3, "max_ns": 0.6}},
            output_delays={"q_a": {"max_ns": 0.5}},
            boundary={
                "driving_cell": {"cell": "buf_2", "pin": "X"},
                "output_load_pf": 0.02,
                "output_loads": {"tmds[0]": 0.05},
            },
        )
    )

    assert block == {
        "input_delay_ns": 0.0,
        "output_delay_ns": 0.1,
        "input_delays": {"a_in": {"min_ns": 0.3, "max_ns": 0.6}},
        "output_delays": {"q_a": {"max_ns": 0.5}},
        "output_load_pf": 0.02,
        "output_loads": {"tmds[0]": 0.05},
    }
    assert list(block) == list(_KEYS)


@pytest.mark.parametrize(
    ("values", "set_fields"),
    [
        (_values(), {}),
        (_values(boundary={"driving_cell": {"cell": "buf_2", "pin": "X"}}), {}),
        (
            _values(boundary={"output_loads": {"tmds[0]": 0.05}}),
            {"output_loads": {"tmds[0]": 0.05}},
        ),
        (
            _values(boundary={"output_load_pf": 0}),
            {"output_load_pf": 0.0},
        ),
    ],
)
def test_block_keeps_omitted_constraints_unset(values, set_fields):
    block = post_route_sta_io_constraints._io_constraints_block(values)

    assert block == {**_UNSET, **set_fields}
    assert list(block) == list(_KEYS)


def test_block_entry_keeps_an_omitted_bound_unset_beside_a_scalar_default():
    block = post_route_sta_io_constraints._io_constraints_block(
        _values(
            input_delay_ns=0.0,
            input_delays={"bus[1]": {"min_ns": -0.2}},
        )
    )

    assert block["input_delay_ns"] == 0.0
    assert block["input_delays"] == {"bus[1]": {"min_ns": -0.2}}


@pytest.mark.parametrize("mode", ["def", "verilog"])
def test_run_sta_echoes_io_constraints_on_a_single_corner(tmp_path, monkeypatch, mode):
    """The echo states what the session applied: a one-bound entry gets
    exactly that bound's line, whichever clock it names, and its other side
    is left unconstrained."""
    setup = _setup_success_env if mode == "def" else _setup_verilog_success_env
    request_path = setup(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    assert report["io_constraints"] == _ECHO
    assert list(report["io_constraints"]) == list(_KEYS)
    script = _sta_script_text(tmp_path)
    assert _script_lines(script, "bus\\[1\\]") == [_BUS1_MIN]
    assert _script_lines(script, "d\\[0\\]") == [_D0_MAX]
    assert "set_input_delay 0.0 -clock clk $klt_input_default_ports" in script
    assert "set_output_delay 0.1 -clock clk $klt_output_default_ports" in script
    assert "set_load 0.02 $klt_load_default_ports" in script
    assert "set_load 0.05 [dict get $klt_ports_by_name tmds\\[0\\]]" in script
    assert "set_load 0.0 [dict get $klt_ports_by_name tmds\\[1\\]]" in script


def test_run_sta_echoes_io_constraints_once_on_a_corners_response(
    tmp_path, monkeypatch
):
    """Hoisted once; each corner session applied the values the echo states."""
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_CONSTRAINTS
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert report["io_constraints"] == _ECHO
    assert [entry["corner"] for entry in report["corners"]] == [
        "tt_025C_1v80",
        "ss_100C_1v60",
    ]
    for entry in report["corners"]:
        assert "io_constraints" not in entry
    for corner in ("tt_025C_1v80", "ss_100C_1v60"):
        script = _sta_script_text(tmp_path, f"sta_top__{corner}.tcl")
        assert _script_lines(script, "bus\\[1\\]") == [_BUS1_MIN]
        assert _script_lines(script, "d\\[0\\]") == [_D0_MAX]


@pytest.mark.parametrize("shape", ["single", "corners", "verilog"])
@pytest.mark.parametrize(
    "constraints",
    [
        _PLAIN,
        {
            **_PLAIN,
            "input_delay_ns": None,
            "output_delays": {},
            "output_load_pf": None,
            "output_loads": {},
        },
    ],
    ids=["omitted", "null-and-empty"],
)
def test_run_sta_without_io_constraints_echoes_every_field_unset(
    tmp_path, monkeypatch, shape, constraints
):
    setups = {
        "single": _setup_success_env,
        "corners": _setup_multi_corner_env,
        "verilog": _setup_verilog_success_env,
    }
    request_path = setups[shape](tmp_path, monkeypatch, constraints=constraints)
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert report["io_constraints"] == _UNSET
    assert list(report["io_constraints"]) == list(_KEYS)


def test_cli_json_carries_the_io_constraints_block(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_openroad_success(monkeypatch)

    assert main(["sta", request_path, "--format", "json"]) == 0

    out = json.loads(capsys.readouterr().out)
    assert out["io_constraints"] == _ECHO


def test_run_sta_echoes_a_derived_entry_in_the_request_form(tmp_path, monkeypatch):
    """Issue #10952: the echo names what the entry follows; the applied bounds
    are per corner, in ``derived_input_delays``."""
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_DERIVED)
    _stub_derived(monkeypatch)

    report = run_sta(request_path)

    assert report["io_constraints"]["input_delays"] == _DERIVED["input_delays"]
    assert report["derived_input_delays"]
