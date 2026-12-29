"""Issue #11858: negative setup/hold/recovery/removal limits in
``options.sdf.timing_checks``.

A negative limit shifts the pair's window ``(edge - setup, edge + hold)``
wholly before or after the clock edge. These tests cover which entries get
such a window and why the others stay unevaluated, without a simulator; the
window's verdicts under Icarus are in
``test_functional_verification_sdf_timing_windows_live.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.functional_verification_sdf_timing_monitors import (
    UNSUPPORTED_FORM,
    _declare_timing_checks,
)
from test_functional_verification_sdf_timing_monitors import (
    _ROOT_CHECKS,
    _SDF,
    _plan,
    _write,
)


def _declared(tmp_path: Path, entries: str, corner: str = "typ") -> list:
    path = _write(tmp_path / "t.sdf", _SDF % ("1ns", _ROOT_CHECKS % entries))
    return _declare_timing_checks([path], corner)


def _plans(tmp_path: Path, entries: str, corner: str = "typ") -> list[tuple]:
    return [
        (check.reason, check.window, check.carried_by)
        for check in _declared(tmp_path, entries, corner)
    ]


def _entry(kind: str, limit: str, edge: str = "posedge", pin: str = "D") -> str:
    return f"({kind} ({edge} {pin}) (posedge CLK) ({limit}))"


@pytest.mark.parametrize(
    ("kind", "limits", "window"),
    [
        ("SETUPHOLD", ("0.5", "-0.2"), (500_000, -200_000)),
        ("SETUPHOLD", ("-0.2", "0.5"), (-200_000, 500_000)),
        ("RECREM", ("0.5", "-0.2"), (500_000, -200_000)),
        ("RECREM", ("-0.2", "0.5"), (-200_000, 500_000)),
    ],
)
def test_a_two_limit_entry_with_one_negative_limit_has_a_window(
    tmp_path: Path, kind: str, limits: tuple, window: tuple
) -> None:
    entry = f"({kind} D (posedge CLK) ({limits[0]}) ({limits[1]}))"
    assert _plans(tmp_path, entry) == [(None, window, None)]


@pytest.mark.parametrize(
    ("names", "limits", "carrier"),
    [
        (("SETUP", "HOLD"), ("0.5", "-0.2"), 1),
        (("SETUP", "HOLD"), ("-0.2", "0.5"), 2),
        (("RECOVERY", "REMOVAL"), ("0.5", "-0.2"), 1),
        (("RECOVERY", "REMOVAL"), ("-0.2", "0.5"), 2),
    ],
)
def test_paired_entries_share_the_positive_entrys_monitor(
    tmp_path: Path, names: tuple, limits: tuple, carrier: int
) -> None:
    entries = " ".join(map(_entry, names, limits))
    window = tuple(int(float(limit) * 10**6) for limit in limits)
    plans = _plans(tmp_path, entries)
    assert plans[carrier - 1] == (None, window, None)
    assert plans[2 - carrier] == (None, None, carrier)


@pytest.mark.parametrize(
    ("entries", "detail"),
    [
        (_entry("HOLD", "-0.2"), "no paired SETUP limit"),
        (_entry("SETUP", "-0.2"), "no paired HOLD limit"),
        (_entry("REMOVAL", "-0.2"), "no paired RECOVERY limit"),
        (_entry("RECOVERY", "-0.2"), "no paired REMOVAL limit"),
        # Another edge or another port is another check.
        (
            _entry("SETUP", "0.5", "negedge") + _entry("HOLD", "-0.2"),
            "no paired SETUP limit",
        ),
        (
            _entry("SETUP", "0.5", pin="RN") + _entry("HOLD", "-0.2"),
            "no paired SETUP limit",
        ),
        # So is another family.
        (_entry("RECOVERY", "0.5") + _entry("HOLD", "-0.2"), "no paired SETUP limit"),
        (_entry("SETUP", "0.2") + _entry("HOLD", "-0.2"), "setup + hold <= 0"),
        (_entry("RECOVERY", "0.1") + _entry("REMOVAL", "-0.2"), "recovery + removal"),
        ("(SETUPHOLD D (posedge CLK) (0.2) (-0.2))", "setup + hold <= 0"),
        ("(RECREM D (posedge CLK) (-0.2) (-0.2))", "recovery + removal <= 0"),
        ("(WIDTH (posedge CLK) (-0.2))", "no non-negative value"),
    ],
)
def test_a_negative_limit_with_no_window_says_why(
    tmp_path: Path, entries: str, detail: str
) -> None:
    (unevaluated,) = [c for c in _declared(tmp_path, entries) if c.reason]
    assert unevaluated.reason == UNSUPPORTED_FORM
    assert detail in unevaluated.detail
    assert unevaluated.window is None


def test_the_positive_side_of_an_undefined_window_keeps_its_monitor(
    tmp_path: Path,
) -> None:
    entries = _entry("SETUP", "0.1") + _entry("HOLD", "-0.2")
    assert _plans(tmp_path, entries) == [
        (None, None, None),
        (UNSUPPORTED_FORM, None, None),
    ]


def test_two_negative_entries_are_both_unevaluated(tmp_path: Path) -> None:
    entries = _entry("SETUP", "-0.1") + _entry("HOLD", "-0.2")
    assert [plan[0] for plan in _plans(tmp_path, entries)] == [UNSUPPORTED_FORM] * 2


def test_the_later_of_two_entries_is_the_one_in_force(tmp_path: Path) -> None:
    setup = _entry("SETUP", "0.5")
    shifted = setup + _entry("HOLD", "0.1") + _entry("HOLD", "-0.2")
    window = (500_000, -200_000)
    assert _plans(tmp_path, shifted) == [
        (None, window, None),
        (None, None, 1),
        (None, None, 1),
    ]
    overridden = setup + _entry("HOLD", "-0.2") + _entry("HOLD", "0.1")
    first, negative, last = _declared(tmp_path, overridden)
    assert (first.reason, last.reason, negative.reason) == (
        None,
        None,
        UNSUPPORTED_FORM,
    )
    assert "overridden" in negative.detail


@pytest.mark.parametrize(
    "entries",
    [
        "(SETUPHOLD D (posedge CLK) (0.5) (0.2:0.3:-0.2))",
        _entry("SETUP", "0.5") + _entry("HOLD", "0.2:0.3:-0.2"),
    ],
)
def test_the_selected_corner_decides_the_sign(tmp_path: Path, entries: str) -> None:
    at_typ = _plans(tmp_path, entries)
    assert at_typ == [(None, None, None)] * len(at_typ)
    assert _plans(tmp_path, entries, "max")[0] == (None, (500_000, -200_000), None)


def test_non_negative_limits_get_no_window(tmp_path: Path) -> None:
    entries = _entry("SETUP", "0.5") + _entry("HOLD", "0") + _entry("HOLD", "-0")
    assert _plans(tmp_path, entries) == [(None, None, None)] * 3
    sources, _ = _plan(tmp_path, _entry("SETUP", "0.5") + _entry("HOLD", "0.2"))
    assert "[$]" not in Path(sources[-1]).read_text(encoding="utf-8")


def test_a_shared_window_writes_one_monitor(tmp_path: Path) -> None:
    sources, _ = _plan(tmp_path, _entry("SETUP", "0.5") + _entry("HOLD", "-0.2"))
    text = Path(sources[-1]).read_text(encoding="utf-8")
    assert text.count("always @(posedge tb.dut.D) begin") == 1
    assert text.count("always @(posedge tb.dut.CLK) begin") == 1
    assert "eval(1); eval(2);" in text
    assert "viol(1, 0, " in text and "viol(2," not in text
