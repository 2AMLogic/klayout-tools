"""Render an optimization trajectory as a Markdown table or an SVG plot.

Pure-stdlib leaf split out of :mod:`klayout_tools.trajectory` (issue #8561)
so that module -- JSONL log I/O, record-schema validation and milestone
detection -- stays under the 500-line file-size limit. Both renderers turn
what :func:`klayout_tools.trajectory.detect_milestones` produces into a plain
string: :func:`render_markdown_table` consumes the milestone ``summary``
dict, and :func:`render_plot_svg` the ``records`` list it was derived from.
Nothing here reads a file, prints, or knows about a live optimizer, so a
hand-written or human-curated log renders identically to a machine-emitted
one (issue #388).

Headless invariant: pure Python + the standard library. The objective-vs-turn
plot is emitted as a self-contained SVG string (renders inline in a GitHub
README, embeddable via ``<img>`` or committed as a file) rather than via a
raster-plot dependency -- no matplotlib, no GUI, no new runtime dependency,
runnable in CI. It is deliberately *not* generalised with
:func:`klayout_tools.sim_plot.render_waveform_svg`, which needs the log-axis
support and measurement-window shading this renderer does not (issue #1723).

:mod:`klayout_tools.trajectory` re-exports both public functions unchanged, so
existing ``from klayout_tools.trajectory import render_markdown_table`` /
``render_plot_svg`` callers keep working (see issue #388).
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "render_markdown_table",
    "render_plot_svg",
]


# --------------------------------------------------------------------------- #
# Markdown milestone table
# --------------------------------------------------------------------------- #


def _fmt_num(value: float) -> str:
    """Format an objective value compactly: an integral float renders without a
    trailing ``.0`` (``2010.0`` -> ``2010``), otherwise as-is."""
    if isinstance(value, bool):  # defensive; bools are rejected upstream
        return str(value)
    if isinstance(value, int):
        return str(value)
    if value == int(value):
        return str(int(value))
    return repr(value)


def _turn_range(prior_turn: int, turn: int) -> str:
    """Render a milestone's turn span: a single turn when prior==this,
    otherwise ``prior-this`` (mirroring the issue's ``35-48`` column)."""
    return str(turn) if prior_turn == turn else f"{prior_turn}-{turn}"


def render_markdown_table(summary: dict[str, Any]) -> str:
    """Render the milestone table as GitHub Flavored Markdown.

    Columns mirror the original issue's Context table: a turn range, the
    objective's before -> after values, and the human-written description.
    A log with a baseline but no milestones renders a one-line note instead
    of an empty header-only table.
    """
    name = summary["objective_name"]
    milestones = summary["milestones"]

    header = f"### Optimization milestones ({name}, {summary['polarity']})"
    if not milestones:
        baseline = summary["baseline"]
        return (
            f"{header}\n\n"
            f"No milestones: the objective never improved beyond the "
            f"threshold ({_fmt_num(summary['threshold'])}) past the baseline "
            f"of {_fmt_num(baseline['objective'])} at turn {baseline['turn']}."
        )

    lines = [
        header,
        "",
        f"| turns | {name} | what changed |",
        "| --- | --- | --- |",
    ]
    for ms in milestones:
        turns = _turn_range(ms["prior_turn"], ms["turn"])
        change = (
            f"{_fmt_num(ms['objective_before'])} -> {_fmt_num(ms['objective_after'])}"
        )
        desc = str(ms["description"]).replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {turns} | {change} | {desc} |")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Objective-vs-turn plot (self-contained SVG, no dependency)
# --------------------------------------------------------------------------- #

_PLOT_WIDTH = 640
_PLOT_HEIGHT = 360
_MARGIN_LEFT = 64
_MARGIN_RIGHT = 24
_MARGIN_TOP = 40
_MARGIN_BOTTOM = 48


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def render_plot_svg(records: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    """Render an objective-vs-turn line plot as a self-contained SVG string.

    Every record is a point on the objective curve; milestone turns are
    marked with a filled dot so the table's rows line up visually with the
    curve. Pure string-built SVG -- no plotting dependency, deterministic
    output, safe to embed in a README via ``<img src="trajectory.svg">`` or by
    committing the file. Works on any log read by
    :func:`klayout_tools.trajectory.read_log`, with or without a live
    optimizer.
    """
    name = summary["objective_name"]
    turns = [r["turn"] for r in records]
    values = [float(r["objective"]["value"]) for r in records]
    milestone_turns = {ms["turn"] for ms in summary["milestones"]}

    t_min, t_max = min(turns), max(turns)
    v_min, v_max = min(values), max(values)
    t_span = (t_max - t_min) or 1
    v_span = (v_max - v_min) or 1

    plot_w = _PLOT_WIDTH - _MARGIN_LEFT - _MARGIN_RIGHT
    plot_h = _PLOT_HEIGHT - _MARGIN_TOP - _MARGIN_BOTTOM

    def px(turn: int) -> float:
        return _MARGIN_LEFT + (turn - t_min) / t_span * plot_w

    def py(value: float) -> float:
        # SVG y grows downward; a higher objective value should sit higher on
        # the canvas, so invert.
        return _MARGIN_TOP + (v_max - value) / v_span * plot_h

    points = [(px(t), py(v)) for t, v in zip(turns, values, strict=True)]
    polyline = " ".join(f"{x:.2f},{y:.2f}" for x, y in points)

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_PLOT_WIDTH}" '
        f'height="{_PLOT_HEIGHT}" viewBox="0 0 {_PLOT_WIDTH} {_PLOT_HEIGHT}" '
        'font-family="sans-serif">'
    )
    parts.append(
        f'<rect width="{_PLOT_WIDTH}" height="{_PLOT_HEIGHT}" fill="#ffffff"/>'
    )
    # Title.
    parts.append(
        f'<text x="{_PLOT_WIDTH / 2:.0f}" y="24" text-anchor="middle" '
        f'font-size="16" fill="#111827">{_xml_escape(name)} vs turn</text>'
    )
    # Axes.
    axis_color = "#9ca3af"
    x_axis_y = _MARGIN_TOP + plot_h
    parts.append(
        f'<line x1="{_MARGIN_LEFT}" y1="{_MARGIN_TOP}" x2="{_MARGIN_LEFT}" '
        f'y2="{x_axis_y:.0f}" stroke="{axis_color}" stroke-width="1"/>'
    )
    parts.append(
        f'<line x1="{_MARGIN_LEFT}" y1="{x_axis_y:.0f}" '
        f'x2="{_MARGIN_LEFT + plot_w}" y2="{x_axis_y:.0f}" '
        f'stroke="{axis_color}" stroke-width="1"/>'
    )
    # Axis end labels (min/max on each axis).
    label_color = "#374151"
    parts.append(
        f'<text x="{_MARGIN_LEFT - 6}" y="{_MARGIN_TOP + 4:.0f}" '
        f'text-anchor="end" font-size="11" fill="{label_color}">'
        f"{_xml_escape(_fmt_num(v_max))}</text>"
    )
    parts.append(
        f'<text x="{_MARGIN_LEFT - 6}" y="{x_axis_y:.0f}" '
        f'text-anchor="end" font-size="11" fill="{label_color}">'
        f"{_xml_escape(_fmt_num(v_min))}</text>"
    )
    parts.append(
        f'<text x="{_MARGIN_LEFT}" y="{x_axis_y + 16:.0f}" '
        f'text-anchor="middle" font-size="11" fill="{label_color}">'
        f"turn {t_min}</text>"
    )
    parts.append(
        f'<text x="{_MARGIN_LEFT + plot_w}" y="{x_axis_y + 16:.0f}" '
        f'text-anchor="middle" font-size="11" fill="{label_color}">'
        f"turn {t_max}</text>"
    )
    # Objective curve.
    parts.append(
        f'<polyline points="{polyline}" fill="none" stroke="#2563eb" stroke-width="2"/>'
    )
    # Points; milestones get a larger filled marker.
    for (x, y), turn in zip(points, turns, strict=True):
        if turn in milestone_turns:
            parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4.5" fill="#dc2626"/>')
        else:
            parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="2.5" fill="#2563eb"/>')
    parts.append("</svg>")
    return "".join(parts)
