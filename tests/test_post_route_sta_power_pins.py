"""``klt sta`` per-pin switching activity, ``constraints.power_activity_pins``
(issue #9590).

The field is a list of ``{pins, activity?, duty?}`` entries, an alternative to
the global ``constraints.power_activity`` pair: each entry becomes one
``set_power_activity -pins`` before ``report_power_metric``. The two fields are
mutually exclusive because OpenSTA ignores every ``-pins`` activity once a
``-global`` pair is set (measured on openroad 26Q3-1510, in either order).
These tests pin the request validation, the emitted Tcl (position,
byte-identical when omitted, the in-session pin check), the ``power_basis``
response and, behind the live-engine gate, the real OpenSTA behavior the
design rests on: a name ``-pins`` cannot resolve -- including a top-level port
-- is only a ``STA-0363`` warning, so ``klt sta`` verifies each pin itself and
rejects the request rather than report a power figure that silently lacks the
override.

They live in their own module because ``tests/test_post_route_sta.py`` sits at
its file-size ratchet ceiling.
"""

from __future__ import annotations

from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _power_activity, post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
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

_SCRIPT_KWARGS: dict[str, Any] = {
    "tech_lef": "/pdk/tech.lef",
    "cell_lef": "/pdk/cells.lef",
    "liberty_path": "/pdk/lib.lib",
    "clock_port": "clk",
    "clock_period_ns": 2.5,
}

_ENTRIES = [
    {"pins": ["u1/Y", "u2/Y"], "activity": 2.0},
    {"pins": ["u3/Y"], "duty": 0.25},
]


def _pins(*entries: Any) -> dict[str, Any]:
    return {"power_activity_pins": list(entries)}


def _validate(constraints: dict[str, Any]) -> dict[str, Any] | None:
    return post_route_sta._validate_power_activity(constraints)


# -- request validation ------------------------------------------------------#


@pytest.mark.parametrize(
    ("constraints", "expected"),
    [
        ({}, None),
        ({"power_activity_pins": None}, None),
        (
            _pins({"pins": ["u1/Y"], "activity": 0.5}),
            {"pins": [{"pins": ["u1/Y"], "activity": 0.5}]},
        ),
        (
            _pins({"pins": ["u1/Y", "u2/Y"], "duty": 1}),
            {"pins": [{"pins": ["u1/Y", "u2/Y"], "duty": 1.0}]},
        ),
        (
            _pins(
                {"pins": ["a/Y"], "activity": 0, "duty": 0},
                {"pins": ["b/Y"], "activity": 3},
            ),
            {
                "pins": [
                    {"pins": ["a/Y"], "activity": 0.0, "duty": 0.0},
                    {"pins": ["b/Y"], "activity": 3.0},
                ]
            },
        ),
        (
            # A null pair is "omitted", so it does not conflict with the pins.
            {"power_activity": None, **_pins({"pins": ["a/Y"], "duty": 0})},
            {"pins": [{"pins": ["a/Y"], "duty": 0.0}]},
        ),
    ],
)
def test_validate_power_activity_pins_accepts(constraints, expected):
    assert _validate(constraints) == expected


@pytest.mark.parametrize(
    "pair", [{"activity": 0.1}, {"duty": 0.5}, {"activity": 0.1, "duty": 0.5}]
)
def test_global_pair_and_pins_are_mutually_exclusive(pair):
    """The engine ignores ``-pins`` activity once ``-global`` is set, so the
    combination is a request error rather than a number that silently lacks
    the overrides."""
    constraints = {"power_activity": pair, **_pins({"pins": ["a/Y"], "duty": 0})}
    with pytest.raises(PostRouteStaError, match="mutually exclusive") as excinfo:
        _validate(constraints)
    assert "power_activity_pins" in str(excinfo.value)


@pytest.mark.parametrize(
    ("value", "match"),
    [
        ([], r"power_activity_pins must be a non-empty list"),
        ("u1/Y", r"power_activity_pins must be a non-empty list"),
        ({"pins": ["u1/Y"], "activity": 1}, r"power_activity_pins must be a non-empty"),
        ([1], r"power_activity_pins\[0\] must be an object"),
        (["u1/Y"], r"power_activity_pins\[0\] must be an object"),
        ([{"activity": 0.1}], r"power_activity_pins\[0\]\.pins is required"),
        (
            [{"pins": ["u1/Y"]}],
            r"\[0\] must give at least one of 'activity' and 'duty'",
        ),
        (
            [{"pins": ["u1/Y"], "activity": 1, "density": 2}],
            r"\[0\] has unknown key\(s\): density",
        ),
        ([{"pins": [], "activity": 1}], r"\[0\]\.pins must be a non-empty list"),
        ([{"pins": "u1/Y", "activity": 1}], r"\[0\]\.pins must be a non-empty list"),
        ([{"pins": [""], "activity": 1}], "non-empty pin-name strings"),
        ([{"pins": [" u1/Y"], "activity": 1}], "non-empty pin-name strings"),
        ([{"pins": [1], "activity": 1}], "non-empty pin-name strings"),
        ([{"pins": [None], "activity": 1}], "non-empty pin-name strings"),
        ([{"pins": ["u1\nY"], "activity": 1}], "control character"),
        (
            [{"pins": ["u1/Y"], "activity": True}],
            r"\[0\]\.activity must be a finite number",
        ),
        (
            [{"pins": ["u1/Y"], "activity": float("nan")}],
            r"\[0\]\.activity must be a finite number",
        ),
        (
            [{"pins": ["u1/Y"], "activity": float("inf")}],
            r"\[0\]\.activity must be a finite number",
        ),
        ([{"pins": ["u1/Y"], "activity": -0.1}], r"\[0\]\.activity must be >= 0"),
        ([{"pins": ["u1/Y"], "duty": 1.5}], r"\[0\]\.duty must be in \[0, 1\]"),
        ([{"pins": ["u1/Y"], "duty": "0.5"}], r"\[0\]\.duty must be a finite number"),
        (
            [{"pins": ["a/Y"], "activity": 1}, {"pins": ["b/Y"], "duty": 2}],
            r"power_activity_pins\[1\]\.duty must be in \[0, 1\]",
        ),
        (
            [{"pins": ["a/Y", "a/Y"], "activity": 1}],
            r"must not repeat a pin \('a/Y'\)",
        ),
        (
            [{"pins": ["a/Y"], "activity": 1}, {"pins": ["a/Y"], "duty": 1}],
            r"must not repeat a pin \('a/Y'\)",
        ),
    ],
)
def test_validate_power_activity_pins_rejects(value, match):
    with pytest.raises(PostRouteStaError, match=match):
        _validate({"power_activity_pins": value})


def test_global_pair_is_validated_before_the_pins():
    with pytest.raises(PostRouteStaError, match="power_activity.duty"):
        _validate({"power_activity": {"duty": 2}, **_pins({"pins": ["a/Y"]})})


def test_run_sta_pin_validation_runs_before_engine(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(
            **_pins({"pins": ["u1/Y"], "activity": -1})
        ),
    )
    calls: list = []
    monkeypatch.setattr(
        post_route_sta.subprocess, "run", lambda *a, **k: calls.append(a)
    )
    with pytest.raises(PostRouteStaError, match=r"power_activity_pins\[0\]\.activity"):
        run_sta(request_path)
    assert calls == []


def test_place_and_route_global_validator_is_unchanged():
    """``klt place-and-route`` keeps the global-only validator: it neither
    reads nor returns ``power_activity_pins``."""
    constraints = {"power_activity": {"activity": 0.1}, **_pins({"pins": ["a/Y"]})}
    assert _power_activity.validate_power_activity(constraints) == {"activity": 0.1}
    assert _power_activity.validate_power_activity(_pins({"pins": ["a/Y"]})) is None


# -- generated Tcl -----------------------------------------------------------#


def _def_lines(**overrides: Any) -> list[str]:
    return post_route_sta._sta_script_lines(
        def_path="/d/top.def", **_SCRIPT_KWARGS, **overrides
    )


def _netlist_lines(**overrides: Any) -> list[str]:
    return post_route_sta._sta_netlist_script_lines(
        verilog_path="/d/top.v", hdl_toplevel="top", **_SCRIPT_KWARGS, **overrides
    )


@pytest.mark.parametrize("build", [_def_lines, _netlist_lines])
def test_pin_overrides_precede_report_power_metric(build):
    baseline = build()
    lines = build(power_activity={"pins": _ENTRIES})

    pin_cmds = [
        i for i, x in enumerate(lines) if x.startswith("set_power_activity -pins")
    ]
    check_at = lines.index("set klt_power_pins [dict create]")
    assert len(pin_cmds) == 2
    assert check_at < pin_cmds[0] < pin_cmds[1] < lines.index("report_power_metric")
    assert lines[pin_cmds[0]] == (
        "set_power_activity -pins "
        "[list [dict get $klt_power_pins u1/Y] [dict get $klt_power_pins u2/Y]] "
        "-activity 2.0"
    )
    assert lines[pin_cmds[1]] == (
        "set_power_activity -pins [list [dict get $klt_power_pins u3/Y]] -duty 0.25"
    )
    # No global pair is emitted: the engine would ignore the pin activity.
    assert not any("-global" in line for line in lines)
    # Cutting the check plus the overrides leaves the request-free script.
    assert lines[:check_at] + lines[pin_cmds[-1] + 1 :] == baseline


@pytest.mark.parametrize("build", [_def_lines, _netlist_lines])
def test_omitted_pins_leave_the_script_byte_identical(build):
    baseline = build()
    assert build(power_activity=None) == baseline
    with_global = build(power_activity={"activity": 0.1})
    assert build(power_activity={"activity": 0.1, "pins": None}) == with_global
    assert not any("klt_power" in line for line in with_global)


def test_pin_check_stops_the_session_with_a_bracketed_error():
    lines = _power_activity.power_activity_lines({"pins": _ENTRIES})
    check = next(x for x in lines if "KLT-POWER-PINS" in x)
    # Brackets are escaped so Tcl prints them instead of substituting a command.
    assert check.lstrip().startswith('puts stderr "\\[ERROR KLT-POWER-PINS\\] ')
    assert lines[lines.index(check) + 1].strip() == "exit 1"
    assert "foreach klt_power_name [list u1/Y u2/Y u3/Y] {" in lines
    # Pins are resolved by exact full name, never accepted as a re-parsed
    # glob pattern (issue #9601: bounded lookup first, exact dict behind it;
    # test_post_route_sta_power_pins_lookup.py runs the Tcl).
    text = "\n".join(lines)
    assert "get_full_name [lindex $klt_power_hits 0]] eq $klt_power_name" in text
    assert "dict exists $klt_power_all $klt_power_name" in text


def test_special_characters_are_tcl_quoted_in_pin_names():
    lines = _power_activity.power_activity_lines(
        {"pins": [{"pins": ["u 1/Y", "u$2/Y"], "activity": 1.0}]}
    )
    assert "foreach klt_power_name [list u\\ 1/Y u\\$2/Y] {" in lines
    assert lines[-1] == (
        "set_power_activity -pins "
        "[list [dict get $klt_power_pins u\\ 1/Y] [dict get $klt_power_pins u\\$2/Y]] "
        "-activity 1.0"
    )


# -- power_basis -------------------------------------------------------------#


def test_power_basis_block_without_pins_is_unchanged():
    expected = {
        "activity_source": "engine_default",
        "activity": None,
        "duty": None,
        "parasitics": "estimate_only",
    }
    assert _power_activity.power_basis_block(None, False) == expected
    assert _power_activity.power_basis_block({"duty": 0.5}, True) == {
        **expected,
        "activity_source": "global",
        "duty": 0.5,
        "parasitics": "spef_annotated",
    }


def test_power_basis_block_reports_pin_overrides():
    pins_only = _power_activity.power_basis_block({"pins": _ENTRIES}, False)
    assert pins_only == {
        "activity_source": "pins",
        "activity": None,
        "duty": None,
        "parasitics": "estimate_only",
        "pin_overrides": {"count": 3, "pins": ["u1/Y", "u2/Y", "u3/Y"]},
    }
    with_spef = _power_activity.power_basis_block({"pins": _ENTRIES}, True)
    assert with_spef["parasitics"] == "spef_annotated"


# -- stubbed engine ----------------------------------------------------------#


def test_run_sta_reports_pin_overrides_and_emits_them(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(power_activity_pins=_ENTRIES),
    )
    scripts = _stub_openroad_clock_capture(monkeypatch, {None: "propagated_buffered"})
    report = run_sta(request_path)
    assert report["power_basis"] == {
        "activity_source": "pins",
        "activity": None,
        "duty": None,
        "parasitics": "estimate_only",
        "pin_overrides": {"count": 3, "pins": ["u1/Y", "u2/Y", "u3/Y"]},
    }
    assert scripts[0].count("set_power_activity -pins") == 2
    assert "-global" not in scripts[0]
    assert scripts[0].index("set_power_activity -pins") < (
        scripts[0].index("report_power_metric")
    )


def test_run_sta_without_pins_has_no_pin_overrides(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(power_activity={"activity": 0.2}),
    )
    scripts = _stub_openroad_clock_capture(monkeypatch, {None: "propagated_buffered"})
    report = run_sta(request_path)
    assert report["power_basis"]["activity_source"] == "global"
    assert "pin_overrides" not in report["power_basis"]
    assert "klt_power" not in scripts[0]
    assert "set_power_activity -pins" not in scripts[0]


def test_run_sta_pin_overrides_in_every_corner(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(power_activity_pins=_ENTRIES),
    )
    scripts = _stub_openroad_clock_capture(
        monkeypatch,
        {None: "propagated_buffered", "ss_100C_1v60": "propagated_buffered"},
    )
    report = run_sta(request_path)
    assert len(scripts) == 2
    assert all(s.count("set_power_activity -pins") == 2 for s in scripts)
    for entry in report["corners"]:
        assert entry["power_basis"]["activity_source"] == "pins"
        assert entry["power_basis"]["pin_overrides"]["pins"] == [
            "u1/Y",
            "u2/Y",
            "u3/Y",
        ]


def test_run_sta_surfaces_the_unresolved_pin_error(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_propagated_constraints(power_activity_pins=_ENTRIES[:1]),
    )
    message = (
        "[ERROR KLT-POWER-PINS] constraints.power_activity_pins: no instance "
        "pin named exactly u2/Y in the design"
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef\n")
        return fake_completed(returncode=1, stderr=message + "\n")

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PostRouteStaError, match=r"\[ERROR KLT-POWER-PINS\].*u2/Y"):
        run_sta(request_path)


# -- live engine -------------------------------------------------------------#

#: Two independent register branches fed by ``a`` and ``b``: switching
#: activity on one branch's inverter output moves the total, and the other
#: branch is the quiet group the busy group is compared against.
_POWER_NETLIST = """\
module top (clk, a, b, q_a, q_b);
  input clk, a, b;
  output q_a, q_b;
  wire na, nb;
  sky130_fd_sc_hd__inv_4 inv_a (.A(a), .Y(na));
  sky130_fd_sc_hd__inv_4 inv_b (.A(b), .Y(nb));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(na), .Q(q_a));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(clk), .D(nb), .Q(q_b));
endmodule
"""

_BUSY = {"pins": ["inv_a/Y"], "activity": 2.0, "duty": 0.5}
_QUIET = {"pins": ["inv_b/Y"], "activity": 0.001, "duty": 0.5}


def _live_report(tmp_path, name: str, **constraints: Any) -> dict[str, Any]:
    case_dir = tmp_path / name
    case_dir.mkdir()
    _write(case_dir / "top.v", _POWER_NETLIST)
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _propagated_constraints(**constraints),
    }
    request_path = _write_request(case_dir / "request.json", request)
    return run_sta(request_path, pdk_variant="sky130A")


@_LIVE_ONLY
def test_live_engine_pin_groups_move_power_in_the_expected_direction(tmp_path):
    """Two pin groups with very different activity change
    ``estimated_power_mw`` relative to the run without overrides (the engine
    default), in the direction the activity implies: a busy group raises it,
    a quiet group lowers it, and both together land between the two
    single-group runs."""
    base = _live_report(tmp_path, "base")
    busy = _live_report(tmp_path, "busy", power_activity_pins=[_BUSY])
    quiet = _live_report(tmp_path, "quiet", power_activity_pins=[_QUIET])
    both = _live_report(tmp_path, "both", power_activity_pins=[_BUSY, _QUIET])

    power = {
        name: report["estimated_power_mw"]
        for name, report in {
            "base": base,
            "busy": busy,
            "quiet": quiet,
            "both": both,
        }.items()
    }
    assert all(value is not None for value in power.values()), power
    assert power["quiet"] < power["base"] < power["both"] < power["busy"], power
    assert "pin_overrides" not in base["power_basis"]
    assert both["power_basis"]["activity_source"] == "pins"
    assert both["power_basis"]["pin_overrides"] == {
        "count": 2,
        "pins": ["inv_a/Y", "inv_b/Y"],
    }


@_LIVE_ONLY
def test_live_engine_rejects_ports_and_unknown_pins(tmp_path):
    """OpenSTA's ``-pins`` rejects a top-level port and merely warns about an
    unknown name (``STA-0363``); ``klt sta`` turns both into a request error
    naming every unresolved name instead of dropping the override."""
    with pytest.raises(PostRouteStaError) as excinfo:
        _live_report(
            tmp_path,
            "bad",
            power_activity_pins=[
                {"pins": ["inv_a/Y", "a", "nope/Y", "inv_*/Y"], "activity": 1.0}
            ],
        )
    message = str(excinfo.value)
    assert "KLT-POWER-PINS" in message
    assert "a, nope/Y, inv_*/Y" in message
    assert "inv_a/Y" not in message.split("no instance pin named exactly")[1]
