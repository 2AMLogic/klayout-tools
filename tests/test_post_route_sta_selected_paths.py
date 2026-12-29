"""``klt sta`` ``constraints.report_paths`` (issue #10679), the offline halves:
the request validator, the emitted resolution and query Tcl (also executed
under ``tclsh`` with the engine commands stubbed), and the record parser.
``run_sta`` integration, the text renderer and the live-engine checks live in
``test_post_route_sta_selected_paths_run.py``; the selector grammar shared with
``constraints.multicycle_paths`` is covered in depth by
``test_sta_multicycle.py`` and ``test_sta_edge_exceptions.py``."""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from klayout_tools._sta_multicycle import multicycle_lines, validate_multicycle_paths
from klayout_tools.post_route_sta_errors import PostRouteStaError
from klayout_tools.post_route_sta_register_nets import (
    REGISTER_NET_FIELDS,
    path_pin_note_setup_lines,
)
from klayout_tools.post_route_sta_selected_paths import (
    REPORT_PATHS_FIELD,
    SELECTED_PATHS_BEGIN,
    SELECTED_PATHS_END,
    check_selected_path_errors,
    selected_path_lines,
    selected_path_resolution_lines,
    selected_paths_corner_field,
    validate_report_paths,
)

_LOOP = {"from": "ff_fb", "to": "ff_fb"}
_PORT = {"from_port": "d_in", "from_edge": "fall", "to": "ff_fb"}
_SETUP_ROW = "max\tsetup\t-5.3485e-10\tff_fb/Q\tff_fb/D"
_HOLD_ROW = "min\thold\t2.29215e-09\tff_fb/Q\tff_fb/D"


def _entries(*entries: dict) -> list[dict]:
    validated = validate_report_paths({"report_paths": list(entries)})
    assert validated is not None
    return validated


def _spath_block(*rows: str) -> str:
    return "\n".join([SELECTED_PATHS_BEGIN, *rows, SELECTED_PATHS_END, ""])


def _spatherr_block(*rows: str) -> str:
    field = REPORT_PATHS_FIELD
    return "\n".join([field.begin, *rows, field.end, ""])


# -- validation ------------------------------------------------------------- #


def test_validate_omitted_null_and_empty_are_none():
    for constraints in ({}, {"report_paths": None}, {"report_paths": []}):
        assert validate_report_paths(constraints) is None


def test_validate_keeps_request_order_and_spelling():
    assert _entries(_PORT, {**_LOOP, "through": "u_mux/X"}, _LOOP) == [
        {
            "index": 0,
            "from_port": "d_in",
            "from_edge": "fall",
            "through": None,
            "to": "ff_fb",
        },
        {"index": 1, "from": "ff_fb", "through": "u_mux/X", "to": "ff_fb"},
        {"index": 2, "from": "ff_fb", "through": None, "to": "ff_fb"},
    ]


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("ff_fb", "constraints.report_paths must be a list of objects"),
        (_LOOP, "constraints.report_paths must be a list of objects"),
        (["ff_fb"], "constraints.report_paths[0] must be an object"),
        # the multipliers belong to multicycle_paths: this field reads only
        (
            [{**_LOOP, "setup": 1, "hold": 1}],
            "constraints.report_paths[0] has unknown key(s): hold, setup",
        ),
        ([{**_LOOP, "top_n": 3}], "constraints.report_paths[0] has unknown key(s)"),
        ([{"to": "ff_fb"}], "constraints.report_paths[0].from must be a non-empty"),
        ([_LOOP, {"from": "ff_fb"}], "constraints.report_paths[1].to must be a"),
        ([{**_LOOP, "to": ["ff"]}], "constraints.report_paths[0].to must be a"),
        ([{**_LOOP, "from": "$x"}], "constraints.report_paths[0].from is a malformed"),
        (
            [{**_LOOP, "through": "a b"}],
            "constraints.report_paths[0].through is a malformed",
        ),
        (
            [{**_LOOP, "from_port": "d_in"}],
            "constraints.report_paths[0] must not give both from and from_port",
        ),
        (
            [{**_LOOP, "to_edge": "up"}],
            "constraints.report_paths[0].to_edge must be 'rise' or 'fall'",
        ),
    ],
)
def test_validate_rejects_naming_the_entry(value, message):
    with pytest.raises(PostRouteStaError, match=re.escape(message)):
        validate_report_paths({"report_paths": value})


# -- emitted Tcl ------------------------------------------------------------ #


def test_no_entries_emit_nothing():
    for entries in (None, []):
        assert selected_path_resolution_lines(entries) == []
        assert selected_path_lines(entries) == []
        assert selected_paths_corner_field("", entries) == {}


def test_query_is_bounded_read_only_and_covers_both_sides():
    entries = _entries({**_LOOP, "through": "u_mux/X"}, _PORT)
    text = "\n".join(
        selected_path_resolution_lines(entries) + selected_path_lines(entries)
    )
    bound = "-path_delay $klt_spath_side -group_path_count 1 -endpoint_path_count 1"
    assert (
        "find_timing_paths -from $klt_spath_from(0) -through $klt_spath_thr(0) "
        f"-to $klt_spath_to(0) {bound}" in text
    )
    assert (
        "find_timing_paths -fall_from $klt_spath_from(1) -to $klt_spath_to(1) "
        f"{bound}" in text
    )
    assert text.count("foreach klt_spath_side {max min} {") == 2
    # nothing that changes a constraint
    assert not re.search(r"\b(set_\w*path|set_max|set_min|group_path)\b", text)


def test_blocks_share_no_tcl_state_with_multicycle_paths():
    """Both fields may name different selections in one session, so neither
    block may overwrite the other's objects, errors or markers."""
    mine = "\n".join(
        selected_path_resolution_lines(_entries(_LOOP))
        + selected_path_lines(_entries(_LOOP))
    )
    theirs = "\n".join(
        multicycle_lines(
            validate_multicycle_paths(
                {"multicycle_paths": [{**_LOOP, "setup": 2, "hold": 1}]}
            )
        )
    )
    persistent = re.compile(r"klt_(?:mcp|spath)_\w+|===KLT_STA_\w+===|\w*ERR(?=\\t)")
    assert set(persistent.findall(mine)).isdisjoint(persistent.findall(theirs))


_ENGINE_STUB = r"""
proc get_cells {args} {
    set hits {}
    foreach c {ff_a ff_b ff_u u_inv} {
        if {[string match [lindex $args end] $c]} { lappend hits $c }
    }
    return $hits
}
proc get_pins {args} {
    if {[lindex $args 0] eq "-of_objects"} {
        set c [lindex $args 1]
        if {$c eq "u_inv"} { return {u_inv/A u_inv/Y} }
        return [list $c/CLK $c/D $c/Q]
    }
    return [expr {[lindex $args end] in {ff_a/Q u_inv/Y boom/Q} ? \
        [lindex $args end] : {}}]
}
proc get_ports {args} {
    return [expr {[lindex $args end] eq "d_in" ? "port:d_in" : {}}]
}
proc get_full_name {o} { return $o }
proc get_property {o p} {
    switch $p {
        is_clock { return [string match */CLK $o] }
        clocks { return [expr {$o in {ff_a/CLK ff_b/CLK} ? "clk" : {}}] }
        default { return [$o $p] }
    }
}
proc the_path {what} {
    return [dict get {check_role setup slack 1e-9 startpoint S endpoint E} $what]
}
proc find_timing_paths {args} {
    # the resolution's timing preparation (issue #11865) is no entry query
    if {[lindex $args 0] eq "-path_delay"} { return {} }
    puts [list QUERY $args]
    if {[lindex $args 1] eq "boom/Q"} { error "engine\tsaid\nno" }
    if {[lindex $args 1] eq "ff_b"} { return {} }
    return the_path
}
"""


def _run_tcl(tmp_path, entries: list[dict]) -> subprocess.CompletedProcess:
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "selected.tcl"
    script.write_text(
        _ENGINE_STUB
        + "\n".join(
            path_pin_note_setup_lines()  # the session defines it before any query
            + selected_path_resolution_lines(entries)
            + selected_path_lines(entries)
            + ['puts "PINS [lsort [dict keys $klt_path_pins]]"']
        )
        + "\n",
        encoding="utf-8",
    )
    return subprocess.run([tclsh, str(script)], capture_output=True, text=True)


def test_generated_tcl_reports_each_entry_on_its_own(tmp_path):
    """Executed, not just inspected: a found path, an empty selection and a
    failed query each land on their own entry, and the failure is contained."""
    entries = _entries(
        {"from": "ff_a", "to": "ff_b"},
        {"from": "ff_b", "to": "ff_a"},
        {"from": "boom/Q", "to": "ff_a"},
        {"from_port": "d_in", "from_edge": "rise", "through": "u_inv/Y", "to": "ff_a"},
    )
    done = _run_tcl(tmp_path, entries)
    assert done.returncode == 0, done.stdout + done.stderr
    check_selected_path_errors(done.stdout)
    assert "PINS E S" in done.stdout  # both ends noted for the register nets
    assert (
        "QUERY {-rise_from port:d_in -through u_inv/Y -to ff_a -path_delay max "
        "-group_path_count 1 -endpoint_path_count 1}" in done.stdout
    )
    records = selected_paths_corner_field(done.stdout, entries)["selected_paths"]
    statuses = [(r["setup"]["status"], r["hold"]["status"]) for r in records]
    assert statuses == [
        ("ok", "ok"),
        ("no_paths", "no_paths"),
        ("unavailable", "unavailable"),
        ("ok", "ok"),
    ]
    assert records[2]["setup"]["reason"] == ("engine path query failed: engine said no")


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (
            {"from": "ff_u", "to": "ff_a"},
            ".from selects unclocked register 'ff_u' -- a timed path needs a "
            "clocked launch and capture",
        ),
        ({"from": "ff_a", "to": "nope*"}, ".to matches no register or pin"),
        # a combinational instance is not a register: name its pin instead
        ({"from": "u_inv", "to": "ff_a"}, ".from matches no register or pin"),
        ({"from_port": "nope", "to": "ff_a"}, ".from_port matches no port"),
        (
            {"from": "ff_a", "through": "nope", "to": "ff_a"},
            ".through matches no pin",
        ),
    ],
)
def test_rejected_selector_stops_the_session_before_any_query(tmp_path, entry, message):
    done = _run_tcl(tmp_path, _entries({"from": "ff_a", "to": "ff_b"}, entry))
    assert done.returncode == 3
    assert "QUERY" not in done.stdout and SELECTED_PATHS_BEGIN not in done.stdout
    with pytest.raises(PostRouteStaError) as excinfo:
        check_selected_path_errors(done.stdout)
    assert str(excinfo.value).startswith(
        "constraints.report_paths rejected: constraints.report_paths[1]" + message
    )


# -- parser and records ------------------------------------------------------ #


def test_check_errors_passes_without_a_rejection():
    check_selected_path_errors("")
    check_selected_path_errors(_spatherr_block())


def test_record_shape_and_echo():
    entries = _entries(_LOOP, {**_PORT, "to_edge": "rise"})
    records = selected_paths_corner_field(
        _spath_block(f"SPATH\t0\t{_SETUP_ROW}", f"SPATH\t0\t{_HOLD_ROW}"), entries
    )["selected_paths"]
    assert records[0] == {
        "index": 0,
        "from": "ff_fb",
        "through": None,
        "to": "ff_fb",
        "setup": {
            "status": "ok",
            "check_type": "setup",
            "engine_check_role": "setup",
            "startpoint": "ff_fb/Q",
            "endpoint": "ff_fb/D",
            **REGISTER_NET_FIELDS,  # null until the session names them
            "slack_ns": -0.53485,
            "consistent_with_aggregate": None,
            "reason": None,
        },
        "hold": {
            "status": "ok",
            "check_type": "hold",
            "engine_check_role": "hold",
            "startpoint": "ff_fb/Q",
            "endpoint": "ff_fb/D",
            **REGISTER_NET_FIELDS,  # null until the session names them
            "slack_ns": 2.29215,
            "consistent_with_aggregate": None,
            "reason": None,
        },
    }
    # an entry the engine found nothing for: null identity, not the other's path
    empty = {
        "status": "no_paths",
        "check_type": None,
        "engine_check_role": None,
        "startpoint": None,
        "endpoint": None,
        **REGISTER_NET_FIELDS,
        "slack_ns": None,
        "consistent_with_aggregate": None,
        "reason": None,
    }
    assert records[1] == {
        "index": 1,
        "from_port": "d_in",
        "from_edge": "fall",
        "through": None,
        "to": "ff_fb",
        "to_edge": "rise",
        "setup": empty,
        "hold": empty,
    }


def test_worst_row_wins_across_path_groups():
    """``-group_path_count 1`` returns one row per path group."""
    stdout = _spath_block(
        "SPATH\t0\tmax\tsetup\t3e-10\tff_fb/Q\tff_fb/D",
        "SPATH\t0\tmax\trecovery\t-1e-10\tff_fb/Q\tff_fb/RESET_B",
        "SPATH\t0\tmax\tsetup\t2e-10\tff_fb/Q\tff_c/D",
    )
    (record,) = selected_paths_corner_field(stdout, _entries(_LOOP))["selected_paths"]
    assert record["setup"]["check_type"] == "recovery"
    assert record["setup"]["slack_ns"] == -0.1
    assert record["hold"]["status"] == "no_paths"


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ("ERROR\t0\tno such object", "engine path query failed: no such object"),
        ("SPATH\t0\tmax\tsetup\tinf\tA\tB", "non-finite selected path slack"),
        ("SPATH\t0\tmax\tsetup\tx\tA\tB", "malformed selected path slack"),
        ("SPATH\t0\tmax\tsetup\t1e-9\tA", "malformed selected path record"),
        ("SPATH\t0\tmid\tsetup\t1e-9\tA\tB", "malformed selected path record"),
        ("SPATH\t0", "malformed selected path record"),
    ],
)
@pytest.mark.parametrize("order", ["before", "after"])
def test_a_failed_entry_is_unavailable_and_its_siblings_report(bad, reason, order):
    good = [f"SPATH\t0\t{_SETUP_ROW}", f"SPATH\t0\t{_HOLD_ROW}"]
    rows = [bad, *good] if order == "before" else [*good, bad]
    stdout = _spath_block(*rows, f"SPATH\t1\t{_SETUP_ROW}")
    failed, sibling = selected_paths_corner_field(stdout, _entries(_LOOP, _LOOP))[
        "selected_paths"
    ]
    for side in ("setup", "hold"):
        assert failed[side]["status"] == "unavailable"
        assert failed[side]["reason"].startswith(reason)
        assert failed[side]["slack_ns"] is None
    assert sibling["setup"]["status"] == "ok"
    assert sibling["hold"]["status"] == "no_paths"


def test_unrelated_lines_and_unknown_entries_are_ignored():
    stdout = _spath_block(
        "[WARNING STA-0001] something",
        "SPATH",
        f"SPATH\t7\t{_SETUP_ROW}",
        f"SPATH\t0\t{_SETUP_ROW}",
    )
    (record,) = selected_paths_corner_field(stdout, _entries(_LOOP))["selected_paths"]
    assert record["setup"]["slack_ns"] == -0.53485


def test_missing_block_is_unavailable_for_every_entry():
    records = selected_paths_corner_field("truncated", _entries(_LOOP, _PORT))[
        "selected_paths"
    ]
    assert [record["index"] for record in records] == [0, 1]
    for record in records:
        assert record["setup"]["status"] == record["hold"]["status"] == "unavailable"
        assert record["setup"]["reason"] == (
            "selected-path records absent from engine output"
        )
