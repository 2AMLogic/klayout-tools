"""Per-clock `clock_propagation` evidence on the pinned engine (issue #10480).

`tests/fixtures/sta_clock_propagation/two_clock_captures.json` is real
OpenROAD ``26Q3-1510-g6cb3f2b704`` output of `run_sta` def-mode sessions on
two designs with a buffered tree per clock, each timed once per order of
`constraints.clocks`: `two_flop` (one flop per clock; `clk_a` behind one
buffer, `clk_b` behind two) and `uneven` (the same trees with a second flop
on `clk_b`, so a count reported for the wrong clock shows). The sessions are
replayed offline here. The live tests re-run the `uneven` pair, and time
`two_flop` with a scalar `input_delay_ns` against its no-delay control
(issue #10494).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.sta_register_nets import (
    without_clock_port_check,
    without_group_report,
    without_register_net_lookup,
)
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.cli import sta_cmd
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_clock_capture,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CAPTURE = json.loads(
    (
        Path(__file__).parent
        / "fixtures"
        / "sta_clock_propagation"
        / "two_clock_captures.json"
    ).read_text(encoding="utf-8")
)
_ORDERS = ("a_then_b", "b_then_a")
_FIELDS = ("clock_sinks", "max_network_latency_ns", "clock_sinks_sample")
_INPUT_PLACEHOLDERS = ("<TLEF>", "<CLEF>", "<DEF>", "<LIB>")


def _constraints(order: str, **extra) -> dict:
    """The captured sessions' own constraints, clocks in *order*, plus any
    *extra* fields."""
    periods = _CAPTURE["clock_periods_ns"]
    return {
        "clocks": [
            {"port": port, "period_ns": periods[port]}
            for port in _CAPTURE["orders"][order]
        ],
        "clock_groups": _CAPTURE["clock_groups"],
        "propagated_clock": True,
        **extra,
    }


def _stub_capture(monkeypatch, design: str, order: str) -> list[str]:
    """Replay one captured session; returns the generated scripts."""
    scripts: list[str] = []
    captured = _CAPTURE["scenarios"][f"{design}__{order}"]

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_CAPTURE['engine_version']} \n")
        metrics_path, script_path = cmd[4], cmd[5]
        scripts.append(Path(script_path).read_text(encoding="utf-8"))
        Path(metrics_path).write_text(json.dumps(captured["metrics"]), encoding="utf-8")
        return fake_completed(returncode=0, stdout=captured["stdout"])

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


def _replay(tmp_path, monkeypatch, design: str, order: str) -> tuple[dict, list[str]]:
    """`(response, session Tcl lines)` of one replayed capture."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_constraints(order)
    )
    scripts = _stub_capture(monkeypatch, design, order)
    report = run_sta(request_path)
    (script,) = scripts
    return report, script.splitlines()


def _replay_both(tmp_path, monkeypatch, design: str) -> dict[str, dict]:
    """The `clock_propagation` block of *design* per order of the clocks."""
    blocks = {}
    for order in _ORDERS:
        report, _ = _replay(tmp_path / order, monkeypatch, design, order)
        assert report["clock_mode"] == "propagated"
        blocks[order] = report["clock_propagation"]
        # The replay parses to what the live run's response carried.
        captured = _CAPTURE["scenarios"][f"{design}__{order}"]
        assert blocks[order] == captured["clock_propagation"]
    return blocks


def _count_block_clocks(script: list[str]) -> dict[int, str]:
    """`{declaration index: clock queried}` of a session's sink-count blocks."""
    queried = {}
    for at, line in enumerate(script):
        for index in range(4):
            begin, _end = post_route_sta._propagation.sink_count_markers(index)
            if line == f'puts "{begin}"':
                queried[index] = script[at + 2].split("get_clocks ")[1].rstrip("]")
    return queried


def test_capture_used_the_shipped_tcl(tmp_path, monkeypatch):
    """Fixture drift guard: each captured session ran the Tcl this module
    emits today for the same request -- one sink-count block per port clock,
    in declaration order, after the latency dump."""
    assert _CAPTURE["engine_version"] == "26Q3-1510-g6cb3f2b704"
    for order in _ORDERS:
        _, script = _replay(tmp_path / order, monkeypatch, "two_flop", order)
        script = without_register_net_lookup(without_group_report(script))
        first, second = _CAPTURE["orders"][order]
        script = without_clock_port_check(script, [first, second])
        heads = [line.split(" ", 1)[0] for line in script[:4]]
        assert heads == ["read_lef", "read_lef", "read_def", "read_liberty"]
        normalized = [
            f"{head} {placeholder}"
            for head, placeholder in zip(heads, _INPUT_PLACEHOLDERS, strict=True)
        ]
        assert normalized + script[4:] == _CAPTURE["scripts"][order]
        assert _count_block_clocks(script) == {0: first, 1: second}
        latency_end = script.index(f'puts "{post_route_sta._CLOCK_LATENCY_END}"')
        primary_count = post_route_sta._clock_sink_count_lines(first)
        assert script[latency_end + 1 :][: len(primary_count)] == primary_count


def test_both_clocks_are_evidenced_in_either_order(tmp_path, monkeypatch):
    """The issue's check, on the two-clock, two-flop design: both clocks
    appear with a nonzero sink count and a latency, and reversing the
    request's list order changes what is reported for neither."""
    blocks = _replay_both(tmp_path, monkeypatch, "two_flop")

    forward, swapped = blocks["a_then_b"], blocks["b_then_a"]
    assert list(forward["by_clock"]) == ["clk_a", "clk_b"]
    assert list(swapped["by_clock"]) == ["clk_b", "clk_a"]
    assert swapped["by_clock"] == forward["by_clock"]
    for evidence in forward["by_clock"].values():
        assert evidence["clock_sinks"] >= 1
        assert evidence["max_network_latency_ns"] is not None
    # Only `clock` and the three original fields follow the primary clock.
    assert (forward["clock"], swapped["clock"]) == ("clk_a", "clk_b")
    for block in (forward, swapped):
        assert {key: block[key] for key in _FIELDS} == block["by_clock"][block["clock"]]
    # One buffer on clk_a, two on clk_b: each clock reports its own tree.
    latency = {
        name: evidence["max_network_latency_ns"]
        for name, evidence in forward["by_clock"].items()
    }
    assert latency["clk_b"] > latency["clk_a"] > 0
    assert forward["by_clock"]["clk_a"]["clock_sinks_sample"] == ["ffa/CLK"]
    assert forward["by_clock"]["clk_b"]["clock_sinks_sample"] == ["ffb/CLK"]


def test_sink_counts_follow_the_clock_not_its_position(tmp_path, monkeypatch):
    """`clk_a` drives one flop and `clk_b` two: the engine's count for a
    non-primary clock is that clock's own, whichever index its query ran
    under."""
    blocks = _replay_both(tmp_path, monkeypatch, "uneven")

    for block in blocks.values():
        counts = {
            name: evidence["clock_sinks"]
            for name, evidence in block["by_clock"].items()
        }
        assert counts == {"clk_a": 1, "clk_b": 2}
    assert blocks["a_then_b"]["clock_sinks"] == 1
    assert blocks["b_then_a"]["clock_sinks"] == 2
    assert blocks["a_then_b"]["by_clock"] == blocks["b_then_a"]["by_clock"]


def test_every_corner_entry_carries_by_clock(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints("a_then_b")
    )
    _stub_capture(monkeypatch, "uneven", "a_then_b")

    report = run_sta(request_path)

    captured = _CAPTURE["scenarios"]["uneven__a_then_b"]["clock_propagation"]
    assert [entry["clock_propagation"] for entry in report["corners"]] == [captured] * 2
    ports = [clock["port"] for clock in report["clock_targets"]["clocks"]]
    assert list(captured["by_clock"]) == ports


def test_text_output_names_each_clock_of_a_multi_clock_request(
    tmp_path, monkeypatch, capsys
):
    report, _ = _replay(tmp_path, monkeypatch, "uneven", "a_then_b")

    sta_cmd._print_text(report)

    lines = capsys.readouterr().out.splitlines()
    at = lines.index(
        "clock_propagation[clk_a]: sinks=1 max_network_latency_ns=0.102638"
    )
    assert lines[at + 1 : at + 4] == [
        "  sinks (sample): ffa/CLK",
        "clock_propagation[clk_b]: sinks=2 max_network_latency_ns=0.224572",
        "  sinks (sample): ffb1/CLK",
    ]
    assert not any(line.startswith("clock_propagation:") for line in lines)


def test_text_output_of_a_single_clock_request_is_unchanged(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(propagated_clock=True),
    )
    _stub_openroad_clock_capture(monkeypatch, {None: "propagated_buffered"})

    sta_cmd._print_text(run_sta(request_path))

    lines = capsys.readouterr().out.splitlines()
    at = lines.index("clock_propagation: sinks=2 max_network_latency_ns=0.34271")
    assert lines[at + 1] == "  sinks (sample): ff2/CLK, ff1/CLK"
    assert not any(line.startswith("clock_propagation[") for line in lines)


def _run_live(tmp_path, design: str, order: str, **extra) -> dict:
    """The response of one real-engine session on *design*."""
    request = {
        "def": _write(tmp_path / f"{design}.def", _CAPTURE["defs"][design]),
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _constraints(order, **extra),
    }
    report = run_sta(
        _write_request(tmp_path / f"{order}.json", request), pdk_variant="sky130A"
    )
    assert report["clock_mode"] == "propagated"
    return report


@_LIVE_ONLY
def test_live_engine_reports_each_clock_in_either_order(tmp_path):
    """Engine integration: the `uneven` design timed once per clock order on
    the real engine -- each clock keeps its own sink count and its own
    tree's latency, whichever of them is the primary."""
    forward, swapped = (
        _run_live(tmp_path, "uneven", order)["clock_propagation"] for order in _ORDERS
    )

    assert (forward["clock"], swapped["clock"]) == ("clk_a", "clk_b")
    assert swapped["by_clock"] == forward["by_clock"]
    assert forward["by_clock"]["clk_a"]["clock_sinks"] == 1
    assert forward["by_clock"]["clk_b"]["clock_sinks"] == 2
    assert (
        forward["by_clock"]["clk_b"]["max_network_latency_ns"]
        > forward["by_clock"]["clk_a"]["max_network_latency_ns"]
        > 0
    )


@_LIVE_ONLY
@pytest.mark.parametrize("order", _ORDERS)
@pytest.mark.parametrize(
    "maps",
    [{}, {"input_delays": {"d1": {"min_ns": 0.0, "max_ns": 0.0}}}],
    ids=["scalar-only", "input-map"],
)
def test_live_engine_scalar_input_delay_keeps_each_clock_evidence(
    tmp_path, order, maps
):
    """Issue #10494: the scalar default is not an arrival on the other clock's
    port, so neither clock's evidence nor the power estimate moves from the
    control that sets no input delay."""
    control = _run_live(tmp_path, "two_flop", order)
    delayed = _run_live(tmp_path, "two_flop", order, input_delay_ns=0.0, **maps)

    evidence = delayed["clock_propagation"]
    assert evidence == control["clock_propagation"]
    first = _CAPTURE["orders"][order][0]
    assert evidence["clock"] == first
    assert {key: evidence[key] for key in _FIELDS} == evidence["by_clock"][first]
    for clock, sink in (("clk_a", "ffa/CLK"), ("clk_b", "ffb/CLK")):
        assert evidence["by_clock"][clock]["clock_sinks"] == 1
        assert evidence["by_clock"][clock]["clock_sinks_sample"] == [sink]
    assert delayed["estimated_power_mw"] == control["estimated_power_mw"]


@_LIVE_ONLY
@pytest.mark.parametrize("order", _ORDERS)
def test_live_engine_uncertainty_derates_each_clock_domain(tmp_path, order):
    """Issue #10934: the requested uncertainty reaches the secondary clock's
    domain as well as the primary's, whichever clock is primary -- each
    input's worst setup and hold path end loses exactly that uncertainty."""
    maps = {
        "input_delays": {
            "d1": {"min_ns": 0.5, "max_ns": 0.5, "clock": "clk_a"},
            "d2": {"min_ns": 0.5, "max_ns": 0.5, "clock": "clk_b"},
        },
        "report_ports": ["d1", "d2"],
    }
    control = _run_live(tmp_path, "two_flop", order, **maps)
    derated = _run_live(tmp_path, "two_flop", order, clock_uncertainty_ns=0.3, **maps)

    assert derated["clock_uncertainty"] == {
        "applied": True,
        "setup_ns": 0.3,
        "hold_ns": 0.3,
        "clocks": list(_CAPTURE["orders"][order]),
    }
    for port, endpoint in (("d1", "ffa/D"), ("d2", "ffb/D")):
        for side in ("setup", "hold"):
            path = derated["port_paths"][port][side]
            assert (path["status"], path["endpoint"]) == ("ok", endpoint)
            assert path["slack_ns"] == pytest.approx(
                control["port_paths"][port][side]["slack_ns"] - 0.3, abs=1e-4
            )
