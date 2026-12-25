"""A block that forwards its clock (issue #10193): a generated clock on a
top-level port, a caller-supplied generated-clock name, I/O delays timed
against a generated clock, and how constraint completeness treats the port
that carries one.

`tests/fixtures/sta_generated_clocks/forwarded_openroad_26Q3-1510.json`
(loaded here, replayed in `test_sta_forwarded_clock_capture.py`) is
real OpenROAD `26Q3-1510-g6cb3f2b704` stdout (sky130A via ciel,
sky130_fd_sc_hd tt_025C_1v80) from `run_sta` sessions on the `forwarded`
design: `clk_out` is wired to `clk`, `ff` launches `q` from `clk`, `fb` is
captured by `fb_ff`, and `u` is an ordinary output left without a delay as
the control. `forwarded.def` is the same design with a delay cell in the
forward path (`fwd_buf`) and another in the register clock path (`ff_buf`),
so propagated clocks have an insertion delay to carry. A session's `probe`
lines are the engine's own `report_checks` / clock reports, filtered to the
path-identity, clock, latency and slack rows.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_generated_clocks as generated
from klayout_tools import post_route_sta as sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sta_script_text,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURE = Path(__file__).parent / "fixtures" / "sta_generated_clocks"
_CAPTURE = json.loads(
    (_FIXTURE / "forwarded_openroad_26Q3-1510.json").read_text(encoding="utf-8")
)
_SESSIONS = {session["name"]: session for session in _CAPTURE["sessions"]}
_FORWARD = {"source": "clk", "port": "clk_out", "divide_by": 1}
_PIN = {"source": "clk", "pin": "div_ff/Q", "divide_by": 2}


_BASE = {"clock_port": "clk", "clock_period_ns": 10}


def _extras(entries, **constraints):
    return sta._validate_clock_extras(
        {**_BASE, **constraints, "generated_clocks": entries}
    )


def _constraints(name):
    return json.loads(json.dumps(_SESSIONS[name]["constraints"]))


def _replay(monkeypatch, name: str) -> list[str]:
    """Stand in for `openroad` with the captured session's own output."""
    session = _SESSIONS[name]
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_CAPTURE['engine_version']} \n")
        assert cmd[0] == "openroad"
        scripts.append(Path(cmd[5]).read_text(encoding="utf-8"))
        with open(cmd[4], "w", encoding="utf-8") as handle:
            json.dump(session["metrics"], handle)
        return fake_completed(
            stdout=session["stdout"],
            returncode=session["returncode"],
            stderr=session["stderr"],
        )

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


# -- validation ------------------------------------------------------------- #


def test_port_target_divide_by_one_and_name_are_accepted():
    assert generated.validate({"generated_clocks": [_FORWARD]}, {"clk"}) == [
        {
            "index": 0,
            "name": "klt_gen_clk_0",
            "source": "clk",
            "port": "clk_out",
            "divide_by": 1,
        }
    ]
    named = generated.validate(
        {"generated_clocks": [_FORWARD | {"name": "fwd"}]}, {"clk"}
    )[0]
    assert named["name"] == "fwd" and named["port"] == "clk_out"
    assert (
        generated.validate({"generated_clocks": [_PIN | {"divide_by": 1}]}, {"clk"})[0][
            "divide_by"
        ]
        == 1
    )


def test_divide_by_must_still_be_a_positive_integer():
    with pytest.raises(
        PostRouteStaError, match=r"\[0\].divide_by must be an integer >= 1"
    ):
        _extras([_FORWARD | {"divide_by": 0}])


@pytest.mark.parametrize(
    ("entry", "diagnostic"),
    [
        ({"source": "clk", "divide_by": 1}, "exactly one of pin or port"),
        (_FORWARD | {"pin": "buf/X"}, "exactly one of pin or port"),
        (
            _FORWARD | {"port": ""},
            r"\[0\].port must name a single literal top-level port",
        ),
        (_FORWARD | {"port": "clk_out "}, "top-level port"),
        (_FORWARD | {"port": "clk*"}, "top-level port"),
        (_FORWARD | {"port": "clk[abc]"}, "top-level port"),
        (_FORWARD | {"port": "-quiet"}, "top-level port"),
        (_FORWARD | {"port": None}, "top-level port"),
    ],
)
def test_invalid_port_target_names_its_declaration(entry, diagnostic):
    with pytest.raises(PostRouteStaError, match=rf"generated_clocks.*{diagnostic}"):
        _extras([entry])


@pytest.mark.parametrize(
    "name",
    [
        "",
        "fwd clk",
        "clk[0]",
        "a*",
        "a?",
        "{a}",
        "a;b",
        "$a",
        "a\\b",
        '"a"',
        "-x",
        5,
        True,
        None,
    ],
)
def test_invalid_name_is_rejected(name):
    with pytest.raises(
        PostRouteStaError,
        match=r"generated_clocks\[0\].name must be a literal clock name",
    ):
        _extras([_FORWARD | {"name": name}])


def test_name_may_not_be_a_declared_clock_or_another_generated_name():
    with pytest.raises(
        PostRouteStaError, match=r"\[0\]: generated name 'clk' is a declared"
    ):
        _extras([_FORWARD | {"name": "clk"}])
    with pytest.raises(
        PostRouteStaError, match=r"\[0\]: generated name 'aux' is a declared"
    ):
        sta._validate_clock_extras(
            {
                "clocks": [
                    {"port": "clk", "period_ns": 10},
                    {"port": "aux", "period_ns": 12},
                ],
                "generated_clocks": [_FORWARD | {"name": "aux"}],
            }
        )
    with pytest.raises(
        PostRouteStaError,
        match=(
            r"\[1\]: generated name 'fwd' is already the name of "
            r"generated_clocks\[0\]"
        ),
    ):
        _extras([_FORWARD | {"name": "fwd"}, _PIN | {"name": "fwd"}])
    # An explicit name may not take another entry's default indexed name.
    with pytest.raises(
        PostRouteStaError,
        match=(
            r"\[1\]: generated name 'klt_gen_clk_1' is already the name of "
            r"generated_clocks\[0\]"
        ),
    ):
        _extras([_FORWARD | {"name": "klt_gen_clk_1"}, _PIN])


def test_duplicate_port_target_names_the_later_declaration():
    with pytest.raises(PostRouteStaError, match=r"\[1\].port 'clk_out' is duplicated"):
        _extras([_FORWARD, _FORWARD | {"name": "again", "divide_by": 2}])


def test_edges_and_source_latency_still_work_on_a_port_target():
    entry = _FORWARD | {"edges": [1, 2, 3], "source_latency_ns": 0.4}
    del entry["divide_by"]
    row = _extras([entry])["generated_clocks"][0]
    assert row == {
        "index": 0,
        "name": "klt_gen_clk_0",
        "source": "clk",
        "port": "clk_out",
        "edges": [1, 2, 3],
        "source_latency_ns": 0.4,
    }


def test_port_target_is_rejected_where_only_linked_pins_are_supported():
    """`klt place-and-route` keeps its grammar: a generated clock there is a
    CTS root at a linked pin."""
    with pytest.raises(
        PostRouteStaError, match=r"\[0\].port is accepted by klt sta only"
    ):
        generated.validate(
            {"generated_clocks": [_FORWARD]}, {"clk"}, port_targets=False
        )
    assert generated.validate({"generated_clocks": [_PIN]}, {"clk"}, port_targets=False)


# -- emission --------------------------------------------------------------- #


def test_port_targets_are_resolved_with_get_ports():
    script = "\n".join(
        sta._extra_clock_lines(
            _extras(
                [
                    _FORWARD,
                    {"source": "clk", "port": "c[1]", "divide_by": 1, "name": "fwd_b"},
                ]
            )
        )
    )
    assert "set klt_gen_source_0 [get_ports -quiet [list clk]]" in script
    assert "set klt_gen_port_0 [get_ports -quiet [list clk_out]]" in script
    assert (
        "create_generated_clock -name klt_gen_clk_0 -source $klt_gen_source_0 "
        "-divide_by 1 $klt_gen_port_0"
    ) in script
    assert r"set klt_gen_port_1 [get_ports -quiet [list c\[1\]]]" in script
    assert (
        "create_generated_clock -name fwd_b -source $klt_gen_source_1 "
        "-divide_by 1 $klt_gen_port_1"
    ) in script
    assert "get_pins" not in script


@pytest.mark.parametrize("matches", ["", "one two"])
def test_missing_or_ambiguous_port_stops_the_session(matches):
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("tclsh unavailable")
    prelude = [
        "proc get_ports {flag query} {",
        f'    if {{[lindex $query 0] eq "clk_out"}} {{return {{{matches}}}}}',
        "    return clk",
        "}",
        "proc create_generated_clock {args} {puts CREATED}",
    ]
    lines = generated.constraint_lines(
        _extras([_FORWARD])["generated_clocks"],
        sta._PORT_CHECK_BEGIN,
        sta._PORT_CHECK_END,
        sta._PORT_CHECK_EXIT_CODE,
    )
    result = subprocess.run(
        [tcl], input="\n".join(prelude + lines), text=True, capture_output=True
    )
    assert result.returncode == sta._PORT_CHECK_EXIT_CODE
    assert "CREATED" not in result.stdout
    errors = sta._parse_port_check_errors(result.stdout)
    assert generated.link_error(errors) == (
        f"constraints.generated_clocks[0].port: clk_out matches "
        f"{len(matches.split())} linked ports"
    )


def test_delay_entries_select_a_generated_clock_by_index_or_by_name(
    tmp_path, monkeypatch
):
    """Three generated clocks: the default indexed name, a caller-supplied
    name, and a later default. Each I/O delay names its clock and the emitted
    Tcl carries exactly that ``-clock``; the clock-less entry keeps the
    primary."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 10,
            "generated_clocks": [
                _FORWARD,
                {"source": "clk", "port": "clk_fwd", "divide_by": 2, "name": "fwd"},
                {"source": "clk", "pin": "buf/X", "divide_by": 2},
            ],
            "input_delay_ns": 0.3,
            "input_delays": {"fb": {"clock": "klt_gen_clk_0", "max_ns": 1.0}},
            "output_delays": {
                "q": {"clock": "fwd", "min_ns": 0.2, "max_ns": 2.0},
                "r": {"clock": "klt_gen_clk_2", "max_ns": 0.5},
                "s": {"max_ns": 0.4},
            },
        },
    )
    _replay(monkeypatch, "def-ideal")
    run_sta(request_path)
    lines = _sta_script_text(tmp_path).splitlines()
    delays = [
        line.strip()
        for line in lines
        if line.lstrip().startswith(("set_input_delay", "set_output_delay"))
    ]
    assert [line for line in delays if "klt_ports_by_name" in line] == [
        "set_input_delay -max 1.0 -clock klt_gen_clk_0 "
        "[dict get $klt_ports_by_name fb]",
        "set_output_delay -min 0.2 -clock fwd [dict get $klt_ports_by_name q]",
        "set_output_delay -max 2.0 -clock fwd [dict get $klt_ports_by_name q]",
        "set_output_delay -max 0.5 -clock klt_gen_clk_2 "
        "[dict get $klt_ports_by_name r]",
        "set_output_delay -max 0.4 -clock clk [dict get $klt_ports_by_name s]",
    ]
    assert "set_input_delay 0.3 -clock clk $klt_input_default_ports" in delays
    assert (
        "create_generated_clock -name fwd -source $klt_gen_source_1 "
        "-divide_by 2 $klt_gen_port_1" in lines
    )


def test_unknown_reference_is_a_request_error_naming_the_declared_clocks(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 10,
            "generated_clocks": [_FORWARD | {"name": "fwd"}],
            "output_delays": {"q": {"clock": "klt_gen_clk_0", "max_ns": 0.5}},
        },
    )
    calls: list = []
    monkeypatch.setattr(sta.subprocess, "run", lambda *a, **k: calls.append(a))
    with pytest.raises(
        PostRouteStaError,
        match=r"output_delays\['q'\].clock names 'klt_gen_clk_0', which is not a "
        "declared clock \\(declared: clk, fwd\\)",
    ):
        run_sta(request_path)
    assert calls == []


@pytest.mark.parametrize("setup", [_setup_success_env, _setup_verilog_success_env])
def test_every_session_carries_the_declaration_and_the_filter(
    tmp_path, monkeypatch, setup
):
    overrides = (
        {"verilog": "forwarded.v", "hdl_toplevel": "forwarded"}
        if setup is _setup_verilog_success_env
        else {}
    )
    shutil.copy(_FIXTURE / "forwarded.v", tmp_path / "forwarded.v")
    request_path = setup(
        tmp_path, monkeypatch, constraints=_constraints("forwarded"), **overrides
    )
    _replay(monkeypatch, "forwarded")
    assert run_sta(request_path)["status"] == "ok"
    script = _sta_script_text(
        tmp_path, "sta_forwarded.tcl" if overrides else "sta_top.tcl"
    )
    assert "set klt_gen_port_0 [get_ports -quiet [list clk_out]]" in script
    assert (
        "create_generated_clock -name klt_gen_clk_0 -source $klt_gen_source_0 "
        "-divide_by 1 $klt_gen_port_0" in script
    )
    assert (
        "set_output_delay -max 2.0 -clock klt_gen_clk_0 [dict get $klt_ports_by_name q]"
        in script
    )
    assert (
        "set_input_delay -min 0.5 -clock klt_gen_clk_0 [dict get $klt_ports_by_name fb]"
        in script
    )
    assert "set klt_cc_clock_ports [list clk_out]" in script


def test_every_corner_session_excludes_its_clock_port(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints("forwarded")
    )
    _replay(monkeypatch, "forwarded")
    report = run_sta(request_path)
    assert [corner["corner"] for corner in report["corners"]] == [
        "tt_025C_1v80",
        "ss_100C_1v60",
    ]
    for corner in report["corners"]:
        assert corner["constraint_completeness"]["unconstrained_endpoints"] == {
            "status": "ok",
            "count": 1,
            "sample": ["u"],
            "truncated": False,
            "reason": None,
            "clock_ports": ["clk_out"],
        }
        assert corner["generated_clocks"][0]["name"] == "klt_gen_clk_0"
        script = _sta_script_text(tmp_path, f"sta_top__{corner['corner']}.tcl")
        assert "set klt_cc_clock_ports [list clk_out]" in script
