"""The OASIS coordinate-span limit on ``klt cut`` and ``klt clip`` output.

Both verbs start from a finished layout and hand it to the shared writer,
which holds every cell to the rule ``klt draw`` and ``klt rescale`` apply
(``tests/test_draw_oasis_extent.py``, ``tests/test_rescale_oasis_extent.py``).
KLayout's OASIS writer reports nothing wrong with either stream measured in
issue #10539 and every run exited ``0``: the copy of the rectangle read back
with other corners, that of the small box at the int32 minimum could not be
read at all, and an existing output was replaced.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.rescale_fixture import (
    OASIS_SPAN_LIMIT,
    TOO_WIDE,
    WIDE_LAYER,
    on_axis,
)
from klayout_tools._layout import write_layout
from klayout_tools.cli import main
from klayout_tools.clip import ClipError, run_clip
from klayout_tools.cut import CutError, run_cut

#: The layer ``klt cut`` empties: a small box beside the wide one, so the
#: rules remove something and the wide shape is left for the writer.
_CUT_LAYER = (9, 0)

_CASES = list(TOO_WIDE.values())


def _region(axis):
    """The report's window: all an int32 axis carries, a thin band across."""
    far, near = -2147483.648, 2147483.647
    return (far, -1.0, near, 2.0) if axis == "x" else (-1.0, far, 2.0, near)


def _build(path, corners, axis):
    """One cell ``TOP`` at 0.001 um drawing the wide box on 66/20 and a small
    box on 9/0, as in the report."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*WIDE_LAYER)).insert(on_axis(corners, axis))
    top.shapes(layout.layer(*_CUT_LAYER)).insert(kdb.Box(0, 0, 100, 100))
    write_layout(layout, str(path), RuntimeError)


def _corners(corners, axis):
    """Sorted corner points of the wide box, moved onto ``axis``."""
    box = on_axis(corners, axis)
    return sorted(
        {(x, y) for x in (box.left, box.right) for y in (box.bottom, box.top)}
    )


def _read_back(path, cell):
    """Sorted corner points of every shape ``cell`` of the stream at ``path``
    draws on 66/20, whether it was stored as a rectangle or as a polygon:
    KLayout's OASIS reader gives a clipped rectangle back as four points."""
    layout = kdb.Layout()
    layout.read(str(path))
    points = []
    for shape in layout.cell(cell).shapes(layout.layer(*WIDE_LAYER)).each():
        if shape.is_box():
            box = shape.box
            points += [
                (x, y) for x in (box.left, box.right) for y in (box.bottom, box.top)
            ]
        else:
            points += [(p.x, p.y) for p in shape.polygon.each_point_hull()]
    return sorted(points)


def _verbs(axis):
    """Each verb as ``(library call, error class, output cell, CLI words)``."""
    return {
        "cut": (
            lambda s, o: run_cut(str(s), str(o), layers=[_CUT_LAYER]),
            CutError,
            "TOP",
            ["cut", "--remove-layer", "9/0"],
        ),
        "clip --region": (
            lambda s, o: run_clip(str(s), str(o), region_um=_region(axis)),
            ClipError,
            "CLIP",
            ["clip", "--region", json.dumps(_region(axis))],
        ),
        "clip --cell": (
            lambda s, o: run_clip(str(s), str(o), cell="TOP"),
            ClipError,
            "TOP",
            ["clip", "--cell", "TOP"],
        ),
    }


def _refusal(out_path, cell, axis, span):
    return (
        f"could not write output '{out_path}': cell '{cell}' layer 66/20 shape[0] "
        f"makes the OASIS {axis} span {span} database units (maximum "
        f"{OASIS_SPAN_LIMIT}, including the cell origin)"
    )


_VERBS = ["cut", "clip --region", "clip --cell"]


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(("corners", "span"), _CASES, ids=list(TOO_WIDE))
@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("extension", [".oas", ".oas.gz"])
@pytest.mark.parametrize("existing_output", [False, True], ids=["new", "existing"])
def test_oas_output_of_a_stream_too_wide_for_oasis_is_refused(
    tmp_path, verb, corners, span, axis, extension, existing_output
):
    """The copy is refused before anything is written, naming the output, the
    cell and the shape, with the verb's own error; an existing output is left
    as it was and the input is untouched (issue #10539)."""
    run, error_cls, cell, _ = _verbs(axis)[verb]
    source, out_path = tmp_path / "source.gds", tmp_path / f"out{extension}"
    _build(source, corners, axis)
    original = source.read_bytes()
    if existing_output:
        out_path.write_bytes(b"earlier output")
    entries = set(tmp_path.iterdir())

    with pytest.raises(error_cls) as exc_info:
        run(source, out_path)

    assert str(exc_info.value) == _refusal(out_path, cell, axis, span)
    assert set(tmp_path.iterdir()) == entries
    if existing_output:
        assert out_path.read_bytes() == b"earlier output"
    assert source.read_bytes() == original


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("extension", [".oas", ".oas.gz"])
@pytest.mark.parametrize("existing_output", [False, True], ids=["new", "existing"])
def test_cli_oas_output_of_a_too_wide_stream_is_an_error_envelope(
    tmp_path, capsys, verb, extension, existing_output
):
    """Exit 1, one error envelope on stderr, nothing on stdout, no output, an
    existing one byte-identical."""
    _, _, cell, words = _verbs("x")[verb]
    source, out_path = tmp_path / "wide.gds", tmp_path / f"out{extension}"
    corners, span = TOO_WIDE["report_box"]
    _build(source, corners, "x")
    if existing_output:
        out_path.write_bytes(b"earlier output")

    exit_code = main(
        [words[0], str(source), *words[1:], "-o", str(out_path), "--format", "json"]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {
            "command": words[0],
            "message": _refusal(out_path, cell, "x", span),
        },
    }
    if existing_output:
        assert out_path.read_bytes() == b"earlier output"
    else:
        assert not out_path.exists()


@pytest.mark.parametrize("verb", _VERBS)
def test_cli_oas_refusal_in_text_output_names_the_output(tmp_path, capsys, verb):
    _, _, cell, words = _verbs("x")[verb]
    source, out_path = tmp_path / "wide.gds", tmp_path / "out.oas"
    _build(source, TOO_WIDE["report_box"][0], "x")

    assert main([words[0], str(source), *words[1:], "-o", str(out_path)]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"klt {words[0]}: {_refusal(out_path, cell, 'x', TOO_WIDE['report_box'][1])}\n"
    )
    assert not out_path.exists()


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(("corners", "span"), _CASES, ids=list(TOO_WIDE))
@pytest.mark.parametrize("axis", ["x", "y"])
def test_the_same_stream_is_written_to_gds2_exactly(
    tmp_path, verb, corners, span, axis
):
    """GDS2 carries every coordinate the reader held; the limit is OASIS's."""
    run, _, cell, _ = _verbs(axis)[verb]
    source, out_path = tmp_path / "source.gds", tmp_path / "out.gds"
    _build(source, corners, axis)

    run(source, out_path)

    assert _read_back(out_path, cell) == _corners(corners, axis)


@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("extension", [".oas", ".oas.gz"])
def test_a_span_of_exactly_the_limit_is_written_to_oasis_exactly(
    tmp_path, verb, axis, extension
):
    """The shared rule, not a stricter one: a span at the limit is written
    and reads back with its own corners."""
    run, _, cell, _ = _verbs(axis)[verb]
    source, out_path = tmp_path / "source.gds", tmp_path / f"out{extension}"
    at_limit = (-1073741824, 0, 1073741823, 10)
    _build(source, at_limit, axis)

    run(source, out_path)

    assert _read_back(out_path, cell) == _corners(at_limit, axis)


def test_cut_refuses_for_a_cell_the_rules_did_not_edit(tmp_path):
    """The copy is held to the limit as a whole, as ``klt rescale`` holds
    it: the wide box sits in a child the rules never name, and the copy is
    refused by that cell's name."""
    source, out_path = tmp_path / "source.gds", tmp_path / "out.oas"
    layout = kdb.Layout()
    layout.dbu = 0.001
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(*WIDE_LAYER)).insert(kdb.Box(*TOO_WIDE["report_box"][0]))
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*_CUT_LAYER)).insert(kdb.Box(0, 0, 100, 100))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    write_layout(layout, str(source), RuntimeError)

    with pytest.raises(CutError) as exc_info:
        run_cut(str(source), str(out_path), layers=[_CUT_LAYER])

    assert str(exc_info.value) == _refusal(
        out_path, "CHILD", "x", TOO_WIDE["report_box"][1]
    )
    assert not out_path.exists()


class _CallerError(Exception):
    pass


@pytest.mark.parametrize("extension", [".oas", ".oas.gz"])
@pytest.mark.parametrize("existing_output", [False, True], ids=["new", "existing"])
def test_the_shared_writer_refuses_with_the_callers_error_class(
    tmp_path, extension, existing_output
):
    """Every verb that writes a stream goes through ``write_layout``, so each
    reports the refusal in its own error, before the file is opened."""
    out_path = tmp_path / f"out{extension}"
    if existing_output:
        out_path.write_bytes(b"earlier output")
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP").shapes(layout.layer(*WIDE_LAYER)).insert(
        kdb.Box(*TOO_WIDE["report_box"][0])
    )

    with pytest.raises(_CallerError) as exc_info:
        write_layout(layout, str(out_path), _CallerError)

    assert str(exc_info.value) == _refusal(
        out_path, "TOP", "x", TOO_WIDE["report_box"][1]
    )
    if existing_output:
        assert out_path.read_bytes() == b"earlier output"
    else:
        assert not out_path.exists()
    write_layout(layout, str(tmp_path / "out.gds"), _CallerError)
    assert _read_back(tmp_path / "out.gds", "TOP") == _corners(
        TOO_WIDE["report_box"][0], "x"
    )
