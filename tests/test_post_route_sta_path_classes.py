"""`klt sta` `path_classes` (issue #11747): the `constraints.report_path_classes`
request field, the Tcl it adds to a session and the parser of its rows. The
feature lives in `klayout_tools/post_route_sta_path_classes.py`. The response
and its text rendering are in `test_post_route_sta_path_classes_response.py`;
the real-engine checks are in `test_post_route_sta_path_classes_run.py`.

The stubbed-engine rows below are OpenROAD 26Q3-1510 output for a
`report_path_classes` request on
`tests/fixtures/sta_path_classes/classes.v` at `tt_025C_1v80` (a 2 ns clock,
0.1 ns of input and output delay, a 0.5 ns arrival on the reset), replayed
behind the boundary capture `test_post_route_sta.py` uses.
"""

from __future__ import annotations

import pytest

from klayout_tools import post_route_sta, post_route_sta_path_classes
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_path_classes import (
    _PATH_CLASSES_BEGIN,
    _PATH_CLASSES_END,
    CLASSES,
    OUTSIDE,
)
from klayout_tools.post_route_sta_register_nets import REGISTER_NET_FIELDS
from test_post_route_sta import _setup_verilog_success_env

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BEGIN, _END = f'puts "{_PATH_CLASSES_BEGIN}"', f'puts "{_PATH_CLASSES_END}"'

#: Engine order: per side, one COUNT row per class with its PATH row when it
#: timed anything, then the complement and the cross-check totals.
_ROWS = (
    "COUNT\treg_to_reg\tmax\t1\t1\t0",
    "PATH\treg_to_reg\tmax\tsetup\t1.5409811204847301e-9\tff_a/Q\tff_b/D",
    "COUNT\tinput_to_reg\tmax\t1\t1\t0",
    "PATH\tinput_to_reg\tmax\tsetup\t1.7987513700745694e-9\td_in\tff_a/D",
    "COUNT\tinput_to_async\tmax\t1\t1\t0",
    "PATH\tinput_to_async\tmax\trecovery\t1.7282684172670315e-9\trst_n\tff_b/RESET_B",
    "COUNT\treg_to_output\tmax\t1\t1\t0",
    "PATH\treg_to_output\tmax\toutput setup\t1.5878934833679637e-9\tff_b/Q\tq",
    "OUTSIDE\tmax\t0\t0",
    "TOTAL\tmax\t4\t4\t0",
    "COUNT\treg_to_reg\tmin\t1\t1\t0",
    "PATH\treg_to_reg\tmin\thold\t3.8926584178256007e-10\tff_a/Q\tff_b/D",
    "COUNT\tinput_to_reg\tmin\t1\t1\t0",
    "PATH\tinput_to_reg\tmin\thold\t1.2771735058425548e-10\td_in\tff_a/D",
    "COUNT\tinput_to_async\tmin\t1\t1\t0",
    "PATH\tinput_to_async\tmin\tremoval\t2.0440893422346562e-10\trst_n\tff_b/RESET_B",
    "COUNT\treg_to_output\tmin\t1\t1\t0",
    "PATH\treg_to_output\tmin\toutput hold\t3.7212755099602646e-10\tff_b/Q\tq",
    "OUTSIDE\tmin\t0\t0",
    "TOTAL\tmin\t4\t4\t0",
)


def _block(*lines: str) -> str:
    return "\n".join([_PATH_CLASSES_BEGIN, *lines, _PATH_CLASSES_END, ""])


def _with_count(row: str) -> tuple[str, ...]:
    """`_ROWS` with the `reg_to_reg` setup-side COUNT row replaced by `row`."""
    return tuple(row if line == _ROWS[0] else line for line in _ROWS)


def _path(check_type: str, startpoint: str, endpoint: str, slack_ns: float) -> dict:
    return {
        "check_type": check_type,
        "engine_check_role": check_type.replace("_", " "),
        "startpoint": startpoint,
        "endpoint": endpoint,
        **REGISTER_NET_FIELDS,
        "slack_ns": slack_ns,
    }


def _side(timed: int, violating: int, worst: dict | None, reachable=None) -> dict:
    record = {} if reachable is None else {"reachable_endpoints": reachable}
    return {
        **record,
        "timed_endpoints": timed,
        "violating_endpoints": violating,
        "worst_path": worst,
    }


#: The response `_ROWS` parses into.
_EXPECTED = {
    "status": "ok",
    "reason": None,
    "reg_to_reg": {
        "setup": _side(1, 0, _path("setup", "ff_a/Q", "ff_b/D", 1.54098), 1),
        "hold": _side(1, 0, _path("hold", "ff_a/Q", "ff_b/D", 0.38927), 1),
    },
    "input_to_reg": {
        "setup": _side(1, 0, _path("setup", "d_in", "ff_a/D", 1.79875), 1),
        "hold": _side(1, 0, _path("hold", "d_in", "ff_a/D", 0.12772), 1),
    },
    "input_to_async": {
        "setup": _side(1, 0, _path("recovery", "rst_n", "ff_b/RESET_B", 1.72827), 1),
        "hold": _side(1, 0, _path("removal", "rst_n", "ff_b/RESET_B", 0.20441), 1),
    },
    "reg_to_output": {
        "setup": _side(1, 0, _path("output_setup", "ff_b/Q", "q", 1.58789), 1),
        "hold": _side(1, 0, _path("output_hold", "ff_b/Q", "q", 0.37213), 1),
    },
    "outside_classes": {
        "setup": _side(0, 0, None),
        "hold": _side(0, 0, None),
    },
}


# -- request field ----------------------------------------------------------- #


@pytest.mark.parametrize(
    ("constraints", "expected"),
    [
        ({}, False),
        ({"report_path_classes": False}, False),
        ({"report_path_classes": True}, True),
    ],
)
def test_report_path_classes_defaults_to_false(constraints, expected):
    assert post_route_sta._validate_path_classes(constraints) is expected


@pytest.mark.parametrize("value", [None, "true", "false", 1, 0, 0.0, [], {}, [True]])
def test_report_path_classes_rejects_every_non_boolean(value):
    with pytest.raises(
        PostRouteStaError, match="report_path_classes must be a boolean"
    ):
        post_route_sta._validate_path_classes({"report_path_classes": value})


@pytest.mark.parametrize("value", ["yes", None])
def test_run_sta_report_path_classes_non_boolean_is_a_request_error(
    tmp_path, monkeypatch, value
):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "report_path_classes": value,
        },
    )

    with pytest.raises(
        PostRouteStaError, match="report_path_classes must be a boolean"
    ):
        run_sta(request_path)


# -- Tcl --------------------------------------------------------------------- #


def test_path_class_lines_emit_nothing_unless_requested():
    assert post_route_sta._path_class_lines(False) == []


def test_path_class_lines_guard_every_empty_engine_query():
    """The engine refuses an empty `-from` and crashes outright on an empty
    `get_fanout`, so each query sits behind a non-empty test, and a
    register-free or port-free design asks nothing rather than failing."""
    lines = post_route_sta._path_class_lines(True)
    script = "\n".join(lines)

    assert lines[0] == _BEGIN and lines[-1] == _END
    assert lines[1] == "if {[catch {"
    assert lines[-4:] == [
        "} klt_pc_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_pc_error]"',
        "}",
        _END,
    ]
    # One handler for the whole block: a failed lookup is never swallowed.
    assert script.count("catch") == 1
    fanout = next(i for i, line in enumerate(lines) if "get_fanout -from" in line)
    assert [line.strip() for line in lines[fanout - 2 : fanout]] == [
        "if {[llength $klt_pc_classes] > 0",
        "&& [llength $klt_pc_starts($klt_pc_launch)] > 0} {",
    ]
    assert script.count("get_fanout") == 1
    query = next(
        i
        for i, line in enumerate(lines)
        if "foreach klt_pe [find_timing_paths -from" in line
    )
    assert lines[query - 3 : query] == [
        "            if {[llength $klt_pc_starts($klt_pc_launch)] == 0} {",
        "                continue",
        "            }",
    ]
    # One query per launch kind (the loop) and the unqualified one.
    assert script.count("find_timing_paths") == 2
    assert script.count("-group_path_count 1000000000 -endpoint_path_count 1") == 2
    assert "-group_path_count 1 " not in script


def test_path_class_lines_query_each_launch_kind_by_its_start_set():
    script = "\n".join(post_route_sta._path_class_lines(True))

    assert "set klt_pc_starts(port) [all_inputs -no_clocks]" in script
    assert "set klt_pc_starts(reg) [all_registers -output]" in script
    # The clock ports are the inputs `-no_clocks` leaves out.
    assert "set klt_pc_sources [all_inputs]" in script
    assert "lappend klt_pc_starts(clock) $klt_pc_pin" in script
    # So are the other clock sources: a generated clock's internal pin.
    assert "[get_property $klt_pc_clock sources]" in script
    assert (
        "{port {input_to_reg input_to_async} reg {reg_to_reg reg_to_output} clock {}}"
    ) in script
    assert "foreach klt_pc_launch {port reg clock} {" in script
    assert "set klt_pc_ends(reg_to_reg) [all_registers -data]" in script
    assert "set klt_pc_ends(input_to_async) [all_registers -async]" in script
    assert "set klt_pc_ends(reg_to_output) [all_outputs]" in script
    # The data pins minus the asynchronous ones: the engine lists both under
    # `-data`, and a reset pin must not count as a data capture.
    assert "if {![dict exists $klt_pc_async [get_full_name $klt_pc_pin]]} {" in script
    # A path's launch kind is the query that returned it, not a later lookup.
    assert "get_cells" not in script and "is_top_level_port" not in script
    # A row is formatted while its path end is alive, in the worst-path row's
    # own columns, with the pins noted so the register-net fields resolve.
    assert (
        script.count('"PATH\\t$klt_pc_bucket\\t$klt_pc_side\\t[$klt_pe check_role]\\t')
        == 1
    )
    assert script.count("klt_note_path_pins $klt_pe") == 1
    assert "get_ports" not in script and "report_checks" not in script


# -- parser ------------------------------------------------------------------ #


def test_path_class_block_reads_every_class_and_the_complement():
    block = post_route_sta_path_classes._path_class_block(_block(*_ROWS))

    assert block == _EXPECTED
    assert list(block) == ["status", "reason", *CLASSES, OUTSIDE]
    # The worst path is the `worst_paths_by_group` row: the same keys in the
    # same order, under the same check-type spelling.
    assert list(block["reg_to_reg"]["setup"]["worst_path"]) == list(
        block["input_to_reg"]["setup"]["worst_path"]
    )
    assert block["reg_to_output"]["setup"]["worst_path"]["check_type"] == "output_setup"
    # Only a class carries a reachable count.
    assert "reachable_endpoints" not in block[OUTSIDE]["setup"]


def test_path_class_block_ignores_engine_chatter_between_rows():
    block = post_route_sta_path_classes._path_class_block(
        _block("[WARNING STA-0471] no valid objects specified for -from.", *_ROWS)
    )

    assert block == _EXPECTED


def test_path_class_block_keeps_a_violating_complement_and_its_worst_path():
    """A clock gate `all_registers` omits: nothing of the four classes, so
    the hold violator is disclosed under `outside_classes`."""
    rows = (
        "COUNT\treg_to_reg\tmax\t0\t0\t0",
        "COUNT\tinput_to_reg\tmax\t3\t3\t0",
        "PATH\tinput_to_reg\tmax\tsetup\t1.7987513700745694e-9\td_in\tff1/D",
        "COUNT\tinput_to_async\tmax\t0\t0\t0",
        "COUNT\treg_to_output\tmax\t1\t1\t0",
        "PATH\treg_to_output\tmax\toutput setup\t1.6384850143325025e-9\tff2/Q\tq",
        "OUTSIDE\tmax\t2\t0",
        "PATH\toutside_classes\tmax\tsetup\t1.5883434567598442e-9\tff1/Q\tu_icg/GATE",
        "TOTAL\tmax\t6\t6\t0",
        "COUNT\treg_to_reg\tmin\t0\t0\t0",
        "COUNT\tinput_to_reg\tmin\t3\t3\t0",
        "PATH\tinput_to_reg\tmin\thold\t1.2771735058425548e-10\td_in\tff1/D",
        "COUNT\tinput_to_async\tmin\t0\t0\t0",
        "COUNT\treg_to_output\tmin\t1\t1\t0",
        "PATH\treg_to_output\tmin\toutput hold\t3.5845887369490015e-10\tff2/Q\tq",
        "OUTSIDE\tmin\t2\t1",
        "PATH\toutside_classes\tmin\tclock gating hold\t-7.2305e-10\tff1/Q\tu_and/B",
        "TOTAL\tmin\t6\t6\t0",
    )

    block = post_route_sta_path_classes._path_class_block(_block(*rows))

    assert (block["status"], block["reason"]) == ("ok", None)
    assert block[OUTSIDE]["setup"] == _side(
        2, 0, _path("setup", "ff1/Q", "u_icg/GATE", 1.58834)
    )
    assert block[OUTSIDE]["hold"] == _side(
        2, 1, _path("clock_gating_hold", "ff1/Q", "u_and/B", -0.72305)
    )
    assert block["reg_to_reg"] == {
        "setup": _side(0, 0, None, 0),
        "hold": _side(0, 0, None, 0),
    }


def test_path_class_block_reads_a_cut_path_as_reachable_but_untimed():
    rows = tuple(
        row.replace(
            "COUNT\tinput_to_reg\tmax\t1\t1\t0", "COUNT\tinput_to_reg\tmax\t1\t0\t0"
        )
        .replace(
            "COUNT\tinput_to_reg\tmin\t1\t1\t0", "COUNT\tinput_to_reg\tmin\t1\t0\t0"
        )
        .replace("TOTAL\tmax\t4\t4\t0", "TOTAL\tmax\t3\t3\t0")
        .replace("TOTAL\tmin\t4\t4\t0", "TOTAL\tmin\t3\t3\t0")
        for row in _ROWS
        if not row.startswith("PATH\tinput_to_reg")
    )

    block = post_route_sta_path_classes._path_class_block(_block(*rows))

    assert block["status"] == "ok"
    assert block["input_to_reg"] == {
        "setup": _side(0, 0, None, 1),
        "hold": _side(0, 0, None, 1),
    }


@pytest.mark.parametrize(
    ("stdout", "reason"),
    [
        ("no markers here", "path-class records absent from engine output"),
        (_block("ERROR\tSTA-0511"), "engine path-class introspection failed: STA-0511"),
        (
            _block(*_with_count("COUNT\treg_to_reg\tmax\t1\tone\t0")),
            "malformed path-class reachable/timed/violating count: ",
        ),
        (
            _block(_ROWS[0], "OUTSIDE\tmax\t-1\t0"),
            "malformed path-class timed/violating count: ",
        ),
        (
            _block(_ROWS[0], "TOTAL\tmax\t4\t4"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[0], "TOTAL\tmax\tfour\t4\t4"),
            "malformed path-class timed/covered/missed count: ",
        ),
        (
            _block(*_with_count("COUNT\treg_to_reg")),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[0], "COUNT\toutside_classes\tmax\t1\t1\t0"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[0], "COUNT\tbogus\tmax\t1\t1\t0"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[0], "COUNT\treg_to_reg\tsideways\t1\t1\t0"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[0], "OUTSIDE\treg_to_reg\tmax\t1\t1\t0"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[1], "PATH\treg_to_reg\tmax\tsetup\tsoon\tff_a/Q\tff_b/D"),
            "malformed path-class slack: ",
        ),
        (
            _block(_ROWS[1], "PATH\treg_to_reg\tsideways\tsetup\t1e-9\tff_a/Q\tff_b/D"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[1], "PATH\treg_to_reg\tmax\tsetup\t1e-9\tff_a/Q"),
            "malformed path-class record: ",
        ),
        (
            _block(_ROWS[1], "PATH\tbogus\tmax\tsetup\t1e-9\tff_a/Q\tff_b/D"),
            "malformed path-class record: ",
        ),
        (_block(*_ROWS[:-1]), "path-class records incomplete: no total for min"),
        (
            _block(
                *(row for row in _ROWS if row != "COUNT\tinput_to_async\tmin\t1\t1\t0")
            ),
            "path-class records incomplete: no count for input_to_async/min",
        ),
        (
            _block(
                *(
                    row
                    for row in _ROWS
                    if not row.startswith("PATH\treg_to_output\tmin")
                )
            ),
            "path-class records incomplete: reg_to_output/min has a timed "
            "endpoint but no worst path",
        ),
        (
            _block(
                *_ROWS, "PATH\toutside_classes\tmax\tsetup\t1e-9\tu_icg/GATE\tff2/CLK"
            ),
            "path-class records incomplete: outside_classes/max has a worst "
            "path but no timed endpoint",
        ),
        (_block(*_ROWS, _ROWS[0]), "duplicate path-class record: "),
        (_block(*_ROWS, "TOTAL\tmax\t4\t4\t0"), "duplicate path-class record: "),
        (_block(*_ROWS, _ROWS[1]), "duplicate path-class record: "),
        (
            _block(*_with_count("COUNT\treg_to_reg\tmax\t1\t\u00b2\t0")),
            "malformed path-class reachable/timed/violating count: ",
        ),
        (
            _block(*_with_count("COUNT\treg_to_reg\tmax\t1\t" + "9" * 5000 + "\t0")),
            "malformed path-class reachable/timed/violating count: ",
        ),
        (
            _block(*_with_count("COUNT\treg_to_reg\tmax\t0\t0\t1")),
            "impossible path-class violating count: ",
        ),
        (
            _block(_ROWS[0], "OUTSIDE\tmax\t1\t2"),
            "impossible path-class violating count: ",
        ),
    ],
)
def test_path_class_block_is_unavailable_and_never_partial(stdout, reason):
    block = post_route_sta_path_classes._path_class_block(stdout)

    assert block["status"] == "unavailable"
    assert block["reason"] is not None and block["reason"].startswith(reason)
    keys = {"timed_endpoints", "violating_endpoints", "worst_path"}
    for name in (*CLASSES, OUTSIDE):
        for side in ("setup", "hold"):
            record = block[name][side]
            expected = keys | ({"reachable_endpoints"} if name != OUTSIDE else set())
            assert set(record) == expected, (name, side)
            assert all(value is None for value in record.values()), (name, side)


def _retotal(**sides: str) -> tuple[str, ...]:
    """`_ROWS` with the TOTAL row of each named side replaced."""
    return tuple(
        sides.get(row.split("\t")[1], row) if row.startswith("TOTAL") else row
        for row in _ROWS
    )


@pytest.mark.parametrize(
    ("stdout", "reason"),
    [
        (
            _block(*_retotal(max="TOTAL\tmax\t3\t4\t0")),
            "setup: the launch queries timed 4 endpoints and missed 0 of the 3",
        ),
        (
            _block(*_retotal(min="TOTAL\tmin\t4\t4\t1")),
            "hold: the launch queries timed 4 endpoints and missed 1 of the 4",
        ),
        (
            _block(
                *(
                    row.replace(
                        "COUNT\treg_to_reg\tmin\t1\t1\t0",
                        "COUNT\treg_to_reg\tmin\t0\t1\t0",
                    )
                    for row in _ROWS
                )
            ),
            "reg_to_reg.hold: 1 endpoints timed exceed 0 reachable",
        ),
    ],
)
def test_path_class_block_reports_the_engine_disagreeing_with_itself(stdout, reason):
    block = post_route_sta_path_classes._path_class_block(stdout)

    assert block["status"] == "inconsistent"
    assert block["reason"] is not None and reason in block["reason"]
    # The engine's own figures are still reported.
    assert block["reg_to_reg"]["setup"] == _EXPECTED["reg_to_reg"]["setup"]
