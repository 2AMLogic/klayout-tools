"""Erase-window range for `klt draw` (issue #10296).

An erase window is subtracted with ``each_touching`` and a region boolean,
which stall on a box that touches either end of the signed 32-bit range and
fail past a span of ``2**31 - 1`` database units: a window ending on
``2147483.647`` at the default unit hung at 100% CPU. These tests pin the
refusal -- the bounds ``klt diff --flattened`` already holds its booleans
to, one unit tighter than an ordinary coordinate -- and keep a window just
inside them clipping and removing labels as before. Every case runs the CLI
in a subprocess under a timeout: without the check a refused window would
stall the process instead of failing the test. Coordinate fields and arrays
are in `test_draw_coordinate_range.py`.
"""

import json
import re
import subprocess
import sys

import klayout.db as kdb
import pytest

from klayout_tools.draw import REQUEST_SCHEMA, draw

_LAYER = [66, 20]
_CLI_TIMEOUT_S = 30
_EDGE = r"erase_um\[{}\]\.rect_um\[{}\] = {}"
_SPAN = r"erase_um\[{}\]\.rect_um spans \d+ dbu on the {} axis"


def _request(params, output):
    return {
        "schema": REQUEST_SCHEMA,
        "params": params,
        "options": {"output": str(output)},
    }


def _write_base(tmp_path, shapes, labels, dbu_um=0.001):
    path = str(tmp_path / "base.gds")
    params = {"dbu_um": dbu_um, "shapes": shapes, "labels": labels}
    draw(_request(params, path))
    return path


def _erase_base(tmp_path, dbu_um=0.001):
    """A 4 x 1 um box and a label inside it, on (66, 20)."""
    shapes = [{"layer": _LAYER, "rect_um": [0, 0, 4, 1]}]
    labels = [{"layer": _LAYER, "text": "A", "at_um": [2, 0.5]}]
    return _write_base(tmp_path, shapes, labels, dbu_um)


def _remaining(tmp_path):
    """``(boxes, labels)`` left on (66, 20) in the written stream."""
    layout = kdb.Layout()
    layout.read(str(tmp_path / "out.gds"))
    shapes = list(layout.top_cell().shapes(layout.layer(*_LAYER)).each())
    boxes = sorted(
        (s.bbox().left, s.bbox().bottom, s.bbox().right, s.bbox().top)
        for s in shapes
        if not s.is_text()
    )
    return boxes, sum(s.is_text() for s in shapes)


def _run_cli(params, cwd):
    """``klt draw --params p.json -o out.gds --format json`` on ``params``."""
    (cwd / "p.json").write_text(json.dumps(params))
    args = [sys.executable, "-m", "klayout_tools.cli", "draw", "--params", "p.json"]
    try:
        return subprocess.run(
            [*args, "-o", "out.gds", "--format", "json"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_CLI_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("klt draw did not finish: an erase window reached KLayout")


def _refused(proc, tmp_path, match):
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert proc.stdout == ""
    error = json.loads(proc.stderr)
    assert error["error"]["command"] == "draw"
    assert re.search(match, error["error"]["message"])
    assert not (tmp_path / "out.gds").exists()


#: ``id: (rect_um, DrawError text)``. ``edge`` rows put one rounded edge on
#: an int32 extreme, where the region boolean stalls; ``span`` rows exceed
#: the span it takes. ``reversed`` rows give the offending corner as ``x1``
#: or ``y0``, which must still be named by its request index. The last row is
#: one database unit short of the maintainer's hanging window.
_EDGE_AT_MAX = _EDGE.format(0, "{}", 2147483.647)
_EDGE_AT_MIN = _EDGE.format(0, "{}", -2147483.648)
_REFUSED = {
    "edge_right_at_max": ([-1, -1, 2147483.647, 2], _EDGE_AT_MAX.format(2)),
    "edge_top_at_max": ([-1, -1, 2, 2147483.647], _EDGE_AT_MAX.format(3)),
    "edge_left_at_min": ([-2147483.648, -1, 1, 2], _EDGE_AT_MIN.format(0)),
    "edge_bottom_at_min": ([-1, -2147483.648, 2, 2], _EDGE_AT_MIN.format(1)),
    "edge_y_max_as_low_corner": (
        [-1, 2147483.647, 2, 2147483.647],
        _EDGE_AT_MAX.format(1),
    ),
    "edge_beyond_int32": ([-1, -1, 4e6, 2], _EDGE.format(0, 2, r"4000000\.0")),
    "reversed_x1_at_max": ([2147483.647, -1, 1, 2], _EDGE_AT_MAX.format(0)),
    "reversed_x1_at_min": ([1, -1, -2147483.648, 2], _EDGE_AT_MIN.format(2)),
    "span_x_beyond": ([-2147483.647, -1, 1, 2], _SPAN.format(0, "x")),
    "span_y_beyond": ([-1, -2147483.647, 2, 1], _SPAN.format(0, "y")),
    "edge_inside_but_span_beyond": ([-1, -1, 2147483.646, 2], _SPAN.format(0, "x")),
}


@pytest.mark.parametrize("rect, match", list(_REFUSED.values()), ids=list(_REFUSED))
def test_erase_window_outside_the_boolean_bounds_is_refused(tmp_path, rect, match):
    base = _erase_base(tmp_path)

    proc = _run_cli({"base_gds": base, "erase_um": [{"rect_um": rect}]}, tmp_path)

    _refused(proc, tmp_path, match)


def test_a_refused_window_leaves_an_earlier_one_unapplied(tmp_path):
    """Every window is converted before the first is applied."""
    base = _erase_base(tmp_path)
    windows = [{"rect_um": [0, 0, 1, 1]}, {"rect_um": [0, 0, 2147483.647, 1]}]

    proc = _run_cli({"base_gds": base, "erase_um": windows}, tmp_path)

    _refused(proc, tmp_path, _EDGE.format(1, 2, 2147483.647))


def test_erase_window_range_follows_the_base_dbu(tmp_path):
    """`1500000 um` is `3e9` database units at the base's 0.0005, and would
    pass at the default unit."""
    base = _erase_base(tmp_path, 0.0005)
    window = [{"rect_um": [0, 0, 1500000.0, 2]}]

    proc = _run_cli({"base_gds": base, "erase_um": window}, tmp_path)

    _refused(proc, tmp_path, _EDGE.format(0, 2, r"1500000\.0") + r".*at dbu_um 0\.0005")


#: ``id: (rect_um, (shapes, labels) erased, boxes remaining, labels left)``.
#: Each window sits one unit inside an extreme, or spans exactly the limit,
#: and must leave the base as before: a window that only touches the box's
#: edge clips nothing, and a label on a window's edge is inside it.
_BOX = (0, 0, 4000, 1000)
_ACCEPTED = {
    "right_max_minus_one": ([2, -1, 2147483.646, 2], (1, 1), [(0, 0, 2000, 1000)], 0),
    "top_max_minus_one": ([-1, 0, 5, 2147483.646], (1, 1), [], 0),
    "left_min_plus_one_span_at_limit": ([-2147483.647, -1, 0, 2], (0, 0), [_BOX], 1),
    "bottom_min_plus_one_span_at_limit": ([-1, -2147483.647, 2, 0], (0, 0), [_BOX], 1),
}


@pytest.mark.parametrize(
    "rect, erased, boxes, labels", list(_ACCEPTED.values()), ids=list(_ACCEPTED)
)
def test_erase_window_inside_the_boolean_bounds_completes(
    tmp_path, rect, erased, boxes, labels
):
    base = _erase_base(tmp_path)

    proc = _run_cli({"base_gds": base, "erase_um": [{"rect_um": rect}]}, tmp_path)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert (report["erased_shape_count"], report["erased_label_count"]) == erased
    assert _remaining(tmp_path) == (boxes, labels)


def test_erase_window_at_the_negative_extreme_clips(tmp_path):
    """A window reaching one unit inside -(2**31) clips a box placed beside
    it exactly as a window anywhere else would."""
    top = -2147483.0
    shapes = [{"layer": _LAYER, "rect_um": [0, top - 0.5, 4, top]}]
    labels = [{"layer": _LAYER, "text": "A", "at_um": [2, top - 0.25]}]
    base = _write_base(tmp_path, shapes, labels)
    window = [{"rect_um": [-1, -2147483.647, 2, top + 0.1]}]

    proc = _run_cli({"base_gds": base, "erase_um": window}, tmp_path)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert (report["erased_shape_count"], report["erased_label_count"]) == (1, 1)
    assert _remaining(tmp_path) == ([(2000, -2147483500, 4000, -2147483000)], 0)
