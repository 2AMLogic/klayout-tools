"""Malformed maximum-limit violators invalidate just their own STA class."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_limit_census import _empty_census
from test_post_route_sta import _MULTI_CORNER_METRICS, _setup_multi_corner_env

_LIMITS = [
    ("max_transition", sta._MAX_SLEW_BEGIN, sta._MAX_SLEW_END, "ns"),
    ("max_capacitance", sta._MAX_CAP_BEGIN, sta._MAX_CAP_END, "pF"),
]
_VALID = "u1/Y 0.00100 0.03000 -0.02900 (VIOLATED)"


_DIAGNOSTIC_KEYS = {"readable_violation_count", "unparsed_row_count", "unparsed_sample"}
#: The partial observations of a maximum-limit class only (issue #10054).
_PARTIAL_KEYS = {
    "observed_marked_row_count",
    "readable_worst_excess",
    "readable_worst_pin",
}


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
        "observed_marked_row_count": readable + len(unparsed),
        "readable_worst_excess": 0.029 if readable else None,
        "readable_worst_pin": "u1/Y" if readable else None,
        "limit_census": _empty_census("pins"),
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
    assert result["observed_marked_row_count"] == 8
    assert (result["readable_worst_pin"], result["readable_worst_excess"]) == (
        "_1002_/A",
        0.3,
    )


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
    assert result["observed_marked_row_count"] == 8
    assert (result["readable_worst_excess"], result["readable_worst_pin"]) == (
        None,
        None,
    )


@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_diagnostics_absent_unless_rows_were_unreadable_issue_9589(
    key, begin, end, unit
):
    """Zero violators and clean rows (``checked``), a fired ``catch`` and a
    block with no sentinel (``unsupported``) and a missing block
    (``not_run``) keep their pre-#9589 shape: neither the diagnostics nor the
    #10054 partial observations are present."""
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
        assert not ((_DIAGNOSTIC_KEYS | _PARTIAL_KEYS) & set(result)), name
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
        "limit_census": _empty_census("pins"),
    }


#: The six corrupted ``-max_slew`` rows quoted in issue #10054 (a slow corner
#: with thousands of violators on OpenROAD ``26Q3-1510-g6cb3f2b704``), in
#: report order: a number with two decimal points, a duplicated column, a
#: spliced pin fragment, a duplicated marker and a torn marker. Each has six
#: fields where a well-formed row has five; the right-anchored row pattern
#: used to let its pin group absorb the surplus of rows 2, 3 and 5.
_TORN = [
    "u_x/_48931_/Y                1.47380    1..47380    1.91173   -0.43793 (VIOLATED)",
    "u_x/_09491_/DE             1.50000    2.47396   -0.97396    -0.97396 (VIOLATED)",
    "u_x/_10174_/DE        _/DE             1.50000    2.47396   -0.97396 (VIOLATED)",
    "u_x/_10632_/DE             1.50000    2.47396   -0.97396 (VIOLATED) (VIOLATED)",
    "u_x/_11504_/DE             1.50000    2.473300    2.47333   -0.97333 (VIOLATED)",
    "u_x/_5209_/DE                     1.50000    1.96378   -0.46378 "
    "(VIOLATED78 (VIOLATED)",
]
_CLEAN_ROW = "u_x/_clean/Y 1.5 1.9 -0.4 (VIOLATED)"


@pytest.mark.parametrize("row", _TORN)
@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_quoted_torn_row_alone_is_unreadable_never_checked_issue_10054(
    key, begin, end, unit, row
):
    """Each quoted row on its own in a complete block: rows 2, 3 and 5 used to
    come back ``checked`` with the surplus columns inside the pin name. The
    one net row of the block is not a marked data row."""
    result = sta._electrical_checks_block(_block(begin, end, row), has_spef=True)[key]
    assert result == {
        "coverage": "unsupported",
        "limit_source": "liberty",
        "unit": unit,
        "violation_count": None,
        "net_count": None,
        "worst_excess": None,
        "worst_pin": None,
        "readable_violation_count": 0,
        "unparsed_row_count": 1,
        "unparsed_sample": [row],
        "observed_marked_row_count": 1,
        "readable_worst_excess": None,
        "readable_worst_pin": None,
        "limit_census": _empty_census("pins"),
    }


@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_quoted_torn_rows_replay_keeps_the_clean_row_readable_issue_10054(
    key, begin, end, unit
):
    """All six quoted rows with one clean row: the class stays ``unsupported``
    with null authoritative fields, exactly one readable and six unparsed
    rows, seven observed marked rows (the torn net row is metadata, not a
    data row) and the clean row as the readable-only worst."""
    torn_net_row = "KLT_ELECTRICAL_NET (VIOLATED) (VIOLATED)"
    stdout = _block(begin, end, *_TORN, _CLEAN_ROW, torn_net_row)
    block = sta._electrical_checks_block(stdout, has_spef=True)
    assert block[key] == {
        "coverage": "unsupported",
        "limit_source": "liberty",
        "unit": unit,
        "violation_count": None,
        "net_count": None,
        "worst_excess": None,
        "worst_pin": None,
        "readable_violation_count": 1,
        "unparsed_row_count": 6,
        "unparsed_sample": _TORN[:5],
        "observed_marked_row_count": 7,
        "readable_worst_excess": 0.4,
        "readable_worst_pin": "u_x/_clean/Y",
        "limit_census": _empty_census("pins"),
    }


@pytest.mark.parametrize(
    ("row", "pin", "excess"),
    [
        # OpenSTA prints a bus bit unescaped and without whitespace
        # (`u0/Y[3]`, captured on OpenROAD 26Q3-1510-g6cb3f2b704).
        ("u0/Y[3] 0.00100 1.00000 -0.99900 (VIOLATED)", "u0/Y[3]", 0.999),
        ("u_core/u_dat/dp[12] 1.5 1.9 -0.4 (VIOLATED)", "u_core/u_dat/dp[12]", 0.4),
        ("_05567_/A_X 1.50000 2.01832 -0.51832 (VIOLATED)", "_05567_/A_X", 0.51832),
        # Decimal and scientific literals, either case, with or without a sign.
        ("u1/Y 1.5e-03 3.0E-2 -2.9e-2 (VIOLATED)", "u1/Y", 0.0285),
        ("u1/Y .5 5. -4.5 (VIOLATED)", "u1/Y", 4.5),
        ("u1/Y +1.5 1.9 -0.4 (VIOLATED)", "u1/Y", 0.4),
    ],
)
@pytest.mark.parametrize(("key", "begin", "end", "unit"), _LIMITS)
def test_well_formed_row_keeps_its_pin_and_excess_issue_10054(
    key, begin, end, unit, row, pin, excess
):
    result = sta._electrical_checks_block(_block(begin, end, row), has_spef=True)[key]
    assert result == {
        "coverage": "checked",
        "limit_source": "liberty",
        "unit": unit,
        "violation_count": 1,
        "net_count": 1,
        "worst_excess": excess,
        "worst_pin": pin,
        "limit_census": _empty_census("pins"),
    }


@pytest.mark.parametrize(
    "row",
    [
        "u1/Y 1..5 1.9 -0.4 (VIOLATED)",
        "u1/Y 1.5 1e999 -0.4 (VIOLATED)",
        "u1/Y 1.5 nan -0.4 (VIOLATED)",
        "u1/Y 1.5 1.9 (VIOLATED)",
        "1.5 1.9 -0.4 (VIOLATED)",
        "(VIOLATED)",
    ],
)
def test_torn_columns_never_raise_or_parse_issue_10054(row):
    """A damaged number, an overflowing exponent, a missing column and a
    marker-only line are all unreadable rows, never an exception."""
    assert electrical._electrical_limit_row(row) is None


_CLASSES = {
    "max_transition": (sta._MAX_SLEW_BEGIN, sta._MAX_SLEW_END),
    "max_capacitance": (sta._MAX_CAP_BEGIN, sta._MAX_CAP_END),
    "min_pulse_width": (electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END),
    "min_period": (electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END),
}


def _session_stdout(**bodies: str) -> str:
    """The electrical region of one stubbed corner session: every class's
    markers around ``bodies[class]``, a clean sentinel by default."""
    return "\n".join(
        line
        for name, (begin, end) in _CLASSES.items()
        for line in (begin, bodies.get(name, "KLT_ELECTRICAL_OK"), end)
    )


def _stub_openroad_electrical(monkeypatch, sessions_by_corner: dict[str, str]) -> None:
    """One ``openroad`` run per corner, as ``_stub_openroad_multi_corner``
    stands it in, each session printing its own electrical region after the
    violation blocks."""

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1510-g6cb3f2b704 \n")
        metrics_path, script_path = cmd[4], cmd[5]
        script_text = Path(script_path).read_text(encoding="utf-8")
        corner = next(
            name for name in sessions_by_corner if f"__{name}.lib" in script_text
        )
        with open(metrics_path, "w", encoding="utf-8") as handle:
            json.dump(_MULTI_CORNER_METRICS[corner], handle)
        stdout_lines = [
            sta._SETUP_VIOLATIONS_BEGIN,
            sta._SETUP_VIOLATIONS_END,
            sta._HOLD_VIOLATIONS_BEGIN,
            sta._HOLD_VIOLATIONS_END,
            sessions_by_corner[corner],
        ]
        return fake_completed(returncode=0, stdout="\n".join(stdout_lines))

    patch_openroad_run(monkeypatch, fake_run)


@pytest.mark.usefixtures("real_build_identity_git")
def test_corrupt_corner_keeps_every_corner_timing_and_clean_classes_issue_10054(
    tmp_path, monkeypatch
):
    """A torn max-transition table in the first corner's session degrades that
    one class only: both corners still carry their own timing metrics, the
    corrupt corner's other three classes are untouched, and the second corner
    is clean."""
    corrupt = "ss_100C_1v60"
    clean = "tt_025C_1v80"
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, corners=(corrupt, clean)
    )
    _stub_openroad_electrical(
        monkeypatch,
        {
            corrupt: _session_stdout(
                max_transition="\n".join([*_TORN, _CLEAN_ROW, "KLT_ELECTRICAL_OK"]),
                max_capacitance="\n".join(
                    [_VALID, "KLT_ELECTRICAL_NET u1/Y net1", "KLT_ELECTRICAL_OK"]
                ),
            ),
            clean: _session_stdout(),
        },
    )

    report = run_sta(request_path)

    assert report["status"] == "ok"
    slow, typical = report["corners"]
    assert [entry["corner"] for entry in (slow, typical)] == [corrupt, clean]
    for entry, (slack, fmax) in zip(
        (slow, typical), ((-0.42, 300.0), (-0.15, 500.0)), strict=True
    ):
        assert (entry["worst_slack_ns"], entry["fmax_mhz"]) == (slack, fmax)
    checks = slow["electrical_checks"]
    assert checks["max_transition"]["coverage"] == "unsupported"
    assert checks["max_transition"]["observed_marked_row_count"] == 7
    assert (
        checks["max_transition"]["readable_worst_pin"],
        checks["max_transition"]["readable_worst_excess"],
    ) == ("u_x/_clean/Y", 0.4)
    assert checks["max_transition"]["violation_count"] is None
    assert (
        checks["max_capacitance"]["coverage"],
        checks["max_capacitance"]["worst_pin"],
    ) == (
        "checked",
        "u1/Y",
    )
    for name in ("min_pulse_width", "min_period"):
        assert checks[name]["coverage"] == "checked", name
    for name in _CLASSES:
        assert typical["electrical_checks"][name]["coverage"] == "checked", name
        assert not (
            (_DIAGNOSTIC_KEYS | _PARTIAL_KEYS) & set(typical["electrical_checks"][name])
        ), name
