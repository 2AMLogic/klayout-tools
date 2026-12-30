"""`klt sta` electrical_checks: min_pulse_width / min_period (issue #5241).

Split out of ``test_post_route_sta.py`` to keep that file under its size ceiling.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_limit_census import _empty_census
from test_post_route_sta import _LIVE_ONLY, _write_request
from test_post_route_sta_limit_census import _census_block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ELECTRICAL_FIXTURE = Path(__file__).parent / "fixtures" / "sta_electrical_checks"


_PULSE_REPORT = """\
                                       Required     Actual
Pin                                       Width      Width      Slack
---------------------------------------------------------------------
ff1/CLK (low)                           0.08338    0.00782   -0.07557 (VIOLATED)
ff2/CLK (high)                          0.05872    0.03645   -0.02227 (VIOLATED)
KLT_ELECTRICAL_NET ff1/CLK clk
KLT_ELECTRICAL_OK
"""


def _slack_block(begin, end, body):
    return "\n".join([begin, body, end])


def test_parse_electrical_slack_check_violating_issue_5241():
    """Row format captured from OpenROAD 26Q3 `report_check_types
    -min_pulse_width -violators` (see the fixture README)."""
    stdout = _slack_block(
        electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END, _PULSE_REPORT
    )
    result = electrical._electrical_checks_block(stdout, has_spef=True)[
        "min_pulse_width"
    ]

    assert result == {
        "coverage": "checked",
        "limit_source": "liberty",
        "unit": "ns",
        "violation_count": 2,
        "worst_slack_ns": -0.07557,
        "worst_pin": "ff1/CLK",
        "limit_census": _empty_census("checks"),
        "min_slack_ns": None,
        "min_slack_pin": None,
    }


def test_parse_electrical_slack_check_clean_unsupported_not_run_issue_5241():
    begin, end = electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END
    clean = electrical._electrical_checks_block(
        _slack_block(begin, end, "\nKLT_ELECTRICAL_OK\n"), has_spef=False
    )["min_period"]
    assert clean["coverage"] == "checked"
    assert clean["violation_count"] == 0
    assert clean["worst_slack_ns"] is None

    unsupported = electrical._electrical_checks_block(
        _slack_block(begin, end, "KLT_ELECTRICAL_UNSUPPORTED"), has_spef=False
    )["min_period"]
    assert unsupported["coverage"] == "unsupported"
    assert unsupported["violation_count"] is None
    assert unsupported["worst_slack_ns"] is None

    not_run = electrical._electrical_checks_block("nothing", has_spef=False)[
        "min_period"
    ]
    assert not_run["coverage"] == "not_run"
    assert not_run["violation_count"] is None
    assert not_run["worst_slack_ns"] is None


def test_parse_electrical_slack_check_unparseable_row_is_unsupported():
    begin, end = electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END
    result = electrical._electrical_checks_block(
        _slack_block(begin, end, "weird row format (VIOLATED)\nKLT_ELECTRICAL_OK"),
        has_spef=False,
    )["min_period"]
    assert result["coverage"] == "unsupported"
    assert result["violation_count"] is None


def test_electrical_checks_block_has_slack_classes_issue_5241():
    block = post_route_sta._electrical_checks_block("", False)
    for key in ("min_pulse_width", "min_period"):
        assert block[key]["coverage"] == "not_run"
        assert block[key]["worst_slack_ns"] is None


@_LIVE_ONLY
def test_live_engine_min_pulse_width_issue_5241(tmp_path):
    """Engine integration (issue #5241): a 2 ns clock meets every liberty
    min-pulse-width limit (checked, zero); a 0.05 ns clock violates them
    (negative worst slack). sky130 declares no min_period, so that class is
    a checked zero in both."""

    def run(period_ns):
        request = json.loads((_ELECTRICAL_FIXTURE / "request.json").read_text())
        request["def"] = str(_ELECTRICAL_FIXTURE / request["def"])
        request["spef"] = str(_ELECTRICAL_FIXTURE / request["spef"])
        request["constraints"]["clock_period_ns"] = period_ns
        return run_sta(
            _write_request(tmp_path / "request.json", request),
            pdk_variant="sky130A",
        )["electrical_checks"]

    clean = run(2.0)
    assert clean["min_pulse_width"]["coverage"] == "checked"
    assert clean["min_pulse_width"]["violation_count"] == 0
    assert clean["min_pulse_width"]["worst_slack_ns"] is None
    assert clean["min_pulse_width"]["min_slack_ns"] > 0
    assert clean["min_pulse_width"]["min_slack_pin"].endswith("/CLK")

    fast = run(0.05)
    assert fast["min_pulse_width"]["coverage"] == "checked"
    assert fast["min_pulse_width"]["violation_count"] >= 1
    assert fast["min_pulse_width"]["worst_slack_ns"] < 0
    assert fast["min_pulse_width"]["worst_pin"].endswith("/CLK")
    assert (
        fast["min_pulse_width"]["min_slack_ns"]
        == fast["min_pulse_width"]["worst_slack_ns"]
    )
    assert fast["min_period"]["coverage"] == "checked"
    assert fast["min_period"]["violation_count"] == 0
    assert (
        fast["min_period"]["min_slack_ns"],
        fast["min_period"]["min_slack_pin"],
    ) == (None, None)


@pytest.mark.parametrize("marker", ["(violated)", "(Violated)"])
@pytest.mark.parametrize("check", ["min_pulse_width", "min_period"])
@pytest.mark.parametrize("malformed", [None, "alone", "mixed"])
def test_case_variant_slack_rows_preserve_coverage(check, marker, malformed):
    """A marked but unreadable row makes only its own class unsupported."""
    pulse = "ff1/CLK (low) 0.08338 0.00782 -0.07557"
    period = "ff2/CLK 0.151 0.100 -0.051"
    bodies = {
        "min_pulse_width": f"{pulse} (VIOLATED)",
        "min_period": f"{period} (VIOLATED)",
    }
    row = pulse if check == "min_pulse_width" else period
    if malformed == "alone":
        rows = ["unrecognized columns"]
    elif malformed == "mixed":
        rows = [row, "unrecognized columns"]
    else:
        rows = [row]
    bodies[check] = "\n".join(f"{text} {marker}" for text in rows)
    stdout = "\n".join(
        _slack_block(
            begin,
            end,
            f"{bodies[key]}\nKLT_ELECTRICAL_NET example {marker}\nKLT_ELECTRICAL_OK",
        )
        for key, begin, end in (
            ("min_pulse_width", electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END),
            ("min_period", electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END),
        )
    )
    block = post_route_sta._electrical_checks_block(stdout, False)
    for key, pin, slack in (
        ("min_pulse_width", "ff1/CLK", -0.07557),
        ("min_period", "ff2/CLK", -0.051),
    ):
        result = block[key]
        if key == check and malformed:
            assert (
                result["coverage"],
                result["violation_count"],
                result["worst_pin"],
                result["worst_slack_ns"],
            ) == ("unsupported", None, None, None)
        else:
            assert (
                result["coverage"],
                result["violation_count"],
                result["worst_pin"],
                result["worst_slack_ns"],
            ) == ("checked", 1, pin, slack)


_SLACK_CLASSES = [
    ("min_pulse_width", electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END),
    ("min_period", electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END),
]
_SLACK_DIAGNOSTIC_KEYS = {
    "readable_violation_count",
    "unparsed_row_count",
    "unparsed_sample",
}
_SLACK_CLEAN = [
    "ff1/CLK (low) 0.08338 0.00782 -0.07557 (VIOLATED)",
    "ff2/CLK (high) 0.05872 0.03645 -0.02227 (VIOLATED)",
]


_MARGIN_ROW = "KLT_LIMIT_MIN_SLACK -0.07557 ff1/CLK"


@pytest.mark.parametrize(("key", "begin", "end"), _SLACK_CLASSES)
@pytest.mark.parametrize(
    ("old", "new"),
    [
        (_MARGIN_ROW, ""),
        ("_CENSUS_END===", "_CENSUS_"),
        ("KLT_LIMIT_CENSUS_OK", ""),
        ("KLT_LIMIT_CENSUS_OK", "KLT_LIMIT_CENSUS_UNSUPPORTED"),
        ("limited=2", "limited=3"),
        (_MARGIN_ROW, "KLT_LIMIT_MIN_SLACK -0.07557"),
        ("-0.07557", "NaN"),
        ("-0.07557", "-1e999"),
        (_MARGIN_ROW, _MARGIN_ROW + "\n" + _MARGIN_ROW),
        (_MARGIN_ROW + "\nKLT_LIMIT_CENSUS_OK", "KLT_LIMIT_CENSUS_OK\n" + _MARGIN_ROW),
    ],
)
def test_incomplete_all_check_data_keeps_independent_violator(
    key, begin, end, old, new
):
    block = _census_block(key, (2, 2, 0, 0), margin=(-0.07557, "ff1/CLK"))
    edge = " (low)" if key == "min_pulse_width" else ""
    violator = f"ff1/CLK{edge} 0.08338 0.00782 -0.07557 (VIOLATED)\nKLT_ELECTRICAL_OK"
    stdout = _slack_block(begin, end, violator) + "\n" + block.replace(old, new)
    check = electrical._electrical_checks_block(stdout, has_spef=False)[key]
    assert (check["min_slack_ns"], check["min_slack_pin"]) == (None, None)
    assert (check["coverage"], check["violation_count"]) == ("checked", 1)
    assert (check["worst_slack_ns"], check["worst_pin"]) == (-0.07557, "ff1/CLK")


@pytest.mark.parametrize(("key", "begin", "end"), _SLACK_CLASSES)
def test_complete_margin_is_independent_of_unreadable_violator(key, begin, end):
    stdout = _slack_block(begin, end, "bad (VIOLATED)\nKLT_ELECTRICAL_OK")
    stdout += "\n" + _census_block(key, (2, 2, 0, 0), margin=(-0.125, "ff2/CLK"))
    check = electrical._electrical_checks_block(stdout, has_spef=False)[key]
    assert (check["min_slack_ns"], check["min_slack_pin"]) == (-0.125, "ff2/CLK")
    assert (check["coverage"], check["violation_count"]) == ("unsupported", None)
    assert check["unparsed_row_count"] == 1


@pytest.mark.parametrize(("key", "begin", "end"), _SLACK_CLASSES)
@pytest.mark.parametrize("margin", [-0.000008, 0.5])
def test_readable_violation_bounds_margin_in_damaged_violator_table(
    key, begin, end, margin
):
    edge = " (low)" if key == "min_pulse_width" else ""
    rows = (
        f"ff1/CLK{edge} 1.0 0.999992 -8e-6 (VIOLATED)\n"
        "bad (VIOLATED)\nKLT_ELECTRICAL_OK"
    )
    stdout = (
        _slack_block(begin, end, rows)
        + "\n"
        + _census_block(key, (2, 2, 0, 0), margin=(margin, "ff1/CLK"))
    )
    check = electrical._electrical_checks_block(stdout, has_spef=False)[key]
    assert check["coverage"] == "unsupported"
    assert (check["readable_violation_count"], check["unparsed_row_count"]) == (1, 1)
    expected = (margin, "ff1/CLK") if margin == -0.000008 else (None, None)
    assert (check["min_slack_ns"], check["min_slack_pin"]) == expected


#: Corrupted the way issue #9589's max-slew rows were: a spliced tail, a
#: duplicated fragment, a malformed number (matches the row pattern but is not
#: a float, which used to raise ``ValueError`` from the parser), and a value
#: that overflows to infinity.
_SLACK_BAD = [
    "ff3/CLK (low) 0.08338 0.00782 -0.07557 (VIOLATED) (VIOLATED)",
    "ff4/CLK 0.08338 0.00782 -0.07557 (VIOLATED)D)",
    "ff5/CLK 0.08338 0.00782 -0..07557 (VIOLATED)",
    "ff6/CLK 0.08338 0..00782 -0.07557 (VIOLATED)",
    "ff7/CLK 0.08338 0.00782 -1e999 (VIOLATED)",
]


@pytest.mark.parametrize(("key", "begin", "end"), _SLACK_CLASSES)
def test_slack_unparsed_rows_stay_unsupported_with_diagnostics_issue_9589(
    key, begin, end
):
    body = "\n".join(
        [_SLACK_CLEAN[0], *_SLACK_BAD, _SLACK_CLEAN[1], "KLT_ELECTRICAL_OK"]
    )
    result = post_route_sta._electrical_checks_block(
        _slack_block(begin, end, body), has_spef=True
    )[key]
    assert result == {
        "coverage": "unsupported",
        "limit_source": "liberty",
        "unit": "ns",
        "violation_count": None,
        "worst_slack_ns": None,
        "worst_pin": None,
        "min_slack_ns": None,
        "min_slack_pin": None,
        "readable_violation_count": 2,
        "unparsed_row_count": 5,
        "unparsed_sample": _SLACK_BAD,
        "limit_census": _empty_census("checks" if key == "min_pulse_width" else "pins"),
    }


@pytest.mark.parametrize(("key", "begin", "end"), _SLACK_CLASSES)
def test_slack_unparsed_sample_is_bounded_issue_9589(key, begin, end):
    bad = [f"ff{i}/CLK garbled {i} (VIOLATED)" for i in range(9)]
    bad[0] = "x" * 1000 + " (VIOLATED)"
    body = "\n".join([*bad, "KLT_ELECTRICAL_OK"])
    result = post_route_sta._electrical_checks_block(
        _slack_block(begin, end, body), has_spef=False
    )[key]
    assert result["readable_violation_count"] == 0  # every row unreadable
    assert result["unparsed_row_count"] == 9
    assert len(result["unparsed_sample"]) == electrical._UNPARSED_SAMPLE_ROWS == 5
    assert result["unparsed_sample"][1:] == bad[1:5]
    assert len(result["unparsed_sample"][0]) == electrical._UNPARSED_ROW_CHARS


@pytest.mark.parametrize(("key", "begin", "end"), _SLACK_CLASSES)
def test_slack_diagnostics_absent_unless_rows_were_unreadable_issue_9589(
    key, begin, end
):
    cases = {
        "checked_zero": ("checked", "KLT_ELECTRICAL_OK"),
        "checked_rows": ("checked", "\n".join([*_SLACK_CLEAN, "KLT_ELECTRICAL_OK"])),
        "catch_fired": ("unsupported", "KLT_ELECTRICAL_UNSUPPORTED"),
        "no_sentinel": ("unsupported", _SLACK_CLEAN[0]),
    }
    for name, (coverage, body) in cases.items():
        result = post_route_sta._electrical_checks_block(
            _slack_block(begin, end, body), has_spef=False
        )[key]
        assert result["coverage"] == coverage, name
        assert not (_SLACK_DIAGNOSTIC_KEYS & set(result)), name
    not_run = post_route_sta._electrical_checks_block("", False)[key]
    assert not_run["coverage"] == "not_run"
    assert not (_SLACK_DIAGNOSTIC_KEYS & set(not_run))
