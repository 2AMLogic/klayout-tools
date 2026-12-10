"""Malformed maximum-limit violators invalidate just their own STA class."""

import pytest

from klayout_tools import post_route_sta as sta
from klayout_tools import post_route_sta_electrical as electrical

_LIMITS = [
    ("max_transition", sta._MAX_SLEW_BEGIN, sta._MAX_SLEW_END, "ns"),
    ("max_capacitance", sta._MAX_CAP_BEGIN, sta._MAX_CAP_END, "pF"),
]
_VALID = "u1/Y 0.00100 0.03000 -0.02900 (VIOLATED)"


_DIAGNOSTIC_KEYS = {"readable_violation_count", "unparsed_row_count", "unparsed_sample"}


def _block(begin, end, *rows):
    return "\n".join(
        [begin, *rows, "KLT_ELECTRICAL_NET u1/Y net1", "KLT_ELECTRICAL_OK", end]
    )


@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
@pytest.mark.parametrize(
    ("rows", "readable", "unparsed"),
    [
        ("u2/A broken (VIOLATED)", 0, ["u2/A broken (VIOLATED)"]),
        (
            _VALID + "\nu2/A broken (VIOLATED)",
            1,
            ["u2/A broken (VIOLATED)"],
        ),
        (
            "u2/A 1..0 0.03 -0.029 (VIOLATED)",
            0,
            ["u2/A 1..0 0.03 -0.029 (VIOLATED)"],
        ),
        (
            "u2/A 0.001 0..03 -0.029 (VIOLATED)",
            0,
            ["u2/A 0.001 0..03 -0.029 (VIOLATED)"],
        ),
        (
            "u2/A 0.001 0.03 -0..029 (VIOLATED)",
            0,
            ["u2/A 0.001 0.03 -0..029 (VIOLATED)"],
        ),
        (
            "u2/A 0.001 1e999 -0.029 (VIOLATED)",
            0,
            ["u2/A 0.001 1e999 -0.029 (VIOLATED)"],
        ),
    ],
)
def test_marked_unparseable_electrical_row_invalidates_class(
    key, begin, end, unit, rows, readable, unparsed
):
    result = sta._electrical_checks_block(_block(begin, end, rows), has_spef=True)
    assert result[key] == {
        "coverage": "unsupported",
        "limit_source": "liberty",
        "unit": unit,
        "violation_count": None,
        "net_count": None,
        "worst_excess": None,
        "worst_pin": None,
        "readable_violation_count": readable,
        "unparsed_row_count": len(unparsed),
        "unparsed_sample": unparsed,
    }


#: The five corrupted ``-max_slew`` rows quoted in issue #9589 (read from a
#: retained ``engine_log``), each spliced into a neighbour differently.
_INTERLEAVED = [
    "_4434_/A2     1.50000    2.28031   -0.78031 (VIOLATED) (VIOLATED)",
    "_8493_/B1     1.50000    2.21624   -0.71624 (VIOLATED24 (VIOLATED)",
    "_7811_/B1     1.50000    2.13178   -0.63179 (VIOLATED)D)",
    "_7960_/B1     1.50000    2.01832   -0.51832 (VIOLAT1832 (VIOLATED)",
    "_4328_/A      1.50000    1..50000   1.86048  -0.36048 (VIOLATED)",
]
_CLEAN = [
    "_1000_/A     1.50000    1.60000   -0.10000 (VIOLATED)",
    "_1001_/A     1.50000    1.70000   -0.20000 (VIOLATED)",
    "_1002_/A     1.50000    1.80000   -0.30000 (VIOLATED)",
]


@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_interleaved_rows_stay_unsupported_with_diagnostics_issue_9589(
    key, begin, end, unit
):
    """The quoted interleaved rows among clean ones: the class must not read
    as ``checked`` (counts stay ``null``), but says 3 rows were readable, 5
    were not, and shows the five raw rows."""
    stdout = _block(begin, end, *_CLEAN[:2], *_INTERLEAVED, _CLEAN[2])
    result = sta._electrical_checks_block(stdout, has_spef=True)[key]
    assert result["coverage"] == "unsupported"
    assert result["unit"] == unit
    assert result["violation_count"] is None
    assert result["net_count"] is None
    assert result["worst_excess"] is None
    assert result["worst_pin"] is None
    assert result["readable_violation_count"] == 3
    assert result["unparsed_row_count"] == 5
    assert result["unparsed_sample"] == [row.strip() for row in _INTERLEAVED]


@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_unparsed_sample_is_bounded_issue_9589(key, begin, end, unit):
    """More than five bad rows: the count is exact, the sample is the first
    five in report order, and an over-long row is truncated."""
    bad = [f"_{i}_/A garbled {i} (VIOLATED)" for i in range(8)]
    bad[0] = "x" * 1000 + " (VIOLATED)"
    result = sta._electrical_checks_block(_block(begin, end, *bad), True)[key]
    assert result["coverage"] == "unsupported"
    assert result["unparsed_row_count"] == 8
    assert len(result["unparsed_sample"]) == electrical._UNPARSED_SAMPLE_ROWS == 5
    assert result["unparsed_sample"][1:] == bad[1:5]
    assert len(result["unparsed_sample"][0]) == electrical._UNPARSED_ROW_CHARS
    assert result["unparsed_sample"][0] == bad[0][: electrical._UNPARSED_ROW_CHARS]


@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_diagnostics_absent_unless_rows_were_unreadable_issue_9589(
    key, begin, end, unit
):
    """Zero violators and clean rows (``checked``), a fired ``catch`` and a
    block with no sentinel (``unsupported``) and a missing block
    (``not_run``) keep their pre-#9589 shape: no diagnostics members."""
    cases = {
        "checked_zero": "\n".join([begin, "KLT_ELECTRICAL_OK", end]),
        "checked_rows": _block(begin, end, *_CLEAN),
        "catch_fired": "\n".join([begin, "KLT_ELECTRICAL_UNSUPPORTED", end]),
        "no_sentinel": "\n".join([begin, _CLEAN[0], end]),
        "not_run": "nothing here",
    }
    coverage = {
        "checked_zero": "checked",
        "checked_rows": "checked",
        "catch_fired": "unsupported",
        "no_sentinel": "unsupported",
        "not_run": "not_run",
    }
    for name, stdout in cases.items():
        result = sta._electrical_checks_block(stdout, has_spef=False)[key]
        assert result["coverage"] == coverage[name], name
        assert not (_DIAGNOSTIC_KEYS & set(result)), name
    zero = sta._electrical_checks_block(cases["checked_zero"], False)[key]
    assert zero["violation_count"] == 0
    assert zero["net_count"] == 0


def test_electrical_tcl_never_puts_the_whole_table_issue_9589():
    """One ``puts`` of the captured table corrupts rows on stdout for a large
    violator set (measured: 102 of 18 000 rows on OpenROAD 26Q3), while the
    capture itself is clean. Each report line must be printed on its own."""
    lines = sta._electrical_check_lines()
    per_line = "    puts $klt_elec_line"
    loop = '  foreach klt_elec_line [split $klt_elec_rep "\\n"] {'
    assert not any(line.strip() == "puts $klt_elec_rep" for line in lines)
    assert lines.count(per_line) == 4
    for i, line in enumerate(lines):
        if line == per_line:
            assert lines[i - 1] == loop


def test_bad_transition_keeps_independent_capacitance_evidence():
    stdout = "\n".join(
        [
            sta._MAX_SLEW_BEGIN,
            "u2/A broken (VIOLATED)",
            "KLT_ELECTRICAL_OK",
            sta._MAX_SLEW_END,
            sta._MAX_CAP_BEGIN,
            _VALID,
            "KLT_ELECTRICAL_NET u1/Y net1",
            "KLT_ELECTRICAL_OK",
            sta._MAX_CAP_END,
        ]
    )
    result = sta._electrical_checks_block(stdout, has_spef=False)
    assert result["max_transition"]["coverage"] == "unsupported"
    assert result["max_capacitance"] == {
        "coverage": "checked",
        "limit_source": "liberty",
        "unit": "pF",
        "violation_count": 1,
        "net_count": 1,
        "worst_excess": 0.029,
        "worst_pin": "u1/Y",
    }
