"""Issue #4915: ``erc_coverage.missing_tie_checked``.

Issue #10122 adds the shape test for its sibling reporting-only key,
``tap_class_coverage``; the disclosure's behaviour is tested in
``tests/test_erc_tap_class_coverage.py``.
"""

from __future__ import annotations

from klayout_tools.erc import _connectivity_coverage

# --- ``missing_tie_checked`` (issue #4915) -------------------------------


def test_missing_tie_checked_false_without_ties():
    cov = _connectivity_coverage([], [], [])
    assert cov["missing_tie_checked"] is False
    disclosed = _connectivity_coverage(
        [], [], [], ties_disclosure={"kind": "unexpressible"}
    )
    assert disclosed["missing_tie_checked"] is False


def test_missing_tie_checked_false_when_every_tie_degenerate():
    cov = _connectivity_coverage(
        [], [], [{"name": "t1"}], degenerate_ties={"t1": "degenerate_tap_declaration"}
    )
    assert cov["missing_tie_checked"] is False


def test_missing_tie_checked_true_when_a_tie_is_checked():
    cov = _connectivity_coverage(
        [],
        [],
        [{"name": "t1"}, {"name": "t2"}],
        degenerate_ties={"t1": "degenerate_tap_declaration"},
    )
    assert cov["missing_tie_checked"] is True


# --- ``tap_class_coverage`` shape (issue #10122) -------------------------


def test_tap_class_coverage_is_empty_by_default_and_passed_through():
    """Issue #10122: always present, and carrying whatever the tie stage
    measured."""
    assert _connectivity_coverage([], [], [])["tap_class_coverage"] == []
    entry = {"id": 'erc.missing_tie:["t1"]', "reason": "foreign_tap_class"}
    cov = _connectivity_coverage([], [], [], tap_class_coverage=[entry])
    assert cov["tap_class_coverage"] == [entry]
