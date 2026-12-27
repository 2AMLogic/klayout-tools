"""Port-less (virtual) clocks for `klt sta` (issue #10192).

`constraints.virtual_clocks` declares a clock that no top-level port carries,
so an input launched by an external asynchronous domain can be given a real
launch clock (`input_delays[].clock`), the domain can sit in its own
`clock_groups` group, and the capture pin stops being an unconstrained
endpoint -- without cutting the port.

Covers the entry validation (every rejection shape, name collisions with
port and generated clocks), the Tcl emission in `def`/`verilog` mode and in
every `pdk.corners` session, byte-identity of a request without the field,
the `clock_targets` echo, per-corner virtual periods and the
`propagated_clock` interaction. The engine semantics of the launch are in
`test_post_route_sta_virtual_clock_engine.py`.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import _sta_clock_domains, post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sta_script_text,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_EXT = {"name": "ext", "period_ns": 83.333}
_VIRTUAL_CREATE = "create_clock -name ext -period 83.333"
_GROUPS = (
    "set_clock_groups -asynchronous -group [get_clocks {clk}] -group [get_clocks {ext}]"
)
_D_MIN = "set_input_delay -min 0.5 -clock ext [dict get $klt_ports_by_name d]"
_D_MAX = "set_input_delay -max 0.5 -clock ext [dict get $klt_ports_by_name d]"
_Q_MAX = "set_output_delay -max 0.2 -clock ext [dict get $klt_ports_by_name q]"
_PC = ("tt_025C_1v80", "ss_100C_1v60")
_NON_FINITE = (float("inf"), float("-inf"), float("nan"))


def _constraints(**overrides) -> dict:
    """The issue's own shape: a physical clock, one virtual clock in its own
    asynchronous group, one input launched by it and one output captured by
    it; every other port keeps the primary clock through the scalar defaults."""
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 10.0,
        "virtual_clocks": [dict(_EXT)],
        "clock_groups": [["clk"], ["ext"]],
        "input_delay_ns": 0.5,
        "output_delay_ns": 0.1,
        "input_delays": {"d": {"clock": "ext", "min_ns": 0.5, "max_ns": 0.5}},
        "output_delays": {"q": {"clock": "ext", "max_ns": 0.2}},
    }
    constraints.update(overrides)
    return constraints


def _declared(constraints: dict) -> set[str]:
    return _sta_clock_domains.declared_clock_names(
        "clk", post_route_sta._validate_clock_extras(constraints)
    )


# -- validation ------------------------------------------------------------- #


def test_virtual_clock_is_declared_in_extras():
    extras = post_route_sta._validate_clock_extras(_constraints())
    assert extras == {
        "clocks": [],
        "groups": [["clk"], ["ext"]],
        "virtual_clocks": [{"name": "ext", "period_ns": 83.333}],
    }


def test_virtual_clocks_omitted_and_empty_declare_none():
    assert post_route_sta._validate_clock_extras({"clock_port": "clk"}) is None
    assert (
        post_route_sta._validate_clock_extras(
            {"clock_port": "clk", "virtual_clocks": []}
        )
        is None
    )


@pytest.mark.parametrize(
    ("virtual_clocks", "message"),
    [
        ("ext", "must be an array"),
        ({"name": "ext"}, "must be an array"),
        ([{}], r"virtual_clocks\[0\]\.name must be"),
        (["ext"], r"virtual_clocks\[0\] must be"),
        (
            [_EXT | {"port": "clk"}],
            r"unknown key\(s\): port \(allowed: name, period_ns, duty_pct\)",
        ),
        (
            [{"name": "ext"}],
            r"virtual_clocks\[0\]\.period_ns must be a positive number",
        ),
        ([_EXT | {"period_ns": 0}], "greater than zero"),
        ([_EXT | {"period_ns": -1.0}], "greater than zero"),
        ([_EXT | {"period_ns": True}], "positive number"),
        ([_EXT | {"period_ns": "83.333"}], "positive number"),
        ([_EXT | {"period_ns": None}], "positive number"),
        ([{"period_ns": 83.333}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": ""}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": 5}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": None}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": " ext"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "ex t"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "ext\n"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "-ext"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a{b}"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a$b"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": 'a"b'}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a;b"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a*b"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a?b"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a\\b"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT | {"name": "a[b]"}], r"virtual_clocks\[0\]\.name must be"),
        ([_EXT, _EXT], r"virtual_clocks\[1\]\.name 'ext' is listed more than once"),
    ],
)
def test_virtual_clock_rejects(virtual_clocks, message):
    with pytest.raises(PostRouteStaError, match=message):
        post_route_sta._validate_clock_extras(
            {"clock_port": "clk", "virtual_clocks": virtual_clocks}
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"clock_port": "ext", "clock_period_ns": 2.0},
        {
            "clock_port": None,
            "clock_period_ns": None,
            "clocks": [
                {"port": "clk", "period_ns": 2.0},
                {"port": "ext", "period_ns": 4},
            ],
        },
    ],
)
def test_virtual_clock_name_may_not_collide_with_a_port_clock(overrides):
    # OpenSTA silently *redefines* a clock created again under an existing
    # name (verified live: the port clock lost its source and every register
    # turned unclocked), so the collision is refused as a request error.
    with pytest.raises(
        PostRouteStaError,
        match=r"virtual_clocks\[0\]\.name 'ext' is already a declared clock",
    ):
        post_route_sta._validate_clock_extras(
            {"virtual_clocks": [dict(_EXT)]} | overrides
        )


@pytest.mark.parametrize(
    ("overrides", "name"), [({}, "klt_gen_clk_0"), ({"name": "forwarded"}, "forwarded")]
)
def test_virtual_clock_name_may_not_collide_with_a_generated_clock(overrides, name):
    with pytest.raises(
        PostRouteStaError,
        match=rf"virtual_clocks\[0\]\.name '{name}' is already a declared clock",
    ):
        post_route_sta._validate_clock_extras(
            {
                "clock_port": "clk",
                "generated_clocks": [
                    {"source": "clk", "pin": "div_ff/Q", "divide_by": 2, **overrides}
                ],
                "virtual_clocks": [_EXT | {"name": name}],
            }
        )


def test_generated_clock_source_must_still_be_a_port_clock():
    """A generated clock traces its master through a linked pin, so a
    port-less clock cannot be its source: the existing request error stays."""
    with pytest.raises(
        PostRouteStaError,
        match=r"generated_clocks\[0\]\.source must name a declared clock port",
    ):
        post_route_sta._validate_clock_extras(
            {
                "clock_port": "clk",
                "virtual_clocks": [dict(_EXT)],
                "generated_clocks": [
                    {"source": "ext", "pin": "div_ff/Q", "divide_by": 2}
                ],
            }
        )


def test_delay_entries_and_groups_accept_the_virtual_clock():
    constraints = _constraints()
    inputs, outputs = post_route_sta._validate_port_delay_maps(
        constraints, "clk", _declared(constraints)
    )
    assert inputs == {"d": {"min_ns": 0.5, "max_ns": 0.5, "clock": "ext"}}
    assert outputs == {"q": {"max_ns": 0.2, "clock": "ext"}}
    assert post_route_sta._validate_clock_extras(constraints)["groups"] == [
        ["clk"],
        ["ext"],
    ]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("input_delays", {"d": {"clock": "virt", "max_ns": 0.5}}, "not a declared"),
        ("output_delays", {"q": {"clock": "virt", "max_ns": 0.5}}, "not a declared"),
        ("clock_groups", [["clk"], ["virt"]], "'virt', which is not a declared clock"),
    ],
)
def test_undeclared_reference_is_a_request_error(field, value, message):
    with pytest.raises(PostRouteStaError, match=message):
        constraints = _constraints(**{field: value})
        post_route_sta._validate_port_delay_maps(
            constraints, "clk", _declared(constraints)
        )


@pytest.mark.parametrize(
    ("groups", "message"),
    [
        ("clk ext", "must be a non-empty array"),
        ([], "must be a non-empty array"),
        ([["clk"], []], r"clock_groups\[1\] must be a non-empty array"),
        ([["clk", 1], ["ext"]], r"clock_groups\[0\] entries must be clock names"),
        ([["clk"]], "at least two groups"),
    ],
)
def test_clock_group_shape_errors_name_the_entry(groups, message):
    with pytest.raises(PostRouteStaError, match=message):
        post_route_sta._validate_clock_extras(_constraints(clock_groups=groups))


def test_clock_group_keeps_one_copy_of_a_repeated_name():
    extras = post_route_sta._validate_clock_extras(
        _constraints(clock_groups=[["clk", "clk"], ["ext", "ext"]])
    )
    assert extras["groups"] == [["clk"], ["ext"]]


def test_undeclared_reference_error_lists_the_virtual_clock():
    with pytest.raises(PostRouteStaError) as exc:
        post_route_sta._validate_port_delay_maps(
            _constraints(input_delays={"d": {"clock": "nope", "max_ns": 0.5}}),
            "clk",
            _declared(_constraints()),
        )
    assert "declared: clk, ext" in str(exc.value)


def test_run_sta_virtual_clock_errors_precede_engine(tmp_path, monkeypatch):
    """A bad declaration is a request error raised before any engine run."""
    calls: list = []
    monkeypatch.setattr(
        post_route_sta.subprocess, "run", lambda *a, **k: calls.append(a)
    )
    for constraints in (
        {
            "clock_port": "clk",
            "clock_period_ns": 2.0,
            "virtual_clocks": [_EXT | {"name": "clk"}],
        },
        _constraints(clock_groups=[["clk"], ["nope"]]),
        _constraints(input_delays={"d": {"clock": "nope", "max_ns": 0.5}}),
    ):
        with pytest.raises(PostRouteStaError):
            run_sta(_setup_success_env(tmp_path, monkeypatch, constraints=constraints))
    assert calls == []


@pytest.mark.parametrize("period", _NON_FINITE, ids=["Infinity", "-Infinity", "NaN"])
@pytest.mark.parametrize(
    ("as_map", "key"), [(False, ""), (True, rf"\['{_PC[0]}'\]")], ids=["scalar", "map"]
)
def test_run_sta_refuses_non_finite_virtual_period_before_openroad(
    tmp_path, monkeypatch, period, as_map, key
):
    """Issue #10237: a ``NaN``/``Infinity`` literal read from the request file
    is a request error naming the field (and, in a per-corner map, the corner
    key), raised before the engine's version probe or any run."""
    value = {_PC[0]: period, _PC[1]: 100.0} if as_map else period
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(virtual_clocks=[{"name": "ext", "period_ns": value}]),
    )

    def refuse_run(cmd, **kwargs):
        pytest.fail(f"OpenROAD was invoked before the period was refused: {cmd}")

    patch_openroad_run(monkeypatch, refuse_run)
    field = r"request\.constraints\.virtual_clocks\[0\]\.period_ns" + key
    with pytest.raises(PostRouteStaError, match=field + " must be a positive number"):
        run_sta(request_path)


# -- emission ---------------------------------------------------------------- #


def test_script_declares_virtual_clock_before_groups_and_delays(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_constraints())
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _sta_script_text(tmp_path).splitlines()

    assert _VIRTUAL_CREATE in lines
    assert "create_clock -name clk -period 10.0 [get_ports clk]" in lines
    assert sum(line.startswith("create_clock") for line in lines) == 2
    # The port clock first, the virtual clock next, then every consumer.
    port_clock = lines.index("create_clock -name clk -period 10.0 [get_ports clk]")
    virtual_clock = lines.index(_VIRTUAL_CREATE)
    assert port_clock < virtual_clock < lines.index(_GROUPS)
    assert virtual_clock < lines.index(_D_MIN) < lines.index(_D_MAX)
    assert virtual_clock < lines.index(_Q_MAX)
    # A virtual clock has no port object to look up.
    assert "[get_ports ext]" not in lines


def test_delays_use_the_named_clock_and_clk_stays_the_default(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_constraints())
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _sta_script_text(tmp_path).splitlines()

    assert _D_MIN in lines and _D_MAX in lines and _Q_MAX in lines
    # The scalar defaults keep the primary clock for every unmapped port.
    stripped = [line.strip() for line in lines]
    assert "set_input_delay 0.5 -clock clk $klt_input_default_ports" in stripped
    assert "set_output_delay 0.1 -clock clk $klt_output_default_ports" in stripped
    for line in lines:
        if "$klt_ports_by_name d]" in line or "$klt_ports_by_name q]" in line:
            assert "-clock ext" in line, line


def test_delays_reference_virtual_and_generated_clocks_together(tmp_path, monkeypatch):
    constraints = _constraints(
        generated_clocks=[
            {"source": "clk", "port": "clk_out", "divide_by": 1, "name": "forwarded"}
        ],
        output_delays={"q": {"clock": "forwarded", "max_ns": 0.2}},
    )
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=constraints)
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _sta_script_text(tmp_path).splitlines()
    assert lines.index(_VIRTUAL_CREATE) < lines.index(_GROUPS) < lines.index(_D_MIN)
    generated = next(
        i
        for i, line in enumerate(lines)
        if line.startswith("create_generated_clock -name forwarded ")
    )
    assert generated < lines.index(
        "set_output_delay -max 0.2 -clock forwarded [dict get $klt_ports_by_name q]"
    )


@pytest.mark.parametrize("mode", ["def", "verilog"])
def test_both_modes_emit_the_virtual_clock(tmp_path, monkeypatch, mode):
    setup = _setup_success_env if mode == "def" else _setup_verilog_success_env
    request_path = setup(tmp_path, monkeypatch, constraints=_constraints())
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    script = _sta_script_text(tmp_path)
    assert script.count(_VIRTUAL_CREATE) == 1
    assert _GROUPS in script and _D_MAX in script and _Q_MAX in script


def test_every_corner_session_emits_the_virtual_clock(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints()
    )
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    assert len(report["corners"]) == 2
    for corner in _PC:
        script = _sta_script_text(tmp_path, f"sta_top__{corner}.tcl")
        assert _VIRTUAL_CREATE in script and _GROUPS in script and _D_MAX in script


def test_propagated_clock_leaves_the_virtual_clock_ideal(tmp_path, monkeypatch):
    """OpenSTA warns `STA-0450 virtual clock ext can not be propagated`
    (verified live), so only the port clocks are marked. A bus-indexed and a
    dotted name render as literal Tcl in every position."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(
            propagated_clock=True,
            virtual_clocks=[_EXT, {"name": "ext_b[0]", "period_ns": 4.0}],
            clock_groups=[["clk"], ["ext", "ext_b[0]"]],
        ),
    )
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _sta_script_text(tmp_path).splitlines()
    assert [line for line in lines if line.startswith("set_propagated_clock")] == [
        "set_propagated_clock [get_clocks clk]"
    ]
    assert "create_clock -name ext_b\\[0\\] -period 4.0" in lines
    assert (
        "set_clock_groups -asynchronous -group [get_clocks {clk}] "
        "-group [get_clocks {ext ext_b[0]}]"
    ) in lines


def test_request_without_virtual_clocks_is_byte_identical(tmp_path, monkeypatch):
    """Omitted and ``[]`` generate the same Tcl; with one declared, its
    ``create_clock`` is the only line the field adds to the session."""
    scripts = []
    for virtual in (None, [], [_EXT]):
        constraints = _constraints(
            virtual_clocks=virtual,
            input_delays={"d": {"min_ns": 0.5, "max_ns": 0.5}},
            output_delays={"q": {"max_ns": 0.2}},
        )
        del constraints["clock_groups"]
        if virtual is None:
            del constraints["virtual_clocks"]
        request_path = _setup_success_env(
            tmp_path, monkeypatch, constraints=constraints
        )
        _stub_openroad_success(monkeypatch)
        report = run_sta(request_path)
        scripts.append(_sta_script_text(tmp_path))
        if virtual:
            assert report["clock_targets"]["virtual_clocks"] == [_EXT]
        else:
            assert "virtual_clocks" not in report["clock_targets"]
    assert scripts[0] == scripts[1]
    assert scripts[2].replace(_VIRTUAL_CREATE + "\n", "") == scripts[0]


def test_clock_targets_echoes_the_virtual_clocks(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_constraints())
    _stub_openroad_success(monkeypatch)
    report = run_sta(request_path)
    assert report["clock_targets"] == {
        "clocks": [{"port": "clk", "period_ns": 10.0}],
        "clock_groups": [["clk"], ["ext"]],
        "virtual_clocks": [{"name": "ext", "period_ns": 83.333}],
    }


def test_virtual_clock_period_map_is_resolved_per_corner(tmp_path, monkeypatch):
    periods = {_PC[0]: 83.333, _PC[1]: 100.0}
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(
            virtual_clocks=[{"name": "ext", "period_ns": periods}]
        ),
    )
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    for corner, period in zip(_PC, (83.333, 100.0), strict=True):
        script = _sta_script_text(tmp_path, f"sta_top__{corner}.tcl")
        assert f"create_clock -name ext -period {period}" in script
    assert report["clock_targets"]["virtual_clocks"] == [
        {"name": "ext", "period_ns": periods}
    ]
    assert [c["clock_targets"]["virtual_clocks"] for c in report["corners"]] == [
        [{"name": "ext", "period_ns": 83.333}],
        [{"name": "ext", "period_ns": 100.0}],
    ]


@pytest.mark.parametrize(
    ("period", "corners", "message"),
    [
        ({_PC[0]: 83.333, _PC[1]: 100.0}, None, "requires request.pdk.corners"),
        ({_PC[0]: 83.333}, list(_PC), "missing corner"),
        ({_PC[0]: 83.333, "ff": 1.0}, list(_PC), "unknown corner"),
    ],
)
def test_virtual_clock_period_map_mismatch_is_a_named_error(period, corners, message):
    where = r"request\.constraints\.virtual_clocks \(clock 'ext'\)\.period_ns"
    constraints = {
        "clock_port": "clk",
        "virtual_clocks": [{"name": "ext", "period_ns": period}],
    }
    extras = post_route_sta._validate_clock_extras(constraints)
    with pytest.raises(PostRouteStaError, match=where + ".*" + message):
        post_route_sta.check_period_maps(10.0, extras, "clk", corners)
