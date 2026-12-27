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


# -- issue #11198: worst-N paths and register endpoints ----------------------- #

from klayout_tools.post_route_sta_selected_paths import (  # noqa: E402
    MAX_PATHS,
    WORST_PATHS_BEGIN,
    WORST_PATHS_END,
    worst_path_entries,
    worst_path_lines,
    worst_path_records,
)

_REGS = {"from_registers": True, "to_registers": True, "max_paths": 3}
_FIELD_HEADER = "Fanout         Cap        Slew       Delay        Time   Description"
_FIELDS_SUMMARY = """\
                                              0.389014   data arrival time
                                 -0.142667    1.857333   library setup time
                                              1.857333   data required time
-----------------------------------------------------------------------------------------
                                              1.857333   data required time
                                             -0.389014   data arrival time
-----------------------------------------------------------------------------------------
                                              1.468319   slack (MET)
"""


def _fields_row(
    fanout: str, cap: str, slew: str, incr: str, path: str, desc: str
) -> str:
    """One ``-fields`` data row as the engine prints it: each numeric column
    right-aligned to the end of its header word."""
    return f"{fanout:>6}{cap:>12}{slew:>12}{incr:>12}{path:>12} {desc}"


def _field_rows(start: str, end: str) -> str:
    """A ``report_checks -fields`` table for ``start`` -> ``end`` (a real
    capture's layout, OpenROAD 26Q3-1510, sky130A)."""
    return "\n".join(
        [
            "Startpoint: ff0 (rising edge-triggered flip-flop clocked by clk)",
            "Endpoint: ff1 (rising edge-triggered flip-flop clocked by clk)",
            "Path Group: clk",
            "Path Type: max",
            _FIELD_HEADER,
            "-" * 90,
            _fields_row(
                "", "", "0.000000", "0.000000", "0.000000", "clock clk (rise edge)"
            ),
            _fields_row(
                "",
                "",
                "0.000000",
                "0.000000",
                "0.000000",
                "clock network delay (ideal)",
            ),
            _fields_row(
                "", "", "0.000000", "0.000000", "0.000000", "^ ff0/CLK (dfxtp_1)"
            ),
            _fields_row(
                "6",
                "0.013320",
                "0.086369",
                "0.389014",
                "0.389014",
                f"v {start} (dfxtp_1)",
            ),
            _fields_row(
                "", "", "0.086369", "0.000000", "0.389014", f"v {end} (dfxtp_1)"
            ),
            _FIELDS_SUMMARY,
        ]
    )


def _stage_row(
    index: int, k: int, side: str, start: str, end: str, slack: float
) -> tuple[str, ...]:
    table = _field_rows(start, end)
    return (
        f"WPATH\t{index}\t{k}\t{side}\tsetup\t{slack}\t{start}\t{end}",
        f"WSTAGE\t{index}\t{k}\t{side}\tBEGIN",
        table,
        f"WSTAGE\t{index}\t{k}\t{side}\tEND",
    )


def _worst_block(*rows: str) -> str:
    return "\n".join(
        [
            WORST_PATHS_BEGIN,
            "UNITS\t9.999999960041972e-13\t9.999999717180685e-10",
            *rows,
            WORST_PATHS_END,
            "",
        ]
    )


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (True, "constraints.report_paths[0].max_paths must be an integer"),
        (2.0, "constraints.report_paths[0].max_paths must be an integer"),
        ("3", "constraints.report_paths[0].max_paths must be an integer"),
        (0, "constraints.report_paths[0].max_paths must be between 1 and 100"),
        (-1, "constraints.report_paths[0].max_paths must be between 1 and 100"),
        (MAX_PATHS + 1, "constraints.report_paths[0].max_paths must be between 1 and"),
    ],
)
def test_max_paths_is_a_bounded_integer(value, message):
    with pytest.raises(PostRouteStaError, match=re.escape(message)):
        validate_report_paths({"report_paths": [{**_LOOP, "max_paths": value}]})


def test_max_paths_bound_is_inclusive_and_echoed():
    assert MAX_PATHS == 100
    for value in (1, MAX_PATHS):
        (entry,) = _entries({**_LOOP, "max_paths": value})
        assert entry["max_paths"] == value


@pytest.mark.parametrize("key", ["from_registers", "to_registers"])
def test_register_endpoints_are_a_third_alternative(key):
    (entry,) = _entries({"from_registers": True, "to_registers": True})
    assert entry[key] is True
    assert "from" not in entry and "to" not in entry
    # an edge still qualifies a register end
    (edge,) = _entries({"from_registers": True, "from_edge": "rise", "to": "ff_fb"})
    assert edge["from_edge"] == "rise"
    # the echo spells the key as requested
    records = selected_paths_corner_field(
        _worst_block(), _entries({"from_registers": True, "to": "ff_fb"})
    )["selected_paths"]
    assert records[0]["from_registers"] is True and "from" not in records[0]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"from_registers": False, "to": "ff_fb"}, "[0].from_registers must be true"),
        ({"from_registers": "ff_*", "to": "ff_fb"}, "[0].from_registers must be true"),
        (
            {**_LOOP, "to_registers": True},
            "[0] must not give both to and to_registers",
        ),
        (
            {"from_port": "d_in", "from_registers": True, "to": "ff_fb"},
            "[0] must not give both from_port and from_registers",
        ),
        ({"to_registers": True}, "[0].from must be a non-empty selector string"),
        ({"from_registers": True}, "[0].to must be a non-empty selector string"),
    ],
)
def test_register_endpoints_are_exclusive_and_true(entry, message):
    with pytest.raises(PostRouteStaError, match=re.escape(message)):
        validate_report_paths({"report_paths": [entry]})


def test_multicycle_paths_rejects_the_register_endpoints():
    with pytest.raises(PostRouteStaError, match="unknown key"):
        validate_multicycle_paths(
            {"multicycle_paths": [{**_REGS, "setup": 1, "hold": 1}]}
        )


def test_through_and_edges_compose_with_register_ends():
    entries = _entries(
        {"from_registers": True, "through": "u_mux/X", "to_registers": True}
    )
    assert entries[0]["through"] == "u_mux/X"
    text = "\n".join(
        selected_path_resolution_lines(entries, ["toy_reg"]) + worst_path_lines(entries)
    )
    assert "klt_spath_regs" in text and "::klt_spath_macros" in text
    assert "set klt_spath_macros [list toy_reg]" in text
    assert "-through $klt_spath_thr(0)" in text


def test_handled_entries_leave_the_one_record_query():
    bounded, regs, plain = _entries({**_LOOP, "max_paths": 2}, _REGS, _LOOP)
    assert worst_path_entries([bounded, regs, plain]) == [bounded, regs]
    # the one-record query and its block never name them
    text = "\n".join(selected_path_lines([bounded, regs, plain]))
    assert text.count("find_timing_paths") == 1 and "SPATH\\t2" in text
    assert "SPATH\\t0" not in text and "SPATH\\t1" not in text


def test_without_the_opt_in_nothing_new_is_emitted():
    """Byte identity: a request without the new keys emits no worst-N block,
    and its resolution block is the #6921/#10036 one, macro cells or not."""
    entries = _entries(_LOOP, _PORT)
    assert worst_path_lines(entries) == []
    assert worst_path_lines(None) == []
    assert selected_path_resolution_lines(entries) == selected_path_resolution_lines(
        entries, ["toy_reg"]
    )
    assert "klt_spath_regs" not in "\n".join(selected_path_resolution_lines(entries))


def test_bounded_query_shape():
    entries = _entries(
        {**_LOOP, "through": "u_mux/X", "max_paths": 4},
        {**_REGS, "from_edge": "rise", "max_paths": 2},
        {"from_port": "d_in", "to_registers": True},
    )
    text = "\n".join(worst_path_lines(entries))
    assert text.startswith(f'puts "{WORST_PATHS_BEGIN}"') and text.rstrip().endswith(
        f'puts "{WORST_PATHS_END}"'
    )
    assert (
        "find_timing_paths -from $klt_wn_from -through $klt_spath_thr(0) "
        "-to $klt_wn_to -path_delay $klt_stage_side -group_path_count 4 "
        "-endpoint_path_count 1"
    ) in text
    assert "-rise_from $klt_wn_from -to $klt_wn_to " in text
    assert "-group_path_count 2 -endpoint_path_count 1" in text
    # a pattern's register cells are re-resolved to data pins; a *_registers
    # end is the resolution block's own list; ports stay as stored
    assert (
        "set klt_wn_regs [lindex [klt_spath_end_objs ff_fb] 0]" in text
        and "set klt_wn_to [concat [klt_wn_data_pins $klt_wn_regs] $klt_wn_pins]"
        in text
    )
    assert "set klt_wn_to [klt_wn_data_pins $klt_spath_to(1)]" in text
    assert "set klt_wn_to [klt_wn_data_pins $klt_spath_to(2)]" in text
    # per entry every row is printed before its first report_checks, and the
    # table is pinned to the row's own ends with the same through/edge options
    per_entry = re.split(r"\nif \{\[catch \{\n", text)[1:]
    assert len(per_entry) == 3
    for block in per_entry:
        prints = [i for i, ln in enumerate(block.splitlines()) if "WPATH" in ln]
        checks = [i for i, ln in enumerate(block.splitlines()) if "report_checks" in ln]
        assert prints and checks and max(prints) < min(checks)
    assert (
        "report_checks -from $klt_wn_start -through $klt_spath_thr(0) -to $klt_wn_end "
        "-path_delay $klt_stage_side -group_path_count 1 -endpoint_path_count 1 "
        "-format full -digits 6 -fields {fanout capacitance slew} } klt_wn_msg" in text
    )
    assert "WSTAGE\\t0\\t$klt_wn_k\\t$klt_stage_side\\tERROR" in text
    assert not re.search(
        r"\b(set_\w*path|set_max|set_min|group_path)\b",
        text.replace("group_path_count", ""),
    )


_WORST_STUB = r"""
set ::klt_pe_n 0
# the session's paths: side, check role, slack (s), startpoint, endpoint
set ::klt_paths [list \
    [list max recovery -6e-10 ff_a/Q ff_b/RESET_B] \
    [list max setup    -5e-10 ff_a/Q ff_b/D] \
    [list max setup    -3e-10 ff_a/Q ff_r/D] \
    [list min removal   1e-10 ff_a/Q ff_b/RESET_B] \
    [list min hold      2e-09 ff_a/Q ff_b/D] \
    [list min hold    1.5e-09 ff_a/Q ff_r/D]]
proc get_cells {args} {
    set hits {}
    foreach c {ff_a ff_b ff_r u_inv} {
        if {[string match [lindex $args end] $c]} { lappend hits $c }
    }
    return $hits
}
proc all_registers {args} {
    if {[lindex $args 0] eq "-cells"} { return {ff_a ff_b ff_r} }
    if {[lindex $args 0] eq "-async_pins"} { return {ff_b/RESET_B ff_r/RESET_B} }
    error "unexpected $args"
}
proc get_pins {args} {
    if {[lindex $args 0] eq "-of_objects"} {
        switch [lindex $args 1] {
            ff_a { return {ff_a/CLK ff_a/D ff_a/Q} }
            ff_b { return {ff_b/CLK ff_b/D ff_b/RESET_B ff_b/Q} }
            ff_r { return {ff_r/CLK ff_r/D ff_r/RESET_B ff_r/Q} }
            default { return {} }
        }
    }
    set hits {}
    foreach pin {ff_b/RESET_B ff_r/RESET_B ff_a/Q ff_b/D ff_r/D u_mux/X boom/Q} {
        if {[string match [lindex $args end] $pin]} { lappend hits $pin }
    }
    return $hits
}
proc get_full_name {o} { return $o }
proc get_property {o p} {
    switch $p {
        direction { return [expr {[string match */Q $o] ? "output" : "input"}] }
        is_clock { return [string match */CLK $o] }
        clocks { return [expr {[string match */CLK $o] ? "clk" : {}}] }
        ref_name { return "dfrtp_1" }
        default { return [$o $p] }
    }
}
# a path end is a proc that records the generation it was found in and
# refuses to answer once report_checks has moved the generation on
set ::klt_gen 0
proc find_timing_paths {args} {
    set to [lindex $args [expr {[lsearch $args -to] + 1}]]
    set side [lindex $args [expr {[lsearch $args -path_delay] + 1}]]
    set hits {}
    foreach p $::klt_paths {
        lassign $p p_side role slack start end
        if {$p_side ne $side || [lsearch -exact $to $end] < 0} { continue }
        set name "pe[incr ::klt_pe_n]"
        proc $name {what} [format \
            {if {$::klt_gen != %d} { error "path end invalidated" }
             return [dict get \
                 {check_role %s slack %s startpoint %s endpoint %s} $what]} \
            $::klt_gen $role $slack $start $end]
        lappend hits $name
    }
    return $hits
}
proc _report_row {fanout cap slew incr path desc} {
    return [format "%6s%12s%12.6f%12.6f%12.6f %s" $fanout $cap $slew $incr $path $desc]
}
proc report_checks {args} {
    incr ::klt_gen
    puts "Path Group: clk"
    puts "Fanout         Cap        Slew       Delay        Time   Description"
    set end [lindex $args [expr {[lsearch $args -to] + 1}]]
    set side [lindex $args [expr {[lsearch $args -path_delay] + 1}]]
    set slack_ns 0.0
    foreach p $::klt_paths {
        lassign $p p_side _role slack _start p_end
        if {$p_side eq $side && $p_end eq $end} { set slack_ns [expr {$slack * 1e9}] }
    }
    # required = arrival + slack (max) / arrival - slack (min): the table
    # reproduces its row's slack, as a real one does
    set required [expr {$side eq "max" ? 0.1 + $slack_ns : 0.1 - $slack_ns}]
    puts [_report_row "" "" 0.000000 0.000000 0.000000 "clock clk (rise edge)"]
    puts [_report_row 1 0.001949 0.050000 0.100000 0.100000 "v ff_a/Q (dfrtp_1)"]
    puts [_report_row "" "" 0.050000 0.000000 0.100000 "v $end (dfrtp_1)"]
    puts "                0.100000   data arrival time"
    puts [format "   -0.100000 %12.6f   library setup time" $required]
    puts [format "               %12.6f   data required time" $required]
}
"""


def _run_worst_tcl(tmp_path, entries: list[dict]) -> subprocess.CompletedProcess:
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "worst.tcl"
    script.write_text(
        _ENGINE_STUB
        + _WORST_STUB
        + "\n".join(
            path_pin_note_setup_lines()
            + selected_path_resolution_lines(entries, ["toy_reg"])
            + worst_path_lines(entries)
            + ['puts "PINS [lsort [dict keys $klt_path_pins]]"']
        )
        + "\n",
        encoding="utf-8",
    )
    return subprocess.run([tclsh, str(script)], capture_output=True, text=True)


def _wn_rows(stdout: str) -> list[str]:
    return [ln for ln in stdout.splitlines() if ln.startswith("WPATH")]


def test_generated_tcl_ranks_merges_and_cuts_before_reporting(tmp_path):
    """Executed under tclsh: rows from both path groups are merged, sorted
    worst first, cut to one per endpoint and to N, and every value is copied
    out of the path ends before the first ``report_checks`` (the stub's path
    ends refuse to be read afterwards, as the engine's are invalidated)."""
    entries = _entries(
        {"from": "ff_a", "to": "ff_b", "max_paths": 1},
        {"from_registers": True, "to_registers": True, "max_paths": 1},
        {"from": "ff_a", "to": "ff_b*", "max_paths": 3},
    )
    done = _run_worst_tcl(tmp_path, entries)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _wn_rows(done.stdout) == [
        # a `to` register is its data pin: the setup row, not the recovery one
        "WPATH\t0\t0\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t0\t0\tmin\thold\t2e-09\tff_a/Q\tff_b/D",
        # every non-hard-macro register: the worst data path per side
        "WPATH\t1\t0\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t1\t0\tmin\thold\t1.5e-09\tff_a/Q\tff_r/D",
        # a pattern matching the register and its async pin: both groups
        # merged, worst first, the recovery / removal row on top
        "WPATH\t2\t0\tmax\trecovery\t-6e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t2\t1\tmax\tsetup\t-5e-10\tff_a/Q\tff_b/D",
        "WPATH\t2\t0\tmin\tremoval\t1e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t2\t1\tmin\thold\t2e-09\tff_a/Q\tff_b/D",
    ]
    assert done.stdout.count("\tBEGIN") == done.stdout.count("\tEND") == 8
    assert "PINS ff_a/Q ff_b/D ff_b/RESET_B ff_r/D" in done.stdout
    records = worst_path_records(done.stdout, entries)
    assert [
        (r["check_type"], r["endpoint"]) for r in records[2]["worst_paths"]["setup"]
    ] == [
        ("recovery", "ff_b/RESET_B"),
        ("setup", "ff_b/D"),
    ]
    assert records[2]["setup"]["endpoint"] == "ff_b/RESET_B"
    assert records[2]["worst_paths"]["setup"][0]["stages"]["status"] == "ok"
    # the pattern entry's single records still come from the one-record query
    (record,) = selected_paths_corner_field(done.stdout, _entries(_LOOP))[
        "selected_paths"
    ]
    assert record["setup"]["status"] == "unavailable"  # no SPATH block in this stub


def test_generated_tcl_register_ends_and_explicit_async_pins(tmp_path):
    entries = _entries(
        {"from_registers": True, "to": "ff_b/RESET_B", "max_paths": 1},
        {"from": "ff_a", "to": "ff_r", "max_paths": 1},
    )
    done = _run_worst_tcl(tmp_path, entries)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _wn_rows(done.stdout) == [
        # an explicit async pin is asked for as such: its recovery / removal
        "WPATH\t0\t0\tmax\trecovery\t-6e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t0\t0\tmin\tremoval\t1e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t1\t0\tmax\tsetup\t-3e-10\tff_a/Q\tff_r/D",
        "WPATH\t1\t0\tmin\thold\t1.5e-09\tff_a/Q\tff_r/D",
    ]


def test_ranked_rows_are_reduced_in_python_too():
    """The contract does not ride on the engine's sort: unsorted, duplicated
    and over-bound rows come out worst first, one per endpoint, cut to N."""
    entries = _entries({**_LOOP, "max_paths": 2})
    stdout = _worst_block(
        "WPATH\t0\t0\tmax\tsetup\t3e-10\tff_a/Q\tff_b/D",
        "WPATH\t0\t1\tmax\tsetup\t-1e-10\tff_a/Q\tff_r/D",
        "WPATH\t0\t2\tmax\trecovery\t-6e-10\tff_a/Q\tff_b/RESET_B",
        "WPATH\t0\t3\tmax\tsetup\t-1e-10\tff_a/Q\tff_b/D",
    )
    (record,) = selected_paths_corner_field(stdout, entries)["selected_paths"]
    rows = record["worst_paths"]["setup"]
    assert [(r["check_type"], r["endpoint"], r["slack_ns"]) for r in rows] == [
        ("recovery", "ff_b/RESET_B", -0.6),
        ("setup", "ff_r/D", -0.1),
    ]
    assert record["setup"]["endpoint"] == "ff_b/RESET_B"
    assert record["hold"] == {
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
    assert record["max_paths"] == 2


def test_stage_fields_come_from_the_fields_columns():
    entries = _entries({**_LOOP, "max_paths": 1})
    stdout = _worst_block(
        *_stage_row(0, 0, "max", "ff_a/Q", "ff_b/D", 1.468318799879853e-9)
    )
    (row,) = selected_paths_corner_field(stdout, entries)["selected_paths"][0][
        "worst_paths"
    ]["setup"]
    assert row["stages"]["stages"] == [
        {
            "pin": "ff_a/Q",
            "cell": "dfxtp_1",
            "incr_ns": 0.389014,
            "path_ns": 0.389014,
            "fanout": 6,
            "cap_pf": 0.01332,
            "slew_ns": 0.086369,
        },
        {
            "pin": "ff_b/D",
            "cell": "dfxtp_1",
            "incr_ns": 0.0,
            "path_ns": 0.389014,
            "fanout": None,
            "cap_pf": None,
            "slew_ns": 0.086369,
        },
    ]
    # the single record is the first row without its stages block
    (record,) = selected_paths_corner_field(stdout, entries)["selected_paths"]
    assert record["setup"]["endpoint"] == "ff_b/D" and "stages" not in record["setup"]


def test_a_missing_or_failed_stage_table_is_unavailable_on_that_row():
    entries = _entries({**_LOOP, "max_paths": 2})
    rows = (
        *_stage_row(0, 0, "max", "ff_a/Q", "ff_b/D", 1.468318799879853e-9),
        "WPATH\t0\t1\tmax\tsetup\t-2e-10\tff_a/Q\tff_r/D",
        "WPATH\t0\t0\tmin\thold\t2e-10\tff_a/Q\tff_b/D",
        "WSTAGE\t0\t0\tmin\tBEGIN",
        "WSTAGE\t0\t0\tmin\tERROR\tinvalid\tcommand",
    )
    (record,) = selected_paths_corner_field(_worst_block(*rows), entries)[
        "selected_paths"
    ]
    setup = {row["endpoint"]: row for row in record["worst_paths"]["setup"]}
    assert setup["ff_b/D"]["stages"]["status"] == "ok"
    assert setup["ff_r/D"]["stages"] == {
        "status": "unavailable",
        "reason": "no stage report for this path",
        "stages": None,
    }
    assert record["setup"]["endpoint"] == "ff_r/D"  # the worse row is the record
    (hold,) = record["worst_paths"]["hold"]
    assert hold["stages"]["status"] == "unavailable"
    assert "engine stage report failed: invalid command" in hold["stages"]["reason"]
    assert hold["slack_ns"] == pytest.approx(0.2)  # the row itself still reports


def test_a_gate_failure_marks_only_that_rows_stages():
    """The existing arrival/required gate: a table whose slack disagrees with
    the row is ``unavailable`` with the numbers in ``reason``."""
    entries = _entries({**_LOOP, "max_paths": 1})
    stdout = _worst_block(*_stage_row(0, 0, "max", "ff_a/Q", "ff_b/D", 1.2e-9))
    (row,) = selected_paths_corner_field(stdout, entries)["selected_paths"][0][
        "worst_paths"
    ]["setup"]
    assert row["stages"]["status"] == "unavailable"
    assert "disagrees with the worst path slack" in row["stages"]["reason"]


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ("ERROR\t0\tengine\tsaid\tno", "engine path query failed: engine said no"),
        ("WPATH\t0\t0\tmax\tsetup\tx\tA\tB", "malformed worst path slack"),
        ("WPATH\t0\t0\tmid\tsetup\t1e-9\tA\tB", "malformed worst path record"),
        ("WPATH\t0\t0", "malformed worst path record"),
    ],
)
def test_a_failed_entry_is_unavailable_with_no_rows(bad, reason):
    entries = _entries({**_LOOP, "max_paths": 2}, {**_LOOP, "max_paths": 2}, _LOOP)
    stdout = _worst_block(
        bad,
        *_stage_row(1, 0, "max", "ff_a/Q", "ff_b/D", 1.468318799879853e-9),
        "WPATH\t2\t0\tmax\tsetup\t1e-9\tA\tB",  # not a handled entry: ignored
    )
    records = selected_paths_corner_field(stdout, entries)["selected_paths"]
    for side in ("setup", "hold"):
        assert records[0][side]["status"] == "unavailable"
        assert records[0][side]["reason"].startswith(reason)
    assert records[0]["worst_paths"] == {
        "status": "unavailable",
        "reason": records[0]["setup"]["reason"],
        "setup": [],
        "hold": [],
    }
    assert records[1]["worst_paths"]["setup"][0]["stages"]["status"] == "ok"
    assert "worst_paths" not in records[2]
    assert records[2]["setup"]["status"] == "unavailable"  # its own block is absent


def test_missing_worst_block_is_unavailable_and_unrelated_lines_are_ignored():
    entries = _entries({**_LOOP, "max_paths": 2}, _REGS)
    records = selected_paths_corner_field("truncated", entries)["selected_paths"]
    for record in records:
        assert (
            record["setup"]["status"]
            == record["worst_paths"]["status"]
            == ("unavailable" if "worst_paths" in record else "unavailable")
        )
        assert (
            "worst-path records absent from engine output" in record["setup"]["reason"]
        )
    (record,) = selected_paths_corner_field(
        _worst_block(
            "[WARNING STA-0001] something",
            "WPATH",
            *_stage_row(0, 0, "max", "ff_a/Q", "ff_b/D", 1.468318799879853e-9),
        ),
        entries[:1],
    )["selected_paths"]
    assert record["worst_paths"]["setup"][0]["endpoint"] == "ff_b/D"
