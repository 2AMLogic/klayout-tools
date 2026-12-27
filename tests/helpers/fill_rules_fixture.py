"""Fixtures for the ``klt fill --rules`` tests (issue #10983).

The process here is invented: its layers, sizes and limits are made up for
the tests, and no real process's data is in the repo. Layouts are built with
``klayout.db`` at a 1 nm database unit.

- ``FIN`` (10/0) fills onto ``FIN_FILL`` (10/4), ``GATE`` (20/0) onto
  ``GATE_FILL`` (20/4). ``split_entry`` splits ``FIN`` over ``FIN_FILL`` and
  ``FIN_FILL2`` (10/5).
- ``VIA`` (30/0) fills onto ``VIA_FILL`` (30/4): a via-like level between
  the others for ``enclosed_by`` (issue #11066).
- ``NO_FILL`` (90/5) is a keep-out marker layer a rule may name.
- ``entry`` is a rule for ``FIN``: 1 x 1 um tiles that abut each other and
  the drawn shapes, unless overridden.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb

from klayout_tools import fill_rules_file
from klayout_tools.fill_rules import run_fill_rules

DBU = 0.001
FIN = (10, 0)
FIN_FILL = (10, 4)
FIN_FILL2 = (10, 5)
GATE = (20, 0)
GATE_FILL = (20, 4)
VIA = (30, 0)
VIA_FILL = (30, 4)
NO_FILL = (90, 5)
MARK = (91, 0)
WIRE = (30, 0)
PRB = (235, 4)
REFERENCE = Path(__file__).resolve().parents[2] / "docs" / "cli" / "fill.md"


def box(x0, y0, x1, y1):
    return kdb.Box(round(x0 / DBU), round(y0 / DBU), round(x1 / DBU), round(y1 / DBU))


def region(x0, y0, x1, y1):
    return kdb.Region(box(x0, y0, x1, y1))


def window(x0, y0, x1, y1):
    """A window of the report's ``misses`` entries, in micrometres."""
    return {
        "left": x0,
        "bottom": y0,
        "right": x1,
        "top": y1,
        "width": x1 - x0,
        "height": y1 - y0,
    }


def miss(corners, missed, density_after, size, step=None):
    """A ``misses`` entry: the window's ``corners`` and the ``size`` / ``step``
    checked (the step defaults to the size), all in micrometres."""
    return {
        "window_um": window(*corners),
        "applied_window_um": size,
        "applied_step_um": step or size,
        "missed": missed,
        "density_after": density_after,
    }


def write(path, shapes=(), *, sub=(), cells=()):
    """A layout: ``shapes`` on the top cell ``TOP``, ``sub`` on a child
    ``CHILD`` placed there, ``cells`` as ``(name, shapes)`` extra top cells."""
    layout = kdb.Layout()
    layout.dbu = DBU
    for name, cell_shapes in [("TOP", shapes), *cells]:
        cell = layout.create_cell(name)
        for lay, corners in cell_shapes:
            cell.shapes(layout.layer(*lay)).insert(box(*corners))
    if sub:
        child = layout.create_cell("CHILD")
        for lay, corners in sub:
            child.shapes(layout.layer(*lay)).insert(box(*corners))
        layout.cell("TOP").insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    layout.write(str(path))
    return path


def fill_in(path, lay, cell=None):
    """The shapes on ``lay`` of ``path``'s top cell (or ``cell``), and the
    layout. The region is built shape by shape: one made from a layout
    iterator is only materialised while the layout lives."""
    layout = kdb.Layout()
    layout.read(str(path))
    fill = kdb.Region()
    index = layout.find_layer(*lay)
    top = layout.top_cell() if cell is None else layout.cell(cell)
    if index is not None:
        for shape in top.shapes(index).each():
            fill.insert(shape.box)
    return fill, layout


def corners(path, lay):
    """``(left, bottom, right, top)`` in um of every shape on ``lay``, sorted."""
    fill, _layout = fill_in(path, lay)
    return sorted(
        (b.left * DBU, b.bottom * DBU, b.right * DBU, b.top * DBU)
        for b in (p.bbox() for p in fill.each())
    )


def density(fill, x0, y0, x1, y1):
    """``fill``'s coverage of the ``x0, y0, x1, y1`` um window."""
    inside = region(x0, y0, x1, y1)
    return (fill & inside).area() / inside.area()


def entry(**overrides):
    """A rule for the fin layer (see the module docstring)."""
    rule = {
        "layer": list(FIN),
        "fill_layer": list(FIN_FILL),
        "spacing_um": 0.0,
        "fill_size_um": 1.0,
        "fill_gap_um": 0.0,
    }
    rule.update(overrides)
    return rule


def gate_entry(**overrides):
    return entry(layer=list(GATE), fill_layer=list(GATE_FILL), **overrides)


def via_entry(**overrides):
    """A rule for the via-like level (see the module docstring)."""
    return entry(layer=list(VIA), fill_layer=list(VIA_FILL), **overrides)


def split_entry(**overrides):
    """A rule for the fin layer over its two fill layers."""
    return entry(fill_layer=[list(FIN_FILL), list(FIN_FILL2)], **overrides)


def reference_json(heading):
    """The first ``json`` block under ``heading`` in ``docs/cli/fill.md``."""
    section = REFERENCE.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1]
    return section.split("\n```json\n", 1)[1].split("\n```\n", 1)[0]


def docstring_examples():
    """The indented ``::`` examples in the ``fill_rules_file`` docstring."""
    return [
        matched.group(1)
        for matched in re.finditer(r"::\n\n((?:    .*\n)+)", fill_rules_file.__doc__)
    ]


def rules(tmp_path, *entries, text=None):
    """Write a rules file of ``entries`` (or the raw ``text``); its path."""
    path = tmp_path / "rules.json"
    path.write_text(text if text is not None else json.dumps({"layers": entries}))
    return str(path)


def run(src, rules_path, out, **kw):
    """``run_fill_rules`` over a 40 x 40 um extent of 20 um windows by default."""
    kw.setdefault("extent_um", (0, 0, 40, 40))
    kw.setdefault("window_um", 20.0)
    return run_fill_rules(str(src), rules_path, str(out), **kw)


def stepped(x0, y0, x1, y1, size, step):
    """Every ``size`` um window stepped by ``step`` from the lower-left
    corner of ``x0, y0, x1, y1``, clipped to it."""
    out = []
    y = y0
    while y < y1:
        x = x0
        while x < x1:
            out.append((x, y, min(x + size, x1), min(y + size, y1)))
            x += step
        y += step
    return out
