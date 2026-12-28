"""Tests for the `trajectory_render` leaf's Markdown table + SVG plot.

Moved out of `tests/test_trajectory.py` when the renderers left
`klayout_tools/trajectory.py` for the pure-stdlib leaf (issue #8561). As
before, both renderers are exercised entirely on hand-written records -- no
file I/O, no live optimizer.
"""

from __future__ import annotations

from klayout_tools import trajectory, trajectory_render
from klayout_tools.trajectory import detect_milestones
from klayout_tools.trajectory_render import render_markdown_table, render_plot_svg
from test_trajectory import _record


def test_public_renderers_are_re_exported_from_trajectory():
    # The split preserved `klayout_tools.trajectory`'s public surface: both
    # renderers are the leaf's own functions, exported under the same names.
    assert trajectory.render_markdown_table is trajectory_render.render_markdown_table
    assert trajectory.render_plot_svg is trajectory_render.render_plot_svg
    assert "render_markdown_table" in trajectory.__all__
    assert "render_plot_svg" in trajectory.__all__
    assert trajectory_render.__all__ == ["render_markdown_table", "render_plot_svg"]


def test_render_markdown_table_rows_match_expected():
    records = [
        _record(0, 8298),
        _record(22, 2010, description="iterative shift-subtract divider"),
        _record(48, 1304, description="merged reduction modules"),
    ]
    summary = detect_milestones(records)
    md = render_markdown_table(summary)

    lines = md.splitlines()
    assert lines[0].startswith("### Optimization milestones (gates, minimize)")
    assert "| turns | gates | what changed |" in lines
    assert "| 0-22 | 8298 -> 2010 | iterative shift-subtract divider |" in lines
    assert "| 22-48 | 2010 -> 1304 | merged reduction modules |" in lines


def test_render_markdown_table_no_milestones():
    # A monotonically-worsening (or flat) log has a baseline but no milestones.
    records = [_record(0, 100), _record(1, 100), _record(2, 100)]
    md = render_markdown_table(detect_milestones(records))
    assert "No milestones" in md
    assert "| turns |" not in md


def test_render_markdown_table_escapes_pipes():
    records = [_record(0, 100), _record(1, 50, description="a | b")]
    md = render_markdown_table(detect_milestones(records))
    assert "a \\| b" in md


def test_render_plot_svg_is_well_formed_without_optimizer():
    records = [_record(0, 8298), _record(22, 2010), _record(48, 1304)]
    summary = detect_milestones(records)
    svg = render_plot_svg(records, summary)

    assert svg.startswith("<svg")
    assert svg.rstrip().endswith("</svg>")
    assert "gates vs turn" in svg
    assert "polyline" in svg
    # One milestone marker (r=4.5) per milestone turn.
    assert svg.count('r="4.5"') == len(summary["milestones"])


def test_render_plot_svg_handles_single_record():
    # Degenerate one-record log must not divide by zero.
    records = [_record(0, 100)]
    summary = detect_milestones(records)
    svg = render_plot_svg(records, summary)
    assert svg.startswith("<svg")
