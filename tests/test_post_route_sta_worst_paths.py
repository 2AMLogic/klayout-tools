"""``klt sta`` ``constraints.report_paths`` worst-*N* entries (issue #11198),
the offline halves: the ``max_paths`` bound, the ``from_registers`` /
``to_registers`` ends, the emitted Tcl's shape, and the parser of the block's
rows. The block executed under ``tclsh`` is in
``test_post_route_sta_worst_paths_tcl.py``; ``run_sta`` and the live engine in
``test_post_route_sta_worst_paths_run.py`` / ``..._live.py``."""

from __future__ import annotations

import re

import pytest

from klayout_tools import post_route_sta_worst_paths
from klayout_tools._sta_multicycle import validate_multicycle_paths
from klayout_tools.post_route_sta_errors import PostRouteStaError
from klayout_tools.post_route_sta_register_nets import REGISTER_NET_FIELDS
from klayout_tools.post_route_sta_selected_paths import (
    selected_path_lines,
    selected_path_resolution_lines,
    selected_paths_corner_field,
    validate_report_paths,
)
from klayout_tools.post_route_sta_worst_paths import (
    MAX_PATHS,
    WORST_PATHS_BEGIN,
    WORST_PATHS_END,
    worst_path_entries,
    worst_path_lines,
)
from test_post_route_sta_selected_paths import _LOOP, _PORT, _entries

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
        (None, "constraints.report_paths[0].max_paths must be an integer"),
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


def test_entries_are_classified_once_each(monkeypatch):
    """One predicate call per entry wherever the two query forms are told
    apart, never a rebuild of the worst-path list per entry."""
    entries = _entries(*[_LOOP] * 20)
    calls: list[dict] = []
    monkeypatch.setattr(
        post_route_sta_worst_paths,
        "has_register_endpoint",
        lambda entry: calls.append(entry) or False,
    )
    selected_path_lines(entries)
    assert len(calls) == 20
    calls.clear()
    selected_paths_corner_field("", entries)
    assert len(calls) == 40  # once per form: one-record, then worst-N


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
        {**_REGS, "from_edge": "fall", "to_edge": "rise", "max_paths": 2},
        {"from_port": "d_in", "to_registers": True},
    )
    text = "\n".join(worst_path_lines(entries))
    assert text.startswith(f'puts "{WORST_PATHS_BEGIN}"') and text.rstrip().endswith(
        f'puts "{WORST_PATHS_END}"'
    )
    assert (
        "find_timing_paths -from $klt_spath_from(0) -through $klt_spath_thr(0) "
        "-to $klt_wn_to -path_delay $klt_stage_side -group_path_count 4 "
        "-endpoint_path_count 1"
    ) in text
    qualified = "-fall_from $klt_spath_from(1) -rise_to"
    assert f"find_timing_paths {qualified} $klt_wn_to " in text
    assert f"report_checks {qualified} $klt_wn_end " in text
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
    # stage query keeps the launch and through selectors for the row's endpoint
    per_entry = re.split(r"\nif \{\[catch \{\n", text)[1:]
    assert len(per_entry) == 3
    for block in per_entry:
        prints = [i for i, ln in enumerate(block.splitlines()) if "WPATH" in ln]
        checks = [i for i, ln in enumerate(block.splitlines()) if "report_checks" in ln]
        assert prints and checks and max(prints) < min(checks)
    assert (
        "report_checks -from $klt_spath_from(0) -through $klt_spath_thr(0) "
        "-to $klt_wn_end -path_delay $klt_stage_side -group_path_count 1 "
        "-endpoint_path_count 1 "
        "-sort_by_slack -format full -digits 6 "
        "-fields {fanout capacitance slew} } klt_wn_msg" in text
    )
    # the async pins are indexed, not list-scanned once per register pin
    assert "dict set klt_async [get_full_name $klt_p] 1" in text
    assert "dict exists $klt_async [get_full_name $klt_p]" in text
    assert "WSTAGE\\t0\\t$klt_wn_k\\t$klt_stage_side\\tERROR" in text
    assert not re.search(
        r"\b(set_\w*path|set_max|set_min|group_path)\b",
        text.replace("group_path_count", ""),
    )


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
        ("WPATH\t0\tWarn0\tmax\tsetup\t1e-9\tA\tB", "malformed worst path rank"),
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
