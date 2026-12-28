"""The endpoint-selected ``klt sta`` timing exceptions (issue #11551), the
offline halves: the ``path_delays`` and ``false_paths`` validators, their
session blocks (resolution, the applied commands, the path-delay measurement
and the false-path connectivity probe) and where the blocks sit in a session.
The resolution Tcl executed under a real ``tclsh``, the request errors and
the response records live in ``test_sta_exceptions_tcl.py``; the
``run_sta`` integration (stubbed engine) and the pinned-engine regressions
in ``test_sta_exceptions_run.py`` and ``test_sta_exceptions_live.py``."""

from __future__ import annotations

import re

import pytest

from klayout_tools import _sta_exceptions as exceptions
from klayout_tools._sta_exceptions import (
    PD_BEGIN,
    PD_END,
    false_path_lines,
    insert_exception_lines,
    path_delay_lines,
    validate_false_paths,
    validate_path_delays,
)
from klayout_tools._sta_multicycle import (
    MCP_BEGIN,
    multicycle_lines,
    validate_multicycle_paths,
)
from klayout_tools.post_route_sta import PostRouteStaError

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DELAY = {"from": "p*", "to": "p_s*", "max": 3}
_CUT = {"from_port": "rst_n", "to": "ff_b*"}


def _delays(*entries: dict) -> list[dict] | None:
    return validate_path_delays({"path_delays": list(entries)})


def _cuts(*entries: dict) -> list[dict] | None:
    return validate_false_paths({"false_paths": list(entries)})


# -- validation ------------------------------------------------------------- #


def test_omitted_null_and_empty_are_none():
    for validate, key in (
        (validate_path_delays, "path_delays"),
        (validate_false_paths, "false_paths"),
    ):
        assert validate({}) is None
        assert validate({key: None}) is None
        assert validate({key: []}) is None


def test_path_delay_entry_normalizes_bounds_and_flag():
    (entry,) = _delays(_DELAY)
    assert entry == {
        "index": 0,
        "from": "p*",
        "through": None,
        "to": "p_s*",
        "max": 3.0,
        "min": None,
        "ignore_clock_latency": False,
    }
    (entry,) = _delays(
        {
            "from_port": "async_in",
            "from_edge": "fall",
            "to": "ff_cap",
            "to_edge": "rise",
            "through": "u_inv/Y",
            "max": 2.25,
            "min": 0.1,
            "ignore_clock_latency": True,
        }
    )
    assert entry == {
        "index": 0,
        "from_port": "async_in",
        "from_edge": "fall",
        "through": "u_inv/Y",
        "to": "ff_cap",
        "to_edge": "rise",
        "max": 2.25,
        "min": 0.1,
        "ignore_clock_latency": True,
    }


@pytest.mark.parametrize(
    "bound", [None, True, "3", [], {}, float("nan"), float("inf"), -0.5]
)
def test_max_must_be_a_finite_non_negative_number(bound):
    entry = {**_DELAY, "max": bound}
    with pytest.raises(
        PostRouteStaError,
        match=r"constraints\.path_delays\[0\]\.max must be a finite non-negative "
        "number of nanoseconds",
    ):
        _delays(entry)


@pytest.mark.parametrize("bound", [True, "3", [], {}, float("nan"), float("inf"), -0.5])
def test_min_must_be_a_finite_non_negative_number(bound):
    entry = {**_DELAY, "min": bound}
    with pytest.raises(
        PostRouteStaError,
        match=r"constraints\.path_delays\[0\]\.min must be a finite non-negative "
        "number of nanoseconds",
    ):
        _delays(entry)


def test_max_is_required_and_min_is_optional():
    with pytest.raises(
        PostRouteStaError, match=r"constraints\.path_delays\[0\]\.max must be"
    ):
        _delays({"from": "p0", "to": "p_s0", "min": 0.2})
    assert _delays({"from": "p0", "to": "p_s0", "max": 0})[0]["max"] == 0.0


def test_min_null_means_omitted():
    (entry,) = _delays({**_DELAY, "min": None})
    assert entry["min"] is None


@pytest.mark.parametrize("flag", [1, 0, "true", "false", None, []])
def test_ignore_clock_latency_must_be_a_boolean(flag):
    with pytest.raises(
        PostRouteStaError,
        match=re.escape(
            "constraints.path_delays[0].ignore_clock_latency must be a boolean "
            f"(got {flag!r})"
        ),
    ):
        _delays({**_DELAY, "ignore_clock_latency": flag})


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({**_DELAY, "setup": 2}, "unknown key(s): setup"),
        ({**_DELAY, "setup": 2, "hold": 1}, "unknown key(s): hold, setup"),
        ({"from": "p0", "to": "p_s0"}, "[1].max must be"),
        ({"from": "p0", "max": 3}, "[1].to must be a non-empty"),
        (
            {"from_port": "a_in", "from": "ff_a", "to": "ff_b", "max": 3},
            "[1] must not give both from and from_port",
        ),
        (
            {"from": "p0", "to": "p_s0", "max": 3, "from_edge": "later"},
            "[1].from_edge must be 'rise' or 'fall'",
        ),
        ({"from": "p 0", "to": "p_s0", "max": 3}, "[1].from is a malformed selector"),
    ],
)
def test_path_delay_entry_errors_name_the_entry_and_key(entry, message):
    with pytest.raises(PostRouteStaError, match=re.escape(message)) as excinfo:
        _delays(_DELAY, entry)
    assert "constraints.path_delays[1]" in str(excinfo.value)


def test_path_delays_field_must_be_a_list_of_objects():
    with pytest.raises(
        PostRouteStaError, match="constraints.path_delays must be a list of objects"
    ):
        validate_path_delays({"path_delays": {"from": "p0"}})
    with pytest.raises(
        PostRouteStaError, match=r"constraints\.path_delays\[0\] must be an object"
    ):
        validate_path_delays({"path_delays": ["p0"]})


def test_false_paths_take_the_shared_selector_keys_alone():
    (entry,) = _cuts(_CUT)
    assert entry == {
        "index": 0,
        "from_port": "rst_n",
        "through": None,
        "to": "ff_b*",
    }
    (entry,) = _cuts(
        {"from": "ff_a", "to": "ff_b", "to_edge": "fall", "through": "u_inv/Y"}
    )
    assert entry == {
        "index": 0,
        "from": "ff_a",
        "through": "u_inv/Y",
        "to": "ff_b",
        "to_edge": "fall",
    }
    with pytest.raises(PostRouteStaError, match=re.escape("unknown key(s): max")):
        _cuts({**_CUT, "max": 3})
    with pytest.raises(
        PostRouteStaError, match=re.escape("unknown key(s): edge, port")
    ):
        _cuts({"port": "rst_n", "edge": "rise", "to": "ff_b"})
    with pytest.raises(
        PostRouteStaError, match=r"constraints\.false_paths\[0\]\.to must be"
    ):
        _cuts({"from_port": "rst_n"})
    with pytest.raises(
        PostRouteStaError, match="constraints.false_paths must be a list"
    ):
        validate_false_paths({"false_paths": "rst_n"})


# -- the session blocks ----------------------------------------------------- #


def test_path_delay_block_applies_then_measures_the_same_selection():
    lines = path_delay_lines(
        _delays(
            {"from": "p0", "to": "p_s0", "through": "u_inv/Y", "max": 3, "min": 0.2},
            _DELAY,
        )
    )
    text = "\n".join(lines)
    # the legacy (#6921) resolver shape: no port or edge key in either entry
    assert "proc klt_pd_end_objs {klt_sel} {" in lines
    assert "            if {[get_cells -of_objects $klt_p] ni $klt_regs} { " in text
    assert (
        "foreach {klt_i klt_from klt_thr klt_to} "
        "[list 0 p0 u_inv/Y p_s0 1 p* {} p_s*] {" in lines
    )
    assert 'error "to matched_nothing"' in text
    assert "klt_kind" not in text
    # entry 0 bounds both sides; entry 1 only the max side, both without the flag
    assert (
        "set_max_delay 3.0 -from $klt_pd_from(0) -through $klt_pd_thr(0) "
        "-to $klt_pd_to(0)" in lines
    )
    assert (
        "set_min_delay 0.2 -from $klt_pd_from(0) -through $klt_pd_thr(0) "
        "-to $klt_pd_to(0)" in lines
    )
    assert "set_max_delay 3.0 -from $klt_pd_from(1) -to $klt_pd_to(1)" in lines
    assert text.count("set_min_delay") == 1
    assert "-ignore_clock_latency" not in text
    # the measurement follows the applied bounds over the identical selection
    begin = lines.index(f'puts "{PD_BEGIN}"')
    assert (
        lines.index(
            "set_min_delay 0.2 -from $klt_pd_from(0) -through $klt_pd_thr(0) "
            "-to $klt_pd_to(0)"
        )
        < begin
    )
    assert lines[-1] == f'puts "{PD_END}"'
    for index in (0, 1):
        for side in ("max", "min"):
            assert (
                f"    foreach klt_pe [find_timing_paths -from $klt_pd_from({index}) "
                + ("-through $klt_pd_thr(0) " if index == 0 else "")
                + f"-to $klt_pd_to({index}) -path_delay {side} "
                "-group_path_count 100000 -endpoint_path_count 1] {" in lines
            )
    assert (
        'puts "PD\\t0\\tmax\\t[expr {[$klt_pe slack] * 1e9}]\\t'
        '[get_full_name [get_property $klt_pe endpoint]]"' in text
    )
    assert 'puts "PDERR\\t1\\tmin\\t[string map' in text


def test_path_delay_block_qualified_form_and_latency_flag():
    lines = path_delay_lines(
        _delays(
            {
                "from_port": "async_in",
                "from_edge": "fall",
                "to": "ff_cap",
                "to_edge": "rise",
                "max": 2.5,
                "ignore_clock_latency": True,
            }
        )
    )
    text = "\n".join(lines)
    assert "proc klt_pd_end_objs {klt_sel {klt_kind cells}} {" in lines
    assert (
        "foreach {klt_i klt_from klt_fkind klt_fkey klt_fopt klt_thr klt_to klt_tkind "
        "klt_tkey klt_topt} [list 0 async_in port from_port -fall_from {} ff_cap "
        "cells to -rise_to] {" in lines
    )
    assert "get_ports -quiet $klt_sel" in text
    assert (
        "set_max_delay 2.5 -ignore_clock_latency -fall_from $klt_pd_from(0) "
        "-rise_to $klt_pd_to(0)" in lines
    )
    assert (
        "find_timing_paths -fall_from $klt_pd_from(0) -rise_to $klt_pd_to(0) "
        "-path_delay max" in text
    )


def test_false_path_block_probes_then_cuts_the_same_selection():
    lines = false_path_lines(_cuts({"from": "ff_a", "to": "ff_b"}))
    text = "\n".join(lines)
    assert "proc klt_fp_end_objs {klt_sel} {" in lines
    assert "foreach {klt_i klt_from klt_thr klt_to} [list 0 ff_a {} ff_b] {" in lines
    assert (
        "        set klt_args [list -from $klt_fp_from($klt_i) -to $klt_fp_to($klt_i)]"
        in lines
    )
    assert (
        "            set klt_paths [find_timing_paths {*}$klt_args -path_delay "
        "$klt_side -group_path_count 1 -endpoint_path_count 1]" in lines
    )
    assert '            error "no timed path connects the selection"' in lines
    # the cut is applied only after every entry resolved and probed
    assert lines[-1] == "set_false_path -from $klt_fp_from(0) -to $klt_fp_to(0)"
    assert lines.index("    } klt_fp_msg]} {") < lines.index(
        f'puts "{exceptions.FALSE_PATHS_FIELD.begin}"'
    )
    assert text.count("set_false_path") == 1
    assert f'puts "{exceptions.FALSE_PATHS_FIELD.begin}"' in text
    assert "    exit 3" in text


def test_false_path_block_qualified_form():
    lines = false_path_lines(
        _cuts(_CUT, {"from": "ff_a", "to": "ff_b", "through": "u_inv/Y"})
    )
    text = "\n".join(lines)
    assert "proc klt_fp_end_objs {klt_sel {klt_kind cells}} {" in lines
    assert "get_ports -quiet $klt_sel" in text
    assert (
        "        set klt_args [list $klt_fopt $klt_fp_from($klt_i) "
        "$klt_topt $klt_fp_to($klt_i)]" in lines
    )
    assert (
        "set_false_path -from $klt_fp_from(0) -to $klt_fp_to(0)" in lines
    )  # entry 0: plain -from/-to over the port object
    assert (
        "set_false_path -from $klt_fp_from(1) -through $klt_fp_thr(1) "
        "-to $klt_fp_to(1)" in lines
    )


def test_empty_entries_emit_nothing():
    assert path_delay_lines(None) == [] and path_delay_lines([]) == []
    assert false_path_lines(None) == [] and false_path_lines([]) == []


# -- where the blocks sit in a session -------------------------------------- #


def test_exception_lines_follow_parasitics_and_derived_delays():
    session = ["read_spef x.spef", "set_input_delay 0.2 -clock clk [get_ports d]"]
    assert insert_exception_lines(session, ["set_false_path -from a -to b"]) == [
        "read_spef x.spef",
        "set_input_delay 0.2 -clock clk [get_ports d]",
        "set_false_path -from a -to b",
    ]
    assert insert_exception_lines(session, None) is session
    assert insert_exception_lines(session, []) is session


def test_exception_lines_precede_the_multicycle_measurement():
    block = multicycle_lines(
        validate_multicycle_paths(
            {"multicycle_paths": [{"from": "a", "to": "b", "setup": 2, "hold": 1}]}
        )
    )
    at = block.index(f'puts "{MCP_BEGIN}"')
    # the shape `_derived.session` hands on: the multicycle resolution and
    # pairs, the parasitics, then the measurement
    session = [*block[:at], "read_spef x.spef", *block[at:]]
    placed = insert_exception_lines(session, ["set_max_delay 1 -from a -to b"])
    where = placed.index("set_max_delay 1 -from a -to b")
    assert placed[where - 1] == "read_spef x.spef"
    assert placed[where + 1] == f'puts "{MCP_BEGIN}"'
    assert placed[:where] + placed[where + 1 :] == session
    assert any(
        line.startswith("set_multicycle_path 2 -setup") for line in placed[:where]
    )
