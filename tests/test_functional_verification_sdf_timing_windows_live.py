"""Issue #11858: negative-limit timing windows under a live Icarus.

The fixtures and helpers are ``test_functional_verification_sdf_timing_monitors``'s.
The bench clock rises at 5, 15 and 25 ns and releases ``RN`` at 12 ns; each
case names a change by its offset from the clock edge under test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB, SKIP_NO_ICARUS
from klayout_tools.functional_verification_sdf_timing_monitors import (
    EVENTS_NEVER_SEEN,
    UNSUPPORTED_FORM,
)
from test_functional_verification_sdf_timing_monitors import _run, _stage, _timing

#: A positive limit of 0.5 and a negative one of -0.2 on the data pin, as one
#: entry and as the two entries static timing tools write.
_HOLD_NEGATIVE = [
    "(SETUPHOLD D (posedge CLK) (0.5) (-0.2))",
    "(SETUP D (posedge CLK) (0.5)) (HOLD D (posedge CLK) (-0.2))",
]
_SETUP_NEGATIVE = [
    "(SETUPHOLD D (posedge CLK) (-0.2) (0.5))",
    "(SETUP D (posedge CLK) (-0.2)) (HOLD D (posedge CLK) (0.5))",
]
_PORTS = "(posedge RN) (posedge CLK)"
_REMOVAL_NEGATIVE = [
    f"(RECREM {_PORTS} (0.5) (-0.2))",
    f"(RECOVERY {_PORTS} (0.5)) (REMOVAL {_PORTS} (-0.2))",
]
_RECOVERY_NEGATIVE = [
    f"(RECREM {_PORTS} (-0.2) (0.5))",
    f"(RECOVERY {_PORTS} (-0.2)) (REMOVAL {_PORTS} (0.5))",
]


def _data(offset: float) -> str:
    """``D`` rises ``offset`` ns from the 15 ns clock edge."""
    return f"#{3 + offset:g} D = 1;"


def _release(offset: float) -> str:
    """``RN`` is asserted mid-cycle and released ``offset`` ns from the 25 ns
    clock edge."""
    return f"#7 RN = 0; #{6 + offset:g} RN = 1;"


def _check(tmp_path: Path, entries: str, stimulus: str, **options) -> dict:
    request = _stage(tmp_path, checks=entries, stimulus=stimulus)
    return _timing(_run(request, timing_checks=True, **options))


def _assert_verdict(
    block: dict, entries: str, name: str, offset: float, violates: bool
) -> None:
    """Every entry is evaluated, and only an offset inside the window is
    reported: once, under the positive limit."""
    count = entries.count("(posedge CLK)")
    assert (block["declared"], block["evaluated"]) == (count, count)
    assert block["unevaluated"] == {}
    assert block["violation_count"] == int(violates)
    for violation in block["violations"]:
        assert (
            violation["violation"],
            violation["limit_ns"],
            violation["observed_ns"],
        ) == (name, 0.5, abs(offset))


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entries", _HOLD_NEGATIVE)
@pytest.mark.parametrize(
    ("offset", "violates"),
    [(-0.3, True), (-0.6, False), (-0.5, False), (-0.2, False), (-0.1, False)],
)
def test_negative_hold_puts_the_window_before_the_edge(
    tmp_path: Path, entries: str, offset: float, violates: bool
) -> None:
    block = _check(tmp_path, entries, _data(offset))
    _assert_verdict(block, entries, "setup", offset, violates)


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entries", _SETUP_NEGATIVE)
@pytest.mark.parametrize(
    ("offset", "violates"),
    [(0.3, True), (0.1, False), (0.2, False), (0.5, False), (-0.1, False)],
)
def test_negative_setup_puts_the_window_after_the_edge(
    tmp_path: Path, entries: str, offset: float, violates: bool
) -> None:
    block = _check(tmp_path, entries, _data(offset))
    _assert_verdict(block, entries, "hold", offset, violates)


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entries", _REMOVAL_NEGATIVE)
@pytest.mark.parametrize(
    ("offset", "violates"), [(-0.3, True), (-0.6, False), (-0.1, False)]
)
def test_negative_removal_bounds_the_release_before_the_edge(
    tmp_path: Path, entries: str, offset: float, violates: bool
) -> None:
    block = _check(tmp_path, entries, _release(offset))
    _assert_verdict(block, entries, "recovery", offset, violates)


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entries", _RECOVERY_NEGATIVE)
@pytest.mark.parametrize(
    ("offset", "violates"), [(0.3, True), (0.1, False), (-0.1, False)]
)
def test_negative_recovery_bounds_the_release_after_the_edge(
    tmp_path: Path, entries: str, offset: float, violates: bool
) -> None:
    block = _check(tmp_path, entries, _release(offset))
    _assert_verdict(block, entries, "removal", offset, violates)


@SKIP_NO_ICARUS
@pytest.mark.parametrize("entries", _HOLD_NEGATIVE)
def test_a_later_change_does_not_hide_an_earlier_one(
    tmp_path: Path, entries: str
) -> None:
    """Changes at -0.45, -0.3, -0.15 and -0.05 from one edge: the newest one
    old enough to count, -0.3, is the violation."""
    stimulus = "#2.55 D = 1; #0.15 D = 0; #0.15 D = 1; #0.1 D = 0;"
    block = _check(tmp_path, entries, stimulus)
    (violation,) = block["violations"]
    assert (violation["observed_ns"], violation["time_ns"]) == (0.3, 15.0)


@SKIP_NO_ICARUS
def test_one_change_is_reported_against_the_edge_it_is_near(tmp_path: Path) -> None:
    """The history is kept across edges without reporting a change again."""
    stimulus = "#2.7 D = 1; #9.7 D = 0;"  # 0.3 before 15 ns, 0.6 before 25 ns
    block = _check(tmp_path, _HOLD_NEGATIVE[0], stimulus)
    assert [v["time_ns"] for v in block["violations"]] == [15.0]


@SKIP_NO_ICARUS
def test_a_shifted_violation_fails_the_run(tmp_path: Path) -> None:
    request = _stage(tmp_path, checks=_HOLD_NEGATIVE[1], stimulus=_data(-0.3))
    report = _run(request, timing_checks=True)
    assert (report["status"], report["failed_count"]) == ("fail", 1)
    (violation,) = _timing(report)["violations"]
    assert violation == {
        "check": "SETUP",
        "instance": "",
        "pins": ["D", "posedge CLK"],
        "violation": "setup",
        "limit_ns": 0.5,
        "observed_ns": 0.3,
        "time_ns": 15.0,
        "seed": None,
        "test": "tb",
    }


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    ("corner", "violations"), [("typ", 1), ("max", 0)], ids=["typ", "max"]
)
def test_a_limit_negative_only_at_max_is_positive_at_typ(
    tmp_path: Path, corner: str, violations: int
) -> None:
    """A change 0.1 ns before the edge is a setup violation at ``typ``; the
    negative hold at ``max`` makes it legal."""
    entries = "(SETUP D (posedge CLK) (0.5)) (HOLD D (posedge CLK) (0.3:0.3:-0.2))"
    block = _check(tmp_path, entries, _data(-0.1), corner=corner)
    assert (block["evaluated"], block["violation_count"]) == (2, violations)


@SKIP_NO_ICARUS
def test_shared_window_with_no_events_is_not_a_clean_run(tmp_path: Path) -> None:
    block = _check(tmp_path, _HOLD_NEGATIVE[1], "")
    assert (block["declared"], block["evaluated"]) == (2, 0)
    assert block["unevaluated"][EVENTS_NEVER_SEEN]["count"] == 2


@SKIP_NO_ICARUS
def test_negative_limits_with_no_window_are_listed_beside_monitored_ones(
    tmp_path: Path,
) -> None:
    entries = (
        "(SETUP D (posedge CLK) (0.1)) (HOLD D (posedge CLK) (-0.2)) "
        "(WIDTH (posedge CLK) (-0.2))"
    )
    block = _check(tmp_path, entries, _data(-0.05))
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        3,
        1,
        1,
    )
    listed = block["unevaluated"][UNSUPPORTED_FORM]
    assert listed["count"] == 2
    assert all(check["detail"] for check in listed["checks"])


@SKIP_NO_ICARUS
@SKIP_NO_COCOTB
def test_cocotb_bench_reports_a_shifted_window_violation(tmp_path: Path) -> None:
    """The bench drives ``D`` 2 ns after each rising edge, 8 ns before the
    next: inside a window from 8.5 to 7.5 ns before the edge."""
    entries = "(SETUPHOLD D (posedge CLK) (8.5) (-7.5))"
    block = _timing(
        _run(_stage(tmp_path, bench="cocotb", checks=entries), timing_checks=True)
    )
    assert block["evaluated"] == 1
    assert block["violation_count"] >= 1
    assert {v["observed_ns"] for v in block["violations"]} == {8.0}


@SKIP_NO_ICARUS
@pytest.mark.parametrize(
    "limits", ["(0.5) (-0.0000005)", "(-0.0000005) (0.5)"], ids=["hold", "setup"]
)
@pytest.mark.parametrize(("offset", "inside"), [(0, False), (-0.3, -1), (0.3, 1)])
def test_a_negative_limit_under_a_femtosecond_still_shifts_the_window(
    tmp_path: Path, limits: str, offset: float, inside: int
) -> None:
    """The window stops half a femtosecond short of the edge, so a change on
    the edge is outside it and one 0.3 ns into the positive side is not."""
    entries = f"(SETUPHOLD D (posedge CLK) {limits})"
    block = _check(tmp_path, entries, _data(offset))
    positive_side = -1 if limits.startswith("(0.5)") else 1
    assert block["evaluated"] == 1
    assert block["violation_count"] == int(inside == positive_side)


@SKIP_NO_ICARUS
def test_an_overridden_limit_cannot_fail_the_run(tmp_path: Path) -> None:
    """``SETUP 0.8`` then ``0.1``: 0.1 is in force, and with ``HOLD -0.2`` it
    defines no window, so it is checked alone and -0.3 meets it."""
    entries = (
        "(SETUP D (posedge CLK) (0.8)) (SETUP D (posedge CLK) (0.1)) "
        "(HOLD D (posedge CLK) (-0.2))"
    )
    block = _check(tmp_path, entries, _data(-0.3))
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        3,
        1,
        0,
    )
    assert block["unevaluated"][UNSUPPORTED_FORM]["count"] == 2


@SKIP_NO_ICARUS
def test_two_spellings_of_one_bit_share_a_window(tmp_path: Path) -> None:
    entries = (
        r"(SETUP (posedge D\[0\]) (posedge CLK) (0.5)) "
        r"(HOLD (posedge D\[00\]) (posedge CLK) (-0.2))"
    )
    request = _stage(tmp_path, checks=entries, stimulus=_data(-0.1))
    top = tmp_path / "top.v"
    top.write_text(top.read_text().replace("input D,", "input [0:0] D,"))
    block = _timing(_run(request, timing_checks=True))
    assert (block["declared"], block["evaluated"], block["violation_count"]) == (
        2,
        2,
        0,
    )
    assert block["unevaluated"] == {}
