"""The engine-session blocks and the response echo of ``reference_pin``
(issue #11037).

A ``klt sta`` session that names a reference pin resolves it to an object
before any delay line and checks it against the entry clock's network after
the last one (see :mod:`klayout_tools._sta_reference_pin`). These tests
stand in for the engine and feed both blocks' rows back: a rejected pin is a
request error naming the entry, an empty pair of blocks passes, and the
response's ``io_delay_reference_pins`` echo lists the entries that used a
pin, hoisted on a multi-corner response.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_reference_pin as reference_pin
from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _STA_METRICS,
    _setup_multi_corner_env,
    _setup_success_env,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PROPAGATED = {"clock_port": "clk", "clock_period_ns": 2.0, "propagated_clock": True}
_ENTRY = {"min_ns": 0.5, "max_ns": 0.5, "reference_pin": "ff1/CLK"}
_ECHO = reference_pin.ECHO_KEY


# -- session errors --------------------------------------------------------- #


def _stub_blocks(monkeypatch, *, resolve=(), check=(), returncode=0):
    """Stand in for the engine: both reference-pin blocks with the given
    rows, an empty port check and the violation markers, ``returncode`` as
    a rejecting session would exit with."""

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1510-g6cb3f2b704 \n")
        Path(cmd[4]).write_text(json.dumps(_STA_METRICS), encoding="utf-8")
        stdout = "\n".join(
            [
                post_route_sta._PORT_CHECK_BEGIN,
                post_route_sta._PORT_CHECK_END,
                reference_pin._RESOLVE_BEGIN,
                *("REF\t" + "\t".join(row) for row in resolve),
                reference_pin._RESOLVE_END,
                reference_pin._CHECK_BEGIN,
                *("REF\t" + "\t".join(row) for row in check),
                reference_pin._CHECK_END,
                post_route_sta._SETUP_VIOLATIONS_BEGIN,
                post_route_sta._SETUP_VIOLATIONS_END,
            ]
        )
        return fake_completed(returncode=returncode, stdout=stdout)

    patch_openroad_run(monkeypatch, fake_run)


def _run(tmp_path, monkeypatch, **constraints):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints={**_PROPAGATED, **constraints}
    )
    return run_sta(request_path)


def test_empty_blocks_pass_and_the_echo_lists_each_entry(tmp_path, monkeypatch):
    _stub_blocks(monkeypatch)
    report = _run(
        tmp_path,
        monkeypatch,
        input_delays={"d1": _ENTRY, "d2": {"max_ns": 0.5}},
        output_delays={"q1": {"max_ns": 0.5, "reference_pin": "b1/X"}},
    )
    assert report[_ECHO] == [
        {"side": "input", "port": "d1", "clock": "clk", "reference_pin": "ff1/CLK"},
        {"side": "output", "port": "q1", "clock": "clk", "reference_pin": "b1/X"},
    ]


def test_io_constraints_echoes_reference_pin_beside_the_bounds(tmp_path, monkeypatch):
    """The ``io_constraints`` echo (issue #11279) repeats each entry as given,
    so a ``reference_pin`` stays beside the bounds whose timing it shifts."""
    _stub_blocks(monkeypatch)
    inputs = {"d1": _ENTRY, "d2": {"max_ns": 0.5}}
    outputs = {"q1": {"max_ns": 0.5, "reference_pin": "b1/X"}}
    report = _run(tmp_path, monkeypatch, input_delays=inputs, output_delays=outputs)
    assert report["io_constraints"]["input_delays"] == inputs
    assert report["io_constraints"]["output_delays"] == outputs


def test_unresolved_pin_stops_the_session_naming_each_entry(tmp_path, monkeypatch):
    _stub_blocks(
        monkeypatch,
        resolve=[("input", "d1", "nope/X"), ("output", "q1", "nope/X")],
        returncode=reference_pin._CHECK_EXIT_CODE,
    )
    with pytest.raises(PostRouteStaError) as exc:
        _run(
            tmp_path,
            monkeypatch,
            input_delays={"d1": dict(_ENTRY, reference_pin="nope/X")},
            output_delays={"q1": {"max_ns": 0.5, "reference_pin": "nope/X"}},
        )
    message = str(exc.value)
    assert message.startswith("I/O delay reference_pin constraint(s) rejected: ")
    assert (
        "request.constraints.input_delays['d1'].reference_pin 'nope/X': no pin or "
        "top-level port with exactly this name in the design"
    ) in message
    assert "request.constraints.output_delays['q1'].reference_pin 'nope/X'" in message


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (
            ("input", "d1", "clk", "ff2/D", "off_network", ""),
            "request.constraints.input_delays['d1'].reference_pin 'ff2/D' is not on "
            "the network of clock 'clk' -- OpenSTA would leave the port untimed "
            "without a warning; name a register clock pin, a clock-tree pin or the "
            "clock's own source port",
        ),
        (
            ("input", "d1", "clk", "d2", "port_not_source", ""),
            "request.constraints.input_delays['d1'].reference_pin 'd2' is a top-level "
            "port, but not the source port of clock 'clk' -- only the clock's own "
            "source port may be named (it adds no latency)",
        ),
        (
            ("input", "d1", "gclk", "b2/X", "clock_source", ""),
            "request.constraints.input_delays['d1'].reference_pin 'b2/X' is the "
            "target pin of a generated clock -- OpenSTA times no arrival of clock "
            "'gclk' there; name a pin further down the tree",
        ),
        (
            ("output", "q1", "clk", "ff1/CLK", "check_failed", "no such command"),
            "request.constraints.output_delays['q1'].reference_pin 'ff1/CLK' could "
            "not be verified in the engine session: no such command",
        ),
    ],
)
def test_rejected_reference_pin_is_a_request_error(
    tmp_path, monkeypatch, row, expected
):
    _stub_blocks(monkeypatch, check=[row], returncode=reference_pin._CHECK_EXIT_CODE)
    with pytest.raises(PostRouteStaError) as exc:
        _run(
            tmp_path,
            monkeypatch,
            input_delays={"d1": _ENTRY},
            output_delays={"q1": {"max_ns": 0.5, "reference_pin": "ff1/CLK"}},
        )
    # The engine invocation the diagnostics wrapper appends is not the message.
    assert str(exc.value).startswith(
        "I/O delay reference_pin constraint(s) rejected: " + expected
    )


def test_check_rows_name_the_entry_clock_and_pin():
    stdout = (
        f"{reference_pin._CHECK_BEGIN}\n"
        "REF\toutput\tq1\tdqs\tclk\tport_not_source\t\n"
        "REF\tinput\td[0]\tclk\tff2/D\toff_network\t\n"
        "noise without tabs\n"
        f"{reference_pin._CHECK_END}\n"
    )
    assert reference_pin.error_message(stdout) == (
        "request.constraints.output_delays['q1'].reference_pin 'clk' is a top-level "
        "port, but not the source port of clock 'dqs' -- only the clock's own source "
        "port may be named (it adds no latency); "
        "request.constraints.input_delays['d[0]'].reference_pin 'ff2/D' is not on the "
        "network of clock 'clk' -- OpenSTA would leave the port untimed without a "
        "warning; name a register clock pin, a clock-tree pin or the clock's own "
        "source port"
    )
    assert reference_pin.error_message("no block") is None
    assert (
        reference_pin.error_message(
            f"{reference_pin._RESOLVE_BEGIN}\n{reference_pin._RESOLVE_END}\n"
        )
        is None
    )


def test_an_unknown_problem_code_still_reports_the_detail():
    stdout = (
        f"{reference_pin._CHECK_BEGIN}\nREF\tinput\td1\tclk\tu/A\tweird\twhy\n"
        f"{reference_pin._CHECK_END}\n"
    )
    assert "'u/A' was rejected: why" in reference_pin.error_message(stdout)


def test_resolve_rows_are_reported_before_check_rows():
    stdout = (
        f"{reference_pin._RESOLVE_BEGIN}\nREF\tinput\td1\tnope/X\n"
        f"{reference_pin._RESOLVE_END}\n"
        f"{reference_pin._CHECK_BEGIN}\nREF\tinput\td1\tclk\tu/A\toff_network\t\n"
        f"{reference_pin._CHECK_END}\n"
    )
    message = reference_pin.error_message(stdout)
    assert message.index("'nope/X': no pin") < message.index("'u/A' is not on")


def test_multi_corner_response_hoists_the_echo(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints={**_PROPAGATED, "input_delays": {"d1": _ENTRY}},
    )
    _stub_blocks(monkeypatch)
    report = run_sta(request_path)
    assert [entry["corner"] for entry in report["corners"]] == [
        "tt_025C_1v80",
        "ss_100C_1v60",
    ]
    assert report[_ECHO] == [
        {"side": "input", "port": "d1", "clock": "clk", "reference_pin": "ff1/CLK"}
    ]
    assert all(_ECHO not in entry for entry in report["corners"])


def test_empty_blocks_raise_nothing():
    reference_pin.check_errors("")
    reference_pin.check_errors(
        f"{reference_pin._CHECK_BEGIN}\n{reference_pin._CHECK_END}\n"
    )
