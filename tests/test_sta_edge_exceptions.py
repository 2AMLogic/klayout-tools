"""Port- and edge-qualified ``klt sta`` timing exceptions (issue #10036), the
offline halves: the ``multicycle_paths[]`` validator and its qualified
resolution/emission/measurement block, the edge-specific
``constraints.false_path_edges`` validator, emitter and port check, the
response/error text of a qualified entry, and the SDC drift reader's take on
one. The ``run_sta`` integration (stubbed engine) and the pinned-engine
clock-as-data regression live in ``test_sta_edge_exceptions_run.py``; the
#6921 block every unqualified request still generates byte for byte is
covered by ``test_sta_multicycle*.py``."""

from __future__ import annotations

import re

import pytest

from klayout_tools import post_route_sta
from klayout_tools._sta_false_paths import _validate_false_path_edges
from klayout_tools._sta_multicycle import (
    multicycle_lines,
    selector_fields,
    validate_multicycle_paths,
    without_script_lines,
)
from klayout_tools.post_route_sta import PostRouteStaError
from klayout_tools.post_route_sta_io_constraints import _port_check_error_message
from klayout_tools.post_route_sta_multicycle import (
    multicycle_request_error,
    multicycle_response,
    no_timed_path_error,
)
from test_post_route_sta import _BOUNDARY_INPUT_DELAYS, _BOUNDARY_OUTPUT_DELAYS
from test_sdc_check import _block
from test_sta_multicycle import _ENTRY, _MALFORMED_SELECTORS, _mcperr_block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PORT_ENTRY = {
    "from_port": "clk_in",
    "from_edge": "fall",
    "to": "ff_cap",
    "to_edge": "rise",
    "setup": 2,
    "hold": 1,
}


def _lines(entry: dict, mode: str = "measure") -> list[str]:
    return multicycle_lines(
        validate_multicycle_paths({"multicycle_paths": [entry]}), mode=mode
    )


# -- multicycle_paths[]: request validation --------------------------------- #


def test_legacy_entry_normalizes_exactly_as_before():
    (entry,) = validate_multicycle_paths({"multicycle_paths": [_ENTRY]})
    assert entry == {
        "index": 0,
        "from": "ff_fb",
        "through": None,
        "to": "ff_fb",
        "setup": 4,
        "hold": 3,
    }


def test_port_selectors_and_edges_normalize_as_requested():
    (entry,) = validate_multicycle_paths(
        {"multicycle_paths": [{**_PORT_ENTRY, "through": "u_inv/Y"}]}
    )
    assert entry == {"index": 0, "through": "u_inv/Y", **_PORT_ENTRY}
    # wildcard and bus-bit port selectors ride the same bounded grammar
    (entry,) = validate_multicycle_paths(
        {
            "multicycle_paths": [
                {"from_port": "clk*", "to_port": "q[0]", "setup": 1, "hold": 1}
            ]
        }
    )
    assert entry == {
        "index": 0,
        "from_port": "clk*",
        "through": None,
        "to_port": "q[0]",
        "setup": 1,
        "hold": 1,
    }


def test_a_null_qualifier_is_an_absent_one():
    (entry,) = validate_multicycle_paths(
        {
            "multicycle_paths": [
                {**_ENTRY, "from_port": None, "from_edge": None, "to_port": None}
            ]
        }
    )
    assert "from_port" not in entry and "from_edge" not in entry
    assert entry["from"] == "ff_fb"


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({**_ENTRY, "from_port": "clk_in"}, "must not give both from and from_port"),
        ({**_ENTRY, "to_port": "q_out"}, "must not give both to and to_port"),
        ({**_ENTRY, "from": None, "from_port": None}, "[0].from must be a non-empty"),
        (
            {"from": "ff_a", "to_edge": "fall", "setup": 2, "hold": 1},
            "[0].to must be a non-empty",
        ),
        (
            {"from_port": "clk_in", "from_edge": "fall", "setup": 2, "hold": 1},
            "[0].to must be a non-empty",
        ),
        (
            {
                "from_port": "clk_in",
                "to": "ff_b",
                "from_edge": "rising",
                "setup": 2,
                "hold": 1,
            },
            "[0].from_edge must be 'rise' or 'fall' (got 'rising')",
        ),
        (
            {"from": "ff_a", "to": "ff_b", "to_edge": True, "setup": 2, "hold": 1},
            "[0].to_edge must be 'rise' or 'fall' (got True)",
        ),
        ({**_PORT_ENTRY, "rise_from": "x"}, "unknown key(s): rise_from"),
    ],
)
def test_each_side_names_exactly_one_selector_and_a_real_edge(entry, message):
    with pytest.raises(PostRouteStaError, match=re.escape(message)):
        validate_multicycle_paths({"multicycle_paths": [entry]})


@pytest.mark.parametrize("bad_edge", ["", "Rise", "both", 1, [], {}])
@pytest.mark.parametrize("key", ["from_edge", "to_edge"])
def test_edge_must_be_the_string_rise_or_fall(bad_edge, key):
    with pytest.raises(PostRouteStaError, match="must be 'rise' or 'fall'"):
        validate_multicycle_paths({"multicycle_paths": [{**_ENTRY, key: bad_edge}]})


@pytest.mark.parametrize("selector", _MALFORMED_SELECTORS)
@pytest.mark.parametrize("key", ["from_port", "to_port"])
def test_port_selectors_share_the_bounded_selector_grammar(key, selector):
    entry = {k: v for k, v in _ENTRY.items() if k != key.removesuffix("_port")}
    with pytest.raises(PostRouteStaError, match="malformed selector") as excinfo:
        validate_multicycle_paths({"multicycle_paths": [{**entry, key: selector}]})
    assert f"constraints.multicycle_paths[0].{key}" in str(excinfo.value)


def test_edge_error_names_the_entry_index():
    with pytest.raises(PostRouteStaError) as excinfo:
        validate_multicycle_paths(
            {"multicycle_paths": [_ENTRY, {**_PORT_ENTRY, "from_edge": "later"}]}
        )
    assert "constraints.multicycle_paths[1].from_edge" in str(excinfo.value)


# -- multicycle_paths[]: the qualified session block ------------------------ #


def test_unqualified_entries_keep_the_legacy_block_shape():
    text = "\n".join(_lines({**_ENTRY, "through": "u_mux/X"}))
    assert "proc klt_mcp_end_objs {klt_sel} {" in text
    assert (
        "foreach {klt_i klt_from klt_thr klt_to} [list 0 ff_fb u_mux/X ff_fb] {" in text
    )
    assert "lassign [klt_mcp_end_objs $klt_from] klt_regs" in text
    assert 'error "from matched_nothing"' in text
    assert "klt_kind" not in text and "-rise_" not in text and "-fall_" not in text


def test_qualified_block_resolves_ports_and_qualifies_every_selection():
    lines = _lines({**_PORT_ENTRY, "through": "u_inv/Y"})
    text = "\n".join(lines)
    # resolution: a kind-aware resolver with a get_ports branch ...
    assert "proc klt_mcp_end_objs {klt_sel {klt_kind cells}} {" in lines
    assert (
        '    if {$klt_kind eq "port"} { '
        "return [list {} {} [get_ports -quiet $klt_sel]] }" in lines
    )
    # ... and each endpoint's kind, request key and option in the loop list
    assert (
        "foreach {klt_i klt_from klt_fkind klt_fkey klt_fopt klt_thr klt_to klt_tkind "
        "klt_tkey klt_topt} [list "
        "0 clk_in port from_port -fall_from u_inv/Y ff_cap cells to -rise_to] {"
    ) in text
    assert "lassign [klt_mcp_end_objs $klt_from $klt_fkind] klt_regs" in text
    assert 'error "$klt_fkey matched_nothing"' in text
    assert 'error "$klt_tkey unclocked_register ' in text
    # application: the qualifier on both the setup and the hold line
    applied = [ln for ln in lines if ln.startswith("set_multicycle_path")]
    assert applied == [
        "set_multicycle_path 2 -setup -fall_from $klt_mcp_from(0) "
        "-through $klt_mcp_thr(0) -rise_to $klt_mcp_to(0) ;# klt mcp 0",
        "set_multicycle_path 1 -hold -fall_from $klt_mcp_from(0) "
        "-through $klt_mcp_thr(0) -rise_to $klt_mcp_to(0) ;# klt mcp 0",
    ]
    # measurement: the identical qualified selection, both check sides
    for side in ("max", "min"):
        assert (
            f"find_timing_paths -fall_from $klt_mcp_from(0) -through "
            f"$klt_mcp_thr(0) -rise_to $klt_mcp_to(0) -path_delay {side} "
        ) in text
    # the "without" baseline still drops exactly the tagged pair
    without = without_script_lines(lines, 0)
    assert len(without) == len(lines) - 2
    assert not any(ln.startswith("set_multicycle_path") for ln in without)


def test_validate_mode_probes_the_qualified_selection():
    text = "\n".join(_lines(_PORT_ENTRY, mode="validate"))
    assert (
        "set klt_args [list $klt_fopt $klt_mcp_from($klt_i) $klt_topt "
        "$klt_mcp_to($klt_i)]" in text
    )
    assert "no timed path connects the selection" in text
    assert "===KLT_STA_MCP_BEGIN===" not in text


def test_unqualified_entries_ride_along_in_a_qualified_block():
    entries = validate_multicycle_paths(
        {
            "multicycle_paths": [
                _ENTRY,
                {
                    "from": "ff_a",
                    "to": "ff_b",
                    "setup": 2,
                    "hold": 1,
                    "from_edge": "rise",
                },
                {"from_port": "clk_in", "to_port": "q_out", "setup": 2, "hold": 1},
                _PORT_ENTRY,
            ]
        }
    )
    text = "\n".join(multicycle_lines(entries))
    head = next(ln for ln in text.splitlines() if ln.startswith("foreach {"))
    assert (
        "0 ff_fb cells from -from {} ff_fb cells to -to "
        "1 ff_a cells from -rise_from {} ff_b cells to -to "
        "2 clk_in port from_port -from {} q_out port to_port -to "
        "3 clk_in port from_port -fall_from {} ff_cap cells to -rise_to] {"
    ) in head
    applied = [ln for ln in text.splitlines() if ln.startswith("set_multicycle_path")]
    assert applied[0] == (
        "set_multicycle_path 4 -setup -from $klt_mcp_from(0) -to $klt_mcp_to(0) "
        ";# klt mcp 0"
    )
    assert applied[2] == (
        "set_multicycle_path 2 -setup -rise_from $klt_mcp_from(1) -to $klt_mcp_to(1) "
        ";# klt mcp 1"
    )
    assert applied[4] == (
        "set_multicycle_path 2 -setup -from $klt_mcp_from(2) -to $klt_mcp_to(2) "
        ";# klt mcp 2"
    )


def test_selector_fields_echo_the_request_spelling():
    (entry,) = validate_multicycle_paths({"multicycle_paths": [_PORT_ENTRY]})
    assert selector_fields(entry, "from") == {
        "from_port": "clk_in",
        "from_edge": "fall",
    }
    assert selector_fields(entry, "to") == {"to": "ff_cap", "to_edge": "rise"}
    (legacy,) = validate_multicycle_paths({"multicycle_paths": [_ENTRY]})
    assert selector_fields(legacy, "from") == {"from": "ff_fb"}
    assert selector_fields(legacy, "to") == {"to": "ff_fb"}


# -- qualified entries: engine errors and the response record --------------- #


def test_resolution_error_names_a_port_selector():
    message = multicycle_request_error(
        _mcperr_block(
            "MCPERR\t0\tfrom_port matched_nothing",
            "MCPERR\t1\tto_port matched_nothing",
            "MCPERR\t2\tfrom matched_nothing",
        )
    )
    assert message is not None
    assert (
        "constraints.multicycle_paths[0].from_port matches no port in the linked design"
        in message
    )
    assert (
        "constraints.multicycle_paths[1].to_port matches no port in the linked design"
        in message
    )
    assert "constraints.multicycle_paths[2].from matches no register or pin" in message


def test_no_timed_path_error_and_record_carry_the_qualified_selection():
    (entry,) = validate_multicycle_paths({"multicycle_paths": [_PORT_ENTRY]})
    message = no_timed_path_error(entry)
    assert "(from_port 'clk_in' from_edge 'fall' to 'ff_cap' to_edge 'rise')" in message
    (record,) = multicycle_response(
        [entry],
        {
            0: {
                "setup": [(2.9, "ff_cap/D")],
                "hold": [(0.8, "ff_cap/D")],
                "reason": None,
            }
        },
        {
            0: {
                "setup": [(0.9, "ff_cap/D")],
                "hold": [(0.8, "ff_cap/D")],
                "reason": None,
            }
        },
    )
    assert record == {
        "index": 0,
        "from_port": "clk_in",
        "from_edge": "fall",
        "through": None,
        "to": "ff_cap",
        "to_edge": "rise",
        "setup": 2,
        "hold": 1,
        "matched_endpoints": 1,
        "setup_slack_ns": {"with": 2.9, "without": 0.9},
        "hold_slack_ns": {"with": 0.8, "without": 0.8},
    }
    assert "from" not in record
    assert list(record)[:6] == [
        "index",
        "from_port",
        "from_edge",
        "through",
        "to",
        "to_edge",
    ]


# -- constraints.false_path_edges -------------------------------------------- #


def test_false_path_edges_omitted_and_empty_are_none():
    assert _validate_false_path_edges({}) is None
    assert _validate_false_path_edges({"false_path_edges": []}) is None


def test_false_path_edges_keep_request_order_and_accept_the_clock_port():
    rows = [
        {"port": "clk", "edge": "rise"},
        {"edge": "fall", "port": "clk"},
        {"port": "cfg[3]", "edge": "fall"},
    ]
    assert _validate_false_path_edges({"false_path_edges": rows}) == rows
    # the plain list still refuses the clock port: it would untime the design
    with pytest.raises(PostRouteStaError, match="must not name the clock port"):
        post_route_sta._validate_false_path_from({"false_path_from": ["clk"]}, "clk")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("clk_in", "must be a list of {port, edge} objects"),
        (["clk_in"], "[0] must be an object"),
        ([{"port": "a_in"}], "[0].edge must be 'rise' or 'fall' (got None)"),
        ([{"port": "a_in", "edge": "fall", "to": "x"}], "unknown key(s): to"),
        ([{"edge": "fall"}], "[0].port must be a non-empty port-name string"),
        ([{"port": " a_in", "edge": "fall"}], "[0].port must be a non-empty"),
        (
            [{"port": "a\nb", "edge": "fall"}],
            "[0].port 'a\\nb' contains a control",
        ),
        (
            [{"port": "a_in", "edge": "fall"}, {"port": "a_in", "edge": "fall"}],
            "[1] repeats the port and edge pair ('a_in' fall)",
        ),
        (
            [{"port": "a_in", "edge": True}],
            "[0].edge must be 'rise' or 'fall' (got True)",
        ),
        ([{"port": "a_in", "edge": "rising"}], "[0].edge must be 'rise' or 'fall'"),
    ],
)
def test_false_path_edges_rejections(value, message):
    with pytest.raises(PostRouteStaError, match=re.escape(message)):
        _validate_false_path_edges({"false_path_edges": value})


def test_false_path_edge_lines_follow_the_plain_cuts_and_are_port_checked():
    lines = post_route_sta._request_io_delay_lines(
        "clk",
        0.0,
        0.1,
        None,
        None,
        false_path_from=["a_in"],
        false_path_edges=[
            {"port": "a_in", "edge": "rise"},
            {"port": "cfg[3]", "edge": "fall"},
        ],
    )
    assert lines[-3:] == [
        "set_false_path -from [get_ports a_in]",
        "set_false_path -rise_from [get_ports a_in]",
        r"set_false_path -fall_from [get_ports cfg\[3\]]",
    ]
    text = "\n".join(lines)
    assert text.count("false_path_edge a_in {input inout bidirect}") == 1
    assert r"false_path_edge cfg\[3\] {input inout bidirect}" in text
    assert post_route_sta._PORT_CHECK_BEGIN in text
    # nothing emitted, nothing checked, without the field
    for maps in ((None, None), (_BOUNDARY_INPUT_DELAYS, _BOUNDARY_OUTPUT_DELAYS)):
        assert post_route_sta._port_check_lines(*maps, false_path_edges=None) == (
            post_route_sta._port_check_lines(*maps, false_path_edges=[])
        )
    plain = post_route_sta._request_io_delay_lines("clk", 0.0, 0.1, None, None)
    assert (
        post_route_sta._request_io_delay_lines(
            "clk", 0.0, 0.1, None, None, false_path_edges=None
        )
        == plain
    )


def test_false_path_edge_port_check_errors_name_the_field():
    message = _port_check_error_message(
        [
            ("false_path_edge", "q_a", "direction_output"),
            ("false_path_edge", "x", "not_found"),
        ]
    )
    assert message.startswith("constraints.false_path_edges rejected")
    assert (
        "constraints.false_path_edges['q_a']: port direction is 'output', not an input"
        in message
    )
    assert (
        "constraints.false_path_edges['x']: no port with exactly this name" in message
    )


# -- SDC drift: a qualified entry is compared by selector and edge ------------ #


def _drift(tmp_path, sdc_lines, entry):
    (validated,) = validate_multicycle_paths({"multicycle_paths": [entry]})
    return _block(tmp_path, "\n".join(sdc_lines), clocks=[], multicycle=[validated])


_PLAIN_PAIR = [
    "set_multicycle_path -from a -to b -setup 4",
    "set_multicycle_path 3 -hold -from a -to b",
]


def test_sdc_drift_never_matches_an_unqualified_line_to_a_qualified_entry(tmp_path):
    out = _drift(
        tmp_path,
        _PLAIN_PAIR,
        {"from": "a", "to": "b", "setup": 4, "hold": 3, "from_edge": "rise"},
    )
    assert out["status"] == "drift" and out["unchecked"] == []
    assert {(r["sdc_value"], r["request_value"]) for r in out["mismatches"]} == {
        (None, 4),
        (None, 3),
        (4, None),
        (3, None),
    }
    assert {r["subject"] for r in out["mismatches"]} == {"a (rise) -> b", "a -> b"}


def test_sdc_drift_edge_flag_lines_stay_unchecked_without_a_false_absence(tmp_path):
    edged = [
        "set_multicycle_path -rise_from a -to b -setup 4",
        "set_multicycle_path 3 -hold -rise_from a -to b",
    ]
    entry = {"from": "a", "to": "b", "setup": 4, "hold": 3, "from_edge": "rise"}
    out = _drift(tmp_path, edged, entry)
    assert out["status"] == "match" and out["mismatches"] == []
    assert [u["command"] for u in out["unchecked"]] == ["set_multicycle_path"] * 2
    # ... while a qualified entry the SDC lacks entirely is still reported
    absent = _drift(tmp_path, [], entry)
    assert [r["request_value"] for r in absent["mismatches"]] == [4, 3]


def test_sdc_drift_compares_a_port_selector_by_its_name(tmp_path):
    out = _drift(
        tmp_path, _PLAIN_PAIR, {"from_port": "a", "to_port": "b", "setup": 4, "hold": 3}
    )
    assert out["status"] == "match" and out["mismatches"] == []
