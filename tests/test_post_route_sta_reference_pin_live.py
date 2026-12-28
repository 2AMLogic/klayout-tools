"""``reference_pin`` on the real OpenROAD (issue #11037).

Times the issue's own ``buffered`` fixture (two flops behind a buffered clock
tree, ``tests/fixtures/sta_clock_propagation/captures.json``): the port slack
moves by the latency at the reference pin, by a different amount in each
corner, and a pin the engine would silently leave untimed is refused instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ENTRY = {"min_ns": 0.5, "max_ns": 0.5, "reference_pin": "ff1/CLK"}
_ECHO = "io_delay_reference_pins"


_FIXTURES = Path(__file__).parent / "fixtures" / "sta_clock_propagation"
_CAPTURES = json.loads((_FIXTURES / "captures.json").read_text(encoding="utf-8"))
_TWO_CLOCK = json.loads(
    (_FIXTURES / "two_clock_captures.json").read_text(encoding="utf-8")
)
_CORNERS = ("tt_025C_1v80", "ss_100C_1v60")


def _live(tmp_path, name, design, captures, constraints, corners=None):
    """One real-engine request on *design* (``corners``: one session per
    named corner)."""
    request = {
        "def": _write(tmp_path / f"{name}.def", captures["defs"][design]),
        "pdk": {
            "cell_library": "sky130_fd_sc_hd",
            **({"corners": list(corners)} if corners else {"corner": _CORNERS[0]}),
        },
        "constraints": constraints,
    }
    return run_sta(
        _write_request(tmp_path / f"{name}.json", request), pdk_variant="sky130A"
    )


def _buffered(**constraints) -> dict:
    return {
        "clock_port": "clk",
        "clock_period_ns": 2.0,
        "propagated_clock": True,
        "report_ports": ["d1", "q1"],
        **constraints,
    }


def _with(pin):
    """The issue's request: 0.5 ns on ``d1`` and ``q1``, referenced at *pin*
    (``None``: the unreferenced control)."""
    entry = {"min_ns": 0.5, "max_ns": 0.5}
    if pin is not None:
        entry["reference_pin"] = pin
    return {"input_delays": {"d1": entry}, "output_delays": {"q1": dict(entry)}}


def _shift(referenced, control, port, check) -> float:
    return (
        referenced["port_paths"][port][check]["slack_ns"]
        - control["port_paths"][port][check]["slack_ns"]
    )


@_LIVE_ONLY
def test_live_reference_pin_moves_the_port_slack_by_the_latency_at_the_pin(
    tmp_path,
):
    """The issue's table on the buffered tree. ``d1`` is captured by ``ff1``
    and ``q1`` is launched by it, so ``ff1/CLK`` is the register's own clock
    pin: the hold slack of ``d1`` and the setup slack of ``q1`` both move by
    exactly the latency there. A pin higher up the tree moves them by less,
    in tree order, and the clock source port moves them not at all."""
    runs = {
        pin: _live(
            tmp_path, f"live_{index}", "buffered", _CAPTURES, _buffered(**_with(pin))
        )
        for index, pin in enumerate((None, "ff1/CLK", "ff2/CLK", "b1/X", "clk"))
    }
    control = runs[None]
    shifts = {
        pin: (
            _shift(report, control, "d1", "hold"),
            _shift(report, control, "q1", "setup"),
        )
        for pin, report in runs.items()
        if pin is not None
    }
    for pin, (hold, setup) in shifts.items():
        # One latency reaches both boundary paths of a reference pin.
        assert hold == pytest.approx(setup, abs=2e-5), pin
    assert shifts["clk"] == pytest.approx((0.0, 0.0), abs=1e-6)
    assert 0 < shifts["b1/X"][0] < shifts["ff2/CLK"][0] < shifts["ff1/CLK"][0] > 0.2
    # Each session still times the same tree: the evidence is the control's.
    for report in runs.values():
        assert report["clock_mode"] == "propagated"
        assert report["clock_propagation"] == control["clock_propagation"]
    assert [(row["side"], row["reference_pin"]) for row in runs["ff1/CLK"][_ECHO]] == [
        ("input", "ff1/CLK"),
        ("output", "ff1/CLK"),
    ]


@_LIVE_ONLY
def test_live_reference_pin_follows_each_corner(tmp_path):
    """One multi-corner request: each corner's session applies its own clock
    arrival, so the same reference pin moves the port slack by the corner's
    own latency -- a larger one at the slow corner."""
    reports = {
        pin: _live(
            tmp_path,
            f"corners_{index}",
            "buffered",
            _CAPTURES,
            _buffered(**_with(pin)),
            corners=_CORNERS,
        )
        for index, pin in enumerate((None, "ff1/CLK"))
    }
    assert [entry["corner"] for entry in reports[None]["corners"]] == list(_CORNERS)
    shifts = {}
    for control, referenced in zip(
        reports[None]["corners"], reports["ff1/CLK"]["corners"], strict=True
    ):
        shift = _shift(referenced, control, "d1", "hold")
        # The latency is the tree's own: below the worst sink's (the other
        # edge's) and of its order, in every corner.
        worst = control["clock_propagation"]["max_network_latency_ns"]
        assert 0.5 * worst < shift < worst
        assert shift == pytest.approx(
            _shift(referenced, control, "q1", "setup"), abs=2e-5
        )
        shifts[control["corner"]] = shift
    assert shifts["ss_100C_1v60"] > shifts["tt_025C_1v80"] + 0.1


@_LIVE_ONLY
@pytest.mark.parametrize("pin", ["ff2/D", "d2"])
def test_live_reference_pin_the_engine_would_not_time_is_refused(tmp_path, pin):
    """``ff2/D`` (a data pin) and ``d2`` (a non-clock port) leave the port
    untimed in the engine, silently; here each is a request error."""
    with pytest.raises(
        PostRouteStaError, match=r"input_delays\['d1'\]\.reference_pin"
    ) as exc:
        _live(tmp_path, "refused", "buffered", _CAPTURES, _buffered(**_with(pin)))
    assert str(exc.value).startswith("I/O delay reference_pin constraint(s) rejected")


@_LIVE_ONLY
def test_live_forwarded_clock_output_port_is_a_reference_pin(tmp_path):
    """An output port on a clock-tree net carries the clock's arrival, the
    same as the register pin beside it on that net."""
    routed = _CAPTURES["defs"]["buffered"]
    for old, new in (
        ("PINS 6 ;", "PINS 7 ;\n    - clkout + NET c3 + DIRECTION OUTPUT ;"),
        ("- c3 ( ff1 CLK )", "- c3 ( PIN clkout ) ( ff1 CLK )"),
    ):
        assert old in routed
        routed = routed.replace(old, new)
    runs = {
        pin: _live(
            tmp_path,
            f"forwarded_{index}",
            "forwarded",
            {"defs": {"forwarded": routed}},
            _buffered(**_with(pin)),
        )
        for index, pin in enumerate(("ff1/CLK", "clkout"))
    }
    for port, check in (("d1", "hold"), ("q1", "setup")):
        assert _shift(runs["clkout"], runs["ff1/CLK"], port, check) == pytest.approx(
            0.0, abs=2e-5
        )


@_LIVE_ONLY
def test_live_data_port_sharing_a_generated_clock_name_is_refused(tmp_path):
    """The generated clock ``d2`` (at ``b2/X``) does not reach the input
    port ``d2``: naming the port would leave ``d1`` untimed, while a pin of
    the generated tree times it."""
    divided = {
        "generated_clocks": [
            {"name": "d2", "source": "clk", "pin": "b2/X", "divide_by": 2}
        ]
    }

    def run(name, pin):
        entry = {**_ENTRY, "clock": "d2", "reference_pin": pin}
        constraints = _buffered(**divided, input_delays={"d1": entry})
        return _live(tmp_path, name, "buffered", _CAPTURES, constraints)

    with pytest.raises(
        PostRouteStaError, match="'d2' is not on the network of clock 'd2'"
    ):
        run("namesake", "d2")
    paths = run("tree", "ff1/CLK")["port_paths"]["d1"]
    assert paths["setup"]["slack_ns"] is not None
    assert paths["hold"]["slack_ns"] is not None


@_LIVE_ONLY
def test_live_reference_pin_must_sit_on_the_entry_clocks_network(tmp_path):
    """The two-clock design: ``d1`` is captured by ``clk_a``, so a pin on
    ``clk_b``'s tree is refused for the default clock; an entry naming
    ``clk_b`` takes it and moves ``d2`` (captured by ``clk_b``) by that
    tree's latency."""
    base = {
        "clocks": [
            {"port": "clk_a", "period_ns": 7.0},
            {"port": "clk_b", "period_ns": 33.0},
        ],
        "clock_groups": [["clk_a"], ["clk_b"]],
        "propagated_clock": True,
        "report_ports": ["d2"],
    }
    with pytest.raises(
        PostRouteStaError, match="'ffb1/CLK' is not on the network of clock 'clk_a'"
    ):
        _live(
            tmp_path,
            "wrong_clock",
            "uneven",
            _TWO_CLOCK,
            {**base, "input_delays": {"d1": dict(_ENTRY, reference_pin="ffb1/CLK")}},
        )
    strobe = {"min_ns": 0.5, "max_ns": 0.5, "clock": "clk_b"}
    control = _live(
        tmp_path, "ctl", "uneven", _TWO_CLOCK, {**base, "input_delays": {"d2": strobe}}
    )
    referenced = _live(
        tmp_path,
        "strobe",
        "uneven",
        _TWO_CLOCK,
        {**base, "input_delays": {"d2": {**strobe, "reference_pin": "ffb2/CLK"}}},
    )
    assert referenced[_ECHO] == [
        {
            "side": "input",
            "port": "d2",
            "clock": "clk_b",
            "reference_pin": "ffb2/CLK",
            "object": "pin",
        }
    ]
    shift = _shift(referenced, control, "d2", "hold")
    assert shift == pytest.approx(-_shift(referenced, control, "d2", "setup"), abs=2e-5)
    assert (
        0
        < shift
        < control["clock_propagation"]["by_clock"]["clk_b"]["max_network_latency_ns"]
    )


def _with_output(port, net, sink):
    """The buffered DEF with one more top-level output, *port*, on *net*
    (*sink*: the net's first existing connection)."""
    routed = _CAPTURES["defs"]["buffered"]
    for old, new in (
        ("PINS 6 ;", f"PINS 7 ;\n    - {port} + NET {net} + DIRECTION OUTPUT ;"),
        (f"- {net} {sink}", f"- {net} ( PIN {port} ) {sink}"),
    ):
        assert old in routed
        routed = routed.replace(old, new)
    return {"defs": {"edited": routed}}


@_LIVE_ONLY
def test_live_name_spelling_both_a_port_and_a_pin_is_refused(tmp_path):
    """An output ``ff1/CLK`` on the data net ``q2``: the delay would take the
    port while the instance pin of that name is on the clock network."""
    captures = _with_output("ff1/CLK", "q2", "( PIN q2 )")
    with pytest.raises(
        PostRouteStaError, match="names both a top-level port and an instance pin"
    ):
        _live(tmp_path, "ambiguous", "edited", captures, _buffered(**_with("ff1/CLK")))


@_LIVE_ONLY
def test_live_port_with_a_slash_is_a_reference_pin_and_a_port(tmp_path):
    """A forwarded-clock port named ``fwd/test``: it times like the register
    pin beside it, and only ``get_ports`` in an SDC names it."""
    captures = _with_output("fwd/test", "c3", "( ff1 CLK )")
    (tmp_path / "c.sdc").write_text(
        "create_clock -name clk -period 2.0 [get_ports clk]\n"
        + "".join(
            f"set_{side}_delay 0.5 -clock clk -reference_pin "
            f"[{getter} fwd/test] [get_ports {port}]\n"
            for side, getter, port in (
                ("input", "get_ports", "d1"),
                ("output", "get_pins", "q1"),
            )
        ),
        encoding="utf-8",
    )
    request = {
        "def": _write(tmp_path / "s.def", captures["defs"]["edited"]),
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": _CORNERS[0]},
        "constraints": _buffered(**_with("fwd/test")),
        "sdc_check": {"path": "c.sdc"},
    }
    slashed = run_sta(
        _write_request(tmp_path / "s.json", request), pdk_variant="sky130A"
    )
    register = _live(tmp_path, "reg", "edited", captures, _buffered(**_with("ff1/CLK")))
    for port, check in (("d1", "hold"), ("q1", "setup")):
        assert _shift(slashed, register, port, check) == pytest.approx(0.0, abs=2e-5)
    assert {row["object"] for row in slashed[_ECHO]} == {"port"}
    assert {row["object"] for row in register[_ECHO]} == {"pin"}
    drift = slashed["sdc_drift"]
    assert drift["status"] == "drift"
    assert [row["line"] for row in drift["not_compared"]] == [3]


def _divided(target, name):
    field = "port" if target == "clkout" else "pin"
    return {
        "generated_clocks": [
            {"name": name, "source": "clk", field: target, "divide_by": 2}
        ]
    }


@_LIVE_ONLY
@pytest.mark.parametrize("target", ["clkout", "b2/X"])
def test_live_generated_clock_target_is_a_reference_pin_for_that_clock(
    tmp_path, target
):
    """The target carries the generated clock's arrival, whatever the clock
    is called, and not the master's."""
    captures = _with_output("clkout", "c3", "( ff1 CLK )")

    def run(label, name, clock):
        entry = {"min_ns": 0.5, "max_ns": 0.5, "reference_pin": target}
        if clock is not None:
            entry["clock"] = clock
        constraints = _buffered(
            **_divided(target, name),
            input_delays={"d1": entry},
            output_delays={"q1": dict(entry)},
        )
        return _live(tmp_path, label, "edited", captures, constraints)

    slacks = [
        [
            run(name, name, name)["port_paths"][port][check]["slack_ns"]
            for port, check in (("d1", "hold"), ("q1", "setup"))
        ]
        for name in ("clkout", "fwd")
    ]
    assert None not in slacks[0]
    assert slacks[0] == slacks[1]
    with pytest.raises(
        PostRouteStaError,
        match=f"'{target}' is not on the network of clock 'clk'",
    ):
        run("master", "fwd", None)


@_LIVE_ONLY
def test_live_derived_input_keeps_the_followed_outputs_reference_pin(tmp_path):
    """An ``after_port`` entry lifts the followed output's delay and applies it
    again after the clock network has been read: the output must still be
    timed from its reference pin, not the ideal edge."""
    outputs = _with("ff1/CLK")["output_delays"]
    derived = {"input_delays": {"d1": {"after_port": "q1", "delay_ns": 0.25}}}
    control, followed = (
        _live(
            tmp_path,
            f"followed_{index}",
            "buffered",
            _CAPTURES,
            _buffered(output_delays=outputs, **inputs),
        )
        for index, inputs in enumerate(({}, derived))
    )
    for check in ("setup", "hold"):
        assert _shift(followed, control, "q1", check) == pytest.approx(0.0, abs=1e-6)
    assert [row["port"] for row in followed["derived_input_delays"]] == ["d1"]
    assert followed[_ECHO] == control[_ECHO]
