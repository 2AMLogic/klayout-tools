"""`klt signoff` echoes the clock periods a cited `klt sta` run was timed at
(issue #9645). Per-corner periods are expressed upstream, in `klt sta`'s
`period_ns` corner map (#5240); signoff grades each corner's slack at the
period that corner was run with and discloses those periods, never grades
on them. Split from `test_signoff.py` to respect the per-file size ratchet."""

from __future__ import annotations

import copy

import pytest

from klayout_tools.signoff import build_signoff
from test_signoff import (
    STA_MULTI_CORNER_CLEAN_ENVELOPE,
    STA_SINGLE_CORNER_CLEAN_ENVELOPE,
    _grade_sta_item_5,
    _write,
)

_SS, _TT = "ss_100C_1v60", "tt_025C_1v80"
_PERIODS = {_SS: 5.0, _TT: 2.0}  # a different target frequency per corner


def _per_corner_envelope(clocks=None, *, slack_overrides=None) -> dict:
    """The clean two-corner envelope, as `klt sta` writes it when a
    `period_ns` is a corner map: the top-level echo keeps the map form and
    each `corners[]` entry carries the periods resolved for that corner."""
    clocks = clocks or [{"port": "clk", "period_ns": _PERIODS}]
    envelope = copy.deepcopy(STA_MULTI_CORNER_CLEAN_ENVELOPE)
    envelope["clock_targets"] = {"clocks": clocks, "clock_groups": []}
    for entry in envelope["corners"]:
        entry["clock_targets"] = {
            "clocks": [
                {
                    **c,
                    "period_ns": c["period_ns"][entry["corner"]]
                    if isinstance(c["period_ns"], dict)
                    else c["period_ns"],
                }
                for c in clocks
            ],
            "clock_groups": [],
        }
        entry.update((slack_overrides or {}).get(entry["corner"], {}))
    return envelope


def _check_detail(tmp_path, envelope: dict) -> dict:
    return build_signoff([_write(tmp_path, "sta.json", envelope)])["checks"][0][
        "detail"
    ]


def test_per_corner_periods_are_echoed_and_verdict_is_met(tmp_path):
    envelope = _per_corner_envelope()

    result = build_signoff([_write(tmp_path, "sta.json", envelope)])
    assert result["status"] == "pass"
    detail = result["checks"][0]["detail"]
    assert detail["clock_targets"] == envelope["clock_targets"]
    assert detail["clock_targets"]["clocks"][0]["period_ns"] == _PERIODS
    assert detail["corner_clock_targets"] == {
        _SS: {"clocks": [{"port": "clk", "period_ns": 5.0}], "clock_groups": []},
        _TT: {"clocks": [{"port": "clk", "period_ns": 2.0}], "clock_groups": []},
    }

    item = _grade_sta_item_5(tmp_path, envelope)
    assert item["status"] == "met"
    cited = item["citation"]["detail"]
    assert cited["clock_targets"] == envelope["clock_targets"]
    assert cited["corner_clock_targets"] == detail["corner_clock_targets"]
    assert cited["geometry_source"] == "routed"


def test_each_corner_is_graded_at_its_own_period_not_a_global_one(tmp_path):
    """Slack is read from each corner as reported -- the period it was timed
    at is disclosed, but signoff never re-derives slack at another period."""
    closes = _per_corner_envelope()
    misses = _per_corner_envelope(
        slack_overrides={_TT: {"worst_slack_ns": -0.2, "setup_violation_count": 3}}
    )

    assert _grade_sta_item_5(tmp_path, closes)["status"] == "met"
    item = _grade_sta_item_5(tmp_path, misses)
    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    # The echoed targets are identical either way: disclosure is not grading.
    assert (
        _check_detail(tmp_path, misses)["corner_clock_targets"]
        == _check_detail(tmp_path, closes)["corner_clock_targets"]
    )


def test_multi_clock_per_corner_map_echoes_every_clock(tmp_path):
    clocks = [
        {"port": "clk", "period_ns": {_SS: 5.0, _TT: 2.0}},
        {"port": "clk_slow", "period_ns": 20.0},
    ]
    detail = _check_detail(tmp_path, _per_corner_envelope(clocks))

    assert [c["port"] for c in detail["clock_targets"]["clocks"]] == ["clk", "clk_slow"]
    assert detail["corner_clock_targets"][_SS]["clocks"] == [
        {"port": "clk", "period_ns": 5.0},
        {"port": "clk_slow", "period_ns": 20.0},
    ]
    assert detail["corner_clock_targets"][_TT]["clocks"][0]["period_ns"] == 2.0


def test_scalar_period_multi_corner_echoes_top_level_only(tmp_path):
    """`klt sta` adds no per-corner echo for a scalar period, so signoff
    reports only the top-level one."""
    envelope = copy.deepcopy(STA_MULTI_CORNER_CLEAN_ENVELOPE)
    envelope["clock_targets"] = {
        "clocks": [{"port": "clk", "period_ns": 2.0}],
        "clock_groups": [],
    }

    detail = _check_detail(tmp_path, envelope)

    assert detail["clock_targets"] == envelope["clock_targets"]
    assert "corner_clock_targets" not in detail


def test_flat_single_corner_envelope_echoes_top_level_only(tmp_path):
    envelope = {
        **STA_SINGLE_CORNER_CLEAN_ENVELOPE,
        "clock_targets": {
            "clocks": [{"port": "clk", "period_ns": 2.5}],
            "clock_groups": [],
        },
    }

    detail = _check_detail(tmp_path, envelope)

    assert detail["clock_targets"] == envelope["clock_targets"]
    assert "corner_clock_targets" not in detail
    item = _grade_sta_item_5(tmp_path, envelope)
    assert item["status"] == "met"
    assert item["citation"]["detail"]["clock_targets"] == envelope["clock_targets"]


@pytest.mark.parametrize(
    "envelope",
    [STA_MULTI_CORNER_CLEAN_ENVELOPE, STA_SINGLE_CORNER_CLEAN_ENVELOPE],
    ids=["multi-corner", "flat"],
)
def test_envelope_without_clock_targets_renders_as_before(tmp_path, envelope):
    """An envelope written before the echo existed gains no key at all."""
    assert "clock_targets" not in envelope

    detail = _check_detail(tmp_path, envelope)
    assert "clock_targets" not in detail
    assert "corner_clock_targets" not in detail

    item = _grade_sta_item_5(tmp_path, envelope)
    assert item["status"] == "met"
    assert item["citation"]["detail"] == {"geometry_source": "routed"}


@pytest.mark.parametrize("bad", [None, "2ns", [], 5, True])
def test_malformed_clock_targets_are_ignored_not_graded(tmp_path, bad):
    envelope = copy.deepcopy(STA_MULTI_CORNER_CLEAN_ENVELOPE)
    envelope["clock_targets"] = bad
    for entry in envelope["corners"]:
        entry["clock_targets"] = bad

    detail = _check_detail(tmp_path, envelope)

    assert "clock_targets" not in detail
    assert "corner_clock_targets" not in detail
    assert _grade_sta_item_5(tmp_path, envelope)["status"] == "met"


def test_corner_echo_skips_entries_without_a_usable_name_or_targets(tmp_path):
    envelope = _per_corner_envelope()
    del envelope["corners"][0]["clock_targets"]
    envelope["corners"][1]["corner"] = 7  # not a corner name

    detail = _check_detail(tmp_path, envelope)

    assert detail["clock_targets"] == envelope["clock_targets"]
    assert "corner_clock_targets" not in detail
