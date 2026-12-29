"""`klt sta` `path_classes` (issue #11747): what the block refuses to publish
-- a slack that is not a finite number of nanoseconds, or a violating count
its worst path's slack contradicts -- and the engine setting the structural
walk changes and restores. Offline; the rows are those of
`test_post_route_sta_path_classes.py`.
"""

from __future__ import annotations

import pytest

from klayout_tools import post_route_sta, post_route_sta_path_classes
from test_post_route_sta_path_classes import _ROWS, _block, _with_count


def _with_slack(slack_s: str) -> tuple[str, ...]:
    """`_ROWS` with the `reg_to_reg` setup-side PATH row's slack replaced."""
    return tuple(
        line.replace("1.5409811204847301e-9", slack_s) if line == _ROWS[1] else line
        for line in _ROWS
    )


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        # Finite in seconds, infinite once scaled to nanoseconds.
        (_with_slack("1e300"), "non-finite path-class slack: "),
        (
            _with_slack("-1e-9"),
            "impossible path-class violating count: reg_to_reg/max counts 0 ",
        ),
        (
            _with_count("COUNT\treg_to_reg\tmax\t1\t1\t1"),
            "impossible path-class violating count: reg_to_reg/max counts 1 ",
        ),
    ],
)
def test_path_class_block_refuses_a_slack_it_cannot_publish(rows, reason):
    block = post_route_sta_path_classes._path_class_block(_block(*rows))

    assert block["status"] == "unavailable"
    assert block["reason"].startswith(reason)
    assert set(block["reg_to_reg"]["setup"].values()) == {None}


def test_path_class_block_counts_a_slack_that_rounds_to_zero_as_violating():
    """The count is checked against the unrounded slack, so a violation too
    small to print is still a violation."""
    rows = _with_count("COUNT\treg_to_reg\tmax\t1\t1\t1")
    rows = tuple(row.replace("1.5409811204847301e-9", "-1e-18") for row in rows)

    block = post_route_sta_path_classes._path_class_block(_block(*rows))

    assert (block["status"], block["reason"]) == ("ok", None)
    assert block["reg_to_reg"]["setup"]["violating_endpoints"] == 1


def test_path_class_lines_walk_past_gating_checks_and_restore_the_setting():
    lines = [line.strip() for line in post_route_sta._path_class_lines(True)]
    off = lines.index("set ::sta_gated_clock_checks_enabled 0")
    walk = next(i for i, line in enumerate(lines) if "get_fanout -from" in line)
    restore = lines.index("set ::sta_gated_clock_checks_enabled $klt_pc_gating")

    assert off < walk < restore
    # Restored even when the walk fails, so later records are unaffected.
    assert lines[restore - 1] == "} finally {"
