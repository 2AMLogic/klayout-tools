"""Clock propagation evidence from latency reports and clock-sink counts."""

from __future__ import annotations

import pytest

from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_clock_propagation as clock_propagation

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_parse_clock_latency_sinks_max_and_sample():
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "Clock clk",
            "rise -> rise",
            "    min     max",
            "0.000000 0.000000 source latency",
            "0.302855         network latency ff/CLK",
            "        0.302855 network latency ff/CLK",
            "---------------",
            "0.302855 0.302855 latency",
            "        0.000000 skew",
            "",
            "fall -> fall",
            "    min     max",
            "0.000000 0.000000 source latency",
            "0.335104         network latency ff/CLK",
            "        0.335104 network latency ff/CLK",
            "---------------",
            "0.335104 0.335104 latency",
            "        0.000000 skew",
            "",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"',
            "KLT_STA_CLOCK_SINK_COUNT 1",
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_END}"',
        ]
    )

    evidence = post_route_sta._parse_clock_latency(stdout, "clk")

    assert evidence == {
        "clock_sinks": 1,
        "max_network_latency_ns": 0.335104,
        "clock_sinks_sample": ["ff/CLK"],
    }


def test_parse_clock_latency_count_exceeds_latency_report_pins():
    """Issue #7417's reported harm, fixed: the latency report names only
    the min-/max-latency pin per transition table, so on a real tree its
    distinct-pin count (2 here) under-reports the sink count. With the
    engine-queried count marker present, `clock_sinks` is that count --
    while `clock_sinks_sample` still echoes just the report-named pins."""
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "Clock clk",
            "rise -> rise",
            "    min     max",
            "0.206505         network latency ff2/CLK",
            "        0.312403 network latency ff1/CLK",
            "---------------",
            "0.206505 0.312403 latency",
            "        0.105898 skew",
            "",
            "fall -> fall",
            "    min     max",
            "0.223682         network latency ff2/CLK",
            "        0.342710 network latency ff1/CLK",
            "---------------",
            "0.223682 0.342710 latency",
            "        0.119028 skew",
            "",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"',
            "KLT_STA_CLOCK_SINK_COUNT 517",
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_END}"',
        ]
    )

    evidence = post_route_sta._parse_clock_latency(stdout, "clk")

    assert evidence["clock_sinks"] == 517
    assert evidence["clock_sinks_sample"] == ["ff2/CLK", "ff1/CLK"]
    assert evidence["max_network_latency_ns"] == 0.34271


def test_parse_clock_latency_rows_without_count_marker_is_unknown():
    """The #7417 bug's exact shape: a latency dump with rows but no
    sink-count block (an older capture/stub) must not fall back to the
    distinct-pin count -- that number under-reports every real tree."""
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "Clock clk",
            "0.206505         network latency ff2/CLK",
            "        0.312403 network latency ff1/CLK",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
        ]
    )

    evidence = post_route_sta._parse_clock_latency(stdout, "clk")

    assert evidence["clock_sinks"] is None
    assert evidence["max_network_latency_ns"] == 0.312403
    assert evidence["clock_sinks_sample"] == ["ff2/CLK", "ff1/CLK"]


@pytest.mark.parametrize(
    "count_row",
    [
        "KLT_STA_CLOCK_SINK_COUNT_ERROR get_clocks did not name exactly one clock",
        "KLT_STA_CLOCK_SINK_COUNT not-a-number",
        "engine banner noise the markers can bracket",
    ],
)
def test_parse_clock_latency_count_query_failed_is_unknown(count_row):
    """A `catch`-swallowed failure (no `all_registers` on the build, the
    exactly-one-clock guard firing) or a malformed count row leaves no
    parseable count -- unknown, never a fabricated number and never the
    latency report's distinct-pin count (rows are present here)."""
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "Clock clk",
            "0.206505         network latency ff2/CLK",
            "        0.312403 network latency ff1/CLK",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"',
            count_row,
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_END}"',
        ]
    )

    evidence = post_route_sta._parse_clock_latency(stdout, "clk")

    assert evidence["clock_sinks"] is None
    assert evidence["clock_sinks_sample"] == ["ff2/CLK", "ff1/CLK"]


def test_parse_clock_latency_dedupes_sinks_and_caps_sample():
    lines = [f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"', "Clock clk"]
    for i in range(post_route_sta._CLOCK_SINK_SAMPLE_LIMIT + 5):
        lines.append(f"0.0{i}         network latency ff{i}/CLK")
    lines += [
        "        0.990000 network latency ff1/CLK",  # max col of an early sink
        f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
        f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"',
        "KLT_STA_CLOCK_SINK_COUNT 1000",
        f'puts "{post_route_sta._CLOCK_SINK_COUNT_END}"',
    ]

    evidence = post_route_sta._parse_clock_latency("\n".join(lines), "clk")

    # The count is the engine-queried number, not the report's distinct
    # pins (which is 26 here) nor the capped sample length.
    assert evidence["clock_sinks"] == 1000
    assert len(evidence["clock_sinks_sample"]) == (
        post_route_sta._CLOCK_SINK_SAMPLE_LIMIT
    )
    assert evidence["clock_sinks_sample"][0] == "ff0/CLK"
    assert evidence["max_network_latency_ns"] == 0.99


def test_parse_clock_latency_ignores_other_clock_sections():
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "Clock other",
            "1.000000         network latency x/CLK",
            "Clock clk",
            "0.200000         network latency ff/CLK",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"',
            "KLT_STA_CLOCK_SINK_COUNT 1",
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_END}"',
        ]
    )

    evidence = post_route_sta._parse_clock_latency(stdout, "clk")

    assert evidence == {
        "clock_sinks": 1,
        "max_network_latency_ns": 0.2,
        "clock_sinks_sample": ["ff/CLK"],
    }


@pytest.mark.parametrize(
    "count_lines",
    [
        [
            post_route_sta._CLOCK_SINK_COUNT_BEGIN,
            "KLT_STA_CLOCK_SINK_COUNT_ERROR unavailable",
            post_route_sta._CLOCK_SINK_COUNT_END,
        ],
        [
            post_route_sta._CLOCK_SINK_COUNT_BEGIN,
            "KLT_STA_CLOCK_SINK_COUNT unreadable",
            post_route_sta._CLOCK_SINK_COUNT_END,
        ],
        [post_route_sta._CLOCK_SINK_COUNT_BEGIN, "KLT_STA_CLOCK_SINK_COUNT 4"],
        [post_route_sta._CLOCK_SINK_COUNT_END],
    ],
    ids=["query-error", "bad-count", "missing-end", "missing-begin"],
)
def test_empty_latency_section_with_unusable_sink_count_is_unknown(count_lines):
    stdout = "\n".join(
        [
            post_route_sta._CLOCK_LATENCY_BEGIN,
            "Clock clk",
            post_route_sta._CLOCK_LATENCY_END,
            *count_lines,
        ]
    )
    assert post_route_sta._parse_clock_latency(stdout, "clk")["clock_sinks"] is None


def test_parse_clock_latency_count_zero_with_empty_section_is_zero():
    """The tree-less contract through the count query itself (a clock the
    engine says reaches zero register clock pins), live-verified shape."""
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "Clock clk",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"',
            "KLT_STA_CLOCK_SINK_COUNT 0",
            f'puts "{post_route_sta._CLOCK_SINK_COUNT_END}"',
        ]
    )

    evidence = post_route_sta._parse_clock_latency(stdout, "clk")

    assert evidence == {
        "clock_sinks": 0,
        "max_network_latency_ns": None,
        "clock_sinks_sample": [],
    }


def test_parse_clock_latency_missing_block_is_unknown():
    evidence = post_route_sta._parse_clock_latency("no markers here", "clk")

    assert evidence == {
        "clock_sinks": None,
        "max_network_latency_ns": None,
        "clock_sinks_sample": [],
    }


def test_parse_clock_latency_error_text_is_unknown():
    """A `catch`-swallowed command failure (e.g. an OpenSTA build without
    `report_clock_latency`) leaves the command's error text inside the
    markers and no `Clock <name>` section -- unknown, never a fabricated
    sink count."""
    stdout = "\n".join(
        [
            f'puts "{post_route_sta._CLOCK_LATENCY_BEGIN}"',
            "invalid command name report_clock_latency",
            f'puts "{post_route_sta._CLOCK_LATENCY_END}"',
        ]
    )

    assert post_route_sta._parse_clock_latency(stdout, "clk") == {
        "clock_sinks": None,
        "max_network_latency_ns": None,
        "clock_sinks_sample": [],
    }


# -- per-clock evidence (issue #10480) --------------------------------------#

_FIELDS = ("clock_sinks", "max_network_latency_ns", "clock_sinks_sample")
_COUNT = "KLT_STA_CLOCK_SINK_COUNT"
_TWO_TREES = {
    "clk_a": [("0.110000", "ffa/CLK")],
    "clk_b": [("0.450000", "ffb1/CLK"), ("0.300000", "ffb2/CLK")],
}
_CLK_A = {
    "clock_sinks": 12,
    "max_network_latency_ns": 0.11,
    "clock_sinks_sample": ["ffa/CLK"],
}
_CLK_B = {
    "clock_sinks": 4,
    "max_network_latency_ns": 0.45,
    "clock_sinks_sample": ["ffb1/CLK", "ffb2/CLK"],
}


def _session_stdout(sections: dict, count_rows: dict[int, str]) -> str:
    """One session's evidence: a `Clock <name>` latency section per key of
    *sections* (one min-column row per `(latency, pin)`), then one sink-count
    block per declaration index in *count_rows*."""
    lines = [post_route_sta._CLOCK_LATENCY_BEGIN]
    for name, rows in sections.items():
        lines.append(f"Clock {name}")
        lines += [f"{latency}         network latency {pin}" for latency, pin in rows]
    lines.append(post_route_sta._CLOCK_LATENCY_END)
    for index, row in count_rows.items():
        begin, end = clock_propagation.sink_count_markers(index)
        lines += [begin, row, end]
    return "\n".join(lines)


def test_port_clocks_lists_the_port_clocks_primary_first():
    """The `by_clock` keys: the names `clock_targets.clocks[].port` echoes.
    Generated and virtual clocks are not port clocks and are not listed."""
    extras = {
        "clocks": [{"port": "clk_b", "period_ns": 33.0}],
        "groups": [["clk_a"], ["clk_b"]],
        "generated_clocks": [{"name": "div2"}],
        "virtual_clocks": [{"name": "ext", "period_ns": 83.333}],
    }
    assert clock_propagation.port_clocks("clk", None) == ["clk"]
    assert clock_propagation.port_clocks("clk_a", extras) == ["clk_a", "clk_b"]


def test_evidence_lines_count_each_port_clock_under_its_declaration_index():
    """One count block per port clock, in declaration order. The primary's
    block is the #7417 block verbatim, so a single-clock session's Tcl is
    unchanged; a later clock runs the same query under markers carrying its
    declaration index (never its name)."""
    primary = post_route_sta._clock_sink_count_lines("clk_a")
    later = post_route_sta._clock_sink_count_lines("clk_b", 1)

    assert clock_propagation.evidence_lines(["clk_a"]) == [
        *post_route_sta._clock_latency_lines(),
        *primary,
    ]
    assert clock_propagation.evidence_lines(["clk_a", "clk_b"]) == [
        *post_route_sta._clock_latency_lines(),
        *primary,
        *later,
    ]
    assert primary[0] == f'puts "{post_route_sta._CLOCK_SINK_COUNT_BEGIN}"'
    assert later[0] == 'puts "===KLT_STA_CLOCK_SINK_COUNT_1_BEGIN==="'
    assert later[-1] == 'puts "===KLT_STA_CLOCK_SINK_COUNT_1_END==="'
    assert later[1:-1] == post_route_sta._clock_sink_count_lines("clk_b")[1:-1]
    assert "set klt_sink_clks [get_clocks clk_b]" in later[2]


def test_response_block_reports_each_clock_its_own_count_and_latency():
    stdout = _session_stdout(_TWO_TREES, {0: f"{_COUNT} 12", 1: f"{_COUNT} 4"})

    block = clock_propagation.response_block(stdout, ["clk_a", "clk_b"])

    assert block == {
        "clock": "clk_a",
        **_CLK_A,
        "by_clock": {"clk_a": _CLK_A, "clk_b": _CLK_B},
    }
    assert list(block) == ["clock", *_FIELDS, "by_clock"]


def test_response_block_by_clock_is_independent_of_declaration_order():
    """Swapping the two clocks swaps the declaration indices their count
    blocks carry: `by_clock` is unchanged, and only `clock` and the three
    top-level fields follow the new primary."""
    forward = clock_propagation.response_block(
        _session_stdout(_TWO_TREES, {0: f"{_COUNT} 12", 1: f"{_COUNT} 4"}),
        ["clk_a", "clk_b"],
    )
    swapped = clock_propagation.response_block(
        _session_stdout(_TWO_TREES, {0: f"{_COUNT} 4", 1: f"{_COUNT} 12"}),
        ["clk_b", "clk_a"],
    )

    assert swapped["by_clock"] == forward["by_clock"]
    assert (forward["clock"], swapped["clock"]) == ("clk_a", "clk_b")
    for block in (forward, swapped):
        assert {key: block[key] for key in _FIELDS} == block["by_clock"][block["clock"]]


@pytest.mark.parametrize(
    ("count_rows", "expected"),
    [
        ({0: f"{_COUNT} 12", 1: f"{_COUNT}_ERROR unavailable"}, (12, None)),
        ({0: f"{_COUNT}_ERROR unavailable", 1: f"{_COUNT} 4"}, (None, 4)),
        ({0: f"{_COUNT} 12"}, (12, None)),
        ({1: f"{_COUNT} 4"}, (None, 4)),
    ],
    ids=["later-errored", "primary-errored", "later-missing", "primary-missing"],
)
@pytest.mark.parametrize("sections", [_TWO_TREES, {"clk_a": [], "clk_b": []}])
def test_response_block_count_without_a_result_is_unknown_for_that_clock_only(
    sections, count_rows, expected
):
    """A failed query, or a stdout holding fewer count results than clocks,
    leaves that clock's count unknown and never moves a surviving count onto
    a different clock -- including when the absent block is the first one,
    and when the latency section is a bare header (which only a stdout with
    no count markers at all may read as zero sinks)."""
    block = clock_propagation.response_block(
        _session_stdout(sections, count_rows), ["clk_a", "clk_b"]
    )

    counts = tuple(block["by_clock"][name]["clock_sinks"] for name in block["by_clock"])
    assert counts == expected
    assert block["clock_sinks"] == expected[0]


def test_response_block_zero_sink_clock_leaves_the_other_clock_alone():
    stdout = _session_stdout(
        {"clk_a": _TWO_TREES["clk_a"], "clk_b": []},
        {0: f"{_COUNT} 12", 1: f"{_COUNT} 0"},
    )

    by_clock = clock_propagation.response_block(stdout, ["clk_a", "clk_b"])["by_clock"]

    assert by_clock["clk_a"] == _CLK_A
    assert by_clock["clk_b"] == {
        "clock_sinks": 0,
        "max_network_latency_ns": None,
        "clock_sinks_sample": [],
    }


def test_response_block_single_clock_adds_only_clock_and_by_clock():
    stdout = _session_stdout({"clk": _TWO_TREES["clk_b"]}, {0: f"{_COUNT} 4"})
    legacy = post_route_sta._parse_clock_latency(stdout, "clk")

    block = clock_propagation.response_block(stdout, ["clk"])

    assert legacy == _CLK_B
    assert block == {"clock": "clk", **legacy, "by_clock": {"clk": legacy}}


def test_response_block_keys_a_bus_bit_clock_name_verbatim():
    stdout = _session_stdout(
        {"clk[0]": _TWO_TREES["clk_a"], "clk[1]": _TWO_TREES["clk_b"]},
        {0: f"{_COUNT} 12", 1: f"{_COUNT} 4"},
    )

    block = clock_propagation.response_block(stdout, ["clk[0]", "clk[1]"])

    assert block["clock"] == "clk[0]"
    assert block["by_clock"] == {"clk[0]": _CLK_A, "clk[1]": _CLK_B}


@pytest.mark.parametrize(
    ("rows", "clock_sinks"),
    [([], 0), (_TWO_TREES["clk_a"], None)],
    ids=["bare-header", "rows"],
)
def test_response_block_legacy_stdout_keeps_the_marker_less_fallback(rows, clock_sinks):
    """A capture older than the #7417 count query has no count markers: a
    bare section header still reads as zero sinks, rows as unknown."""
    block = clock_propagation.response_block(
        _session_stdout({"clk": rows}, {}), ["clk"]
    )

    assert block["clock_sinks"] == clock_sinks
    assert block["by_clock"]["clk"]["clock_sinks"] == clock_sinks


@pytest.mark.parametrize(
    ("sections", "clocks", "expected"),
    [
        ({"clk_a": [], "clk_b": []}, ["clk_a", "clk_b"], {"clk_a": 0, "clk_b": None}),
        ({"clk_a": [], "clk_b": []}, ["clk_b", "clk_a"], {"clk_b": 0, "clk_a": None}),
        (
            {"clk_a": _TWO_TREES["clk_a"], "clk_b": []},
            ["clk_a", "clk_b"],
            {"clk_a": None, "clk_b": None},
        ),
    ],
    ids=["bare-headers", "bare-headers-swapped", "later-bare-header"],
)
def test_response_block_legacy_stdout_leaves_a_later_clock_unknown(
    sections, clocks, expected
):
    """No count block at all: the marker-less reading of a bare header as
    zero sinks is the primary clock's alone. Such a session never counted a
    later clock, and the engine can print a bare header for a clock that
    does reach registers, so a later clock's count is unknown, never zero."""
    block = clock_propagation.response_block(_session_stdout(sections, {}), clocks)

    counts = {name: entry["clock_sinks"] for name, entry in block["by_clock"].items()}
    assert counts == expected
    assert block["clock_sinks"] == expected[clocks[0]]
