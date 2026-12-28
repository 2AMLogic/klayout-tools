"""Write a copy of a GDSII/OASIS stream with selected shapes removed (issue #9567).

Pure library: :func:`run_cut` returns plain Python data (a JSON-serialisable
``dict``) and never prints, mirroring ``clip.py``. Serialisation and
human-readable formatting live in the CLI command module (``cli/cut_cmd.py``).

Why this exists: a negative control is what shows a clean verdict can fail,
and for a connectivity check the control that matters most is a cut in the
layout. ``klt clip`` keeps a window (flattened) or one cell's subtree
(verbatim) and ``klt draw`` writes from a JSON description only, so no ``klt``
verb could produce "the committed layout minus one trunk". The only route was
a hand-rolled ``klayout.db`` script, which a driver that calls ``klt`` as a
subprocess -- under a ``python3`` without ``klayout.db`` -- cannot commit
beside the evidence it supports.

What is removed: the geometry shapes (boxes, polygons, paths) **drawn directly
in one cell** on the named ``(layer, datatype)`` pairs. Without a box, all of
them; with one, those whose bounding box touches it. A touching shape is
removed whole, never trimmed -- a severed rail wants the trunk gone, and a
trimmed stub would leave the conductor connected around the window. The rule
is the one ``klt inspect --window`` applies, so ``klt inspect --cell C --layer
L/D --window W --shapes`` lists exactly what ``klt cut --remove-cell C
--remove-layer L/D --remove-box W`` removes.

What is never removed: text labels (a pin's label outliving its metal keeps
the control a connectivity failure rather than a missing-pin one), instances,
and anything in a cell no rule named. A shape drawn inside an instance is
reached by naming that cell and expressing the box in its frame; because the
cell definition is edited, every placement of it changes.

Nothing else changes. The stream is read, the selected shapes are erased in
place, and the whole layout is written back through the shared
:func:`~klayout_tools._layout.write_layout` -- no flattening, no renaming, no
renumbering, the same database unit, and the remaining records where the
reader put them. What the copy can carry is therefore what KLayout's reader
held, as for every ``klt``-written stream.

GDSII and OASIS are the recommended output formats. Magic output is
refused because KLayout writes one file per cell and can overwrite
existing cell files beside the output path (issue #10748).

Headless invariant: uses only the pip ``klayout`` package's batch database
API (``klayout.db``) -- no GUI, no Qt, and no dependency on the standalone
``klayout`` application binary.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._c_stdout import magic_output_problem, require_distinct_output
from ._jsonnum import is_finite_number, is_int
from ._layout import load_layout, resolve_top_cell, write_layout
from ._region_box import region_box

#: ``error.code`` of the refusal raised when the rules matched no shape:
#: the one failure a driver committing negative controls wants to tell from
#: the others without parsing the message.
CODE_NOTHING_REMOVED = "nothing_removed"


class CutError(Exception):
    """Raised when no cut copy can be written: an unreadable input, an output
    path that is the input under any name that denotes its file or whose name
    selects Magic output, a request naming no layer, an unknown
    ``cell``/``top``/layer, a malformed or degenerate ``box_um``, rules that
    removed nothing, an OASIS output with a cell whose coordinate span OASIS
    cannot carry, or a write failure.
    ``code`` is the envelope's ``error.code`` -- set only for the
    removed-nothing case. The CLI turns this into a clean stderr message +
    exit code 1, never a traceback.
    """

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def run_cut(
    layout_path: str,
    output_path: str,
    *,
    layers: Sequence[tuple[int, int]],
    cell: str | None = None,
    top: str | None = None,
    box_um: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Write a copy of ``layout_path`` at ``output_path`` with the shapes the
    rules select removed; the input itself is never modified.

    One cell is edited: ``cell`` (anywhere in the stream) when given, else the
    resolved top cell (``top``, or the stream's sole top cell -- ambiguous or
    missing is :class:`CutError`, ``klt clip``'s wording). ``top`` given
    beside ``cell`` is only checked to exist. Only shapes drawn directly in
    that cell are candidates; a shape inside an instance is reached by naming
    the instance's cell.

    ``layers`` are the rules, one per distinct ``(layer, datatype)`` pair in
    the order given. An empty list, or a pair the stream carries nowhere,
    raises :class:`CutError`; a pair the edited cell does not draw on simply
    removes nothing. A pair the stream carries under several layer indices
    (same numbers, different names) is removed from each of them.

    ``box_um``, when given, is a ``(left, bottom, right, top)`` window in
    **micrometres**, in the edited cell's own frame, rounded to the layout's
    database unit. A shape is removed when its bounding box touches the
    window -- boundary contact included -- and is removed whole. A window
    that survives the ``right > left`` / ``top > bottom`` check but rounds to
    zero width or height at the layout's database unit is refused rather than
    read as "nothing is there".

    The name of ``output_path`` selects the stream format. Use ``.gds`` for
    GDSII or ``.oas`` for OASIS. A name that selects KLayout's Magic writer
    (such as ``.mag``, ``.MAG`` or ``.mag.gz``) raises :class:`CutError` before
    the input is read. For OASIS output, every cell of the copy -- those the
    rules did not edit included -- must fit the coordinate span OASIS carries,
    the rule ``klt draw`` and ``klt rescale`` apply (issue #10539); one that
    does not raises :class:`CutError` before anything is written, while GDS2
    carries every coordinate and is not held to it.

    Returns a dict matching the schema ``docs/cli/cut.md`` documents::

        {
            "schema_version": 1,
            "file": <layout_path as provided>,
            "output": <output_path as provided>,
            "top": <str> | None,
            "cell": <name of the edited cell>,
            "layers": [[layer, datatype], ...],
            "box_um": [left, bottom, right, top] | None,
            "dbu_um": <database unit in micrometres, float>,
            "cell_count": <int>,
            "rules": [{"layer": [layer, datatype], "removed": <int>}, ...],
            "removed_total": <int>,
        }

    ``top`` is the top cell the rules fell back to -- the resolved one when
    ``top`` was omitted -- or the ``top`` argument when ``cell`` named the
    edited cell. ``cell_count`` counts every cell of the stream, which the
    copy preserves. ``removed`` counts shapes, never labels; rules that
    matched nothing report ``0``.

    Raises :class:`CutError` (``code`` ``"nothing_removed"``) when the rules
    removed nothing -- no output is written, so a caller cannot commit an
    unchanged copy as a control. Every other failure raises it without a
    code and before anything is written, except a write failure. An
    ``output_path`` that names ``layout_path``'s file is one of them, however
    it is spelled (:func:`~klayout_tools._c_stdout.require_distinct_output`).
    """
    pairs = _distinct_layers(layers)
    box = _validated_box(box_um)
    problem = magic_output_problem(output_path)
    if problem:
        raise CutError(problem)
    require_distinct_output(
        layout_path,
        output_path,
        CutError,
        "--output must differ from the input: klt cut writes a copy, it "
        "never edits a stream in place",
    )

    import klayout.db as kdb  # lazy, as load_layout() does

    layout = load_layout(layout_path, CutError)
    dbu = layout.dbu
    if top is not None and layout.cell(top) is None:
        raise CutError(f"cell '{top}' not found in '{layout_path}'")
    if cell is None:
        scope = resolve_top_cell(layout, top, CutError, path=layout_path)
        top = scope.name
    else:
        scope = layout.cell(cell)
        if scope is None:
            raise CutError(f"cell '{cell}' not found in '{layout_path}'")

    indexes = [
        _layer_indexes(layout, layer, datatype, layout_path)
        for layer, datatype in pairs
    ]
    window = _window_box(kdb, box, dbu)

    rules: list[dict[str, Any]] = []
    for (layer, datatype), layer_indexes in zip(pairs, indexes, strict=True):
        removed = sum(_erase_shapes(scope, index, window) for index in layer_indexes)
        rules.append({"layer": [layer, datatype], "removed": removed})
    removed_total = sum(rule["removed"] for rule in rules)
    if removed_total == 0:
        raise CutError(_nothing_removed(scope.name, pairs, box), CODE_NOTHING_REMOVED)

    write_layout(layout, output_path, CutError)

    return {
        "schema_version": 1,
        "file": layout_path,
        "output": output_path,
        "top": top,
        "cell": scope.name,
        "layers": [[layer, datatype] for layer, datatype in pairs],
        "box_um": list(box) if box is not None else None,
        "dbu_um": dbu,
        "cell_count": layout.cells(),
        "rules": rules,
        "removed_total": removed_total,
    }


def _distinct_layers(layers: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """The rules: every ``(layer, datatype)`` pair once, in the order given.

    A malformed pair and an empty list are both refused -- the latter is a
    request that cannot remove anything.
    """
    pairs: list[tuple[int, int]] = []
    for pair in layers:
        shaped = isinstance(pair, (tuple, list)) and len(pair) == 2
        if not shaped or not all(is_int(value) and value >= 0 for value in pair):
            raise CutError(
                "layers entries must be (layer, datatype) pairs of "
                f"non-negative integers, got {pair!r}"
            )
        if (pair[0], pair[1]) not in pairs:
            pairs.append((pair[0], pair[1]))
    if not pairs:
        raise CutError("nothing to remove: pass at least one --remove-layer")
    return pairs


def _validated_box(
    box_um: tuple[float, float, float, float] | None,
) -> tuple[float, float, float, float] | None:
    """Reject a box that is not four finite numbers with some area."""
    if box_um is None:
        return None
    try:
        values = tuple(box_um)
    except TypeError:
        values = ()
    if len(values) != 4 or not all(is_finite_number(value) for value in values):
        raise CutError(
            "--remove-box must be four finite numbers [left, bottom, right, "
            f"top] in micrometres, got {box_um!r}"
        )
    left, bottom, right, top = values
    if right <= left or top <= bottom:
        raise CutError(
            "--remove-box must have right > left and top > bottom, got "
            f"[{left}, {bottom}, {right}, {top}]"
        )
    return float(left), float(bottom), float(right), float(top)


def _layer_indexes(layout: Any, layer: int, datatype: int, path: str) -> list[int]:
    """Every layer index carrying ``(layer, datatype)``.

    A pair the stream carries nowhere is a request error (a typo in a layer
    number); one the edited cell does not draw on is not -- it removes
    nothing, and the per-rule count says so.
    """
    indexes = [
        index
        for index in layout.layer_indexes()
        if (info := layout.get_info(index)).layer == layer and info.datatype == datatype
    ]
    if not indexes:
        raise CutError(f"layer {layer}/{datatype} not found in '{path}'")
    return indexes


def _window_box(
    kdb: Any, box: tuple[float, float, float, float] | None, dbu: float
) -> Any:
    """The removal box as an integer database-unit ``Box``, or ``None``.

    A box with area in micrometres can still round to zero width or height
    at the layout's database unit; that is refused with ``klt clip --region``'s
    own wording rather than silently selecting nothing.
    """
    if box is None:
        return None
    window = region_box(kdb, box, dbu, CutError, "--remove-box")
    if window.width() <= 0 or window.height() <= 0:
        left, bottom, right, top = box
        raise CutError(
            f"--remove-box [{left}, {bottom}, {right}, {top}] rounds to "
            f"zero width or height at this layout's dbu={dbu} -- widen "
            "the box or use a finer-dbu input"
        )
    return window


def _erase_shapes(scope: Any, layer_index: int, window: Any) -> int:
    """Erase the cell's own geometry on ``layer_index`` that ``window``
    touches (all of it when ``window`` is ``None``); return how many.

    The doomed shapes are collected before the first erase, since erasing
    invalidates the reference erased; the others stay valid. Labels are
    skipped by the ``is_text`` test.
    """
    shapes = scope.shapes(layer_index)
    doomed = [
        shape
        for shape in shapes.each()
        if not shape.is_text() and (window is None or shape.bbox().touches(window))
    ]
    for shape in doomed:
        shapes.erase(shape)
    return len(doomed)


def _nothing_removed(
    cell_name: str,
    pairs: list[tuple[int, int]],
    box: tuple[float, float, float, float] | None,
) -> str:
    where = (
        ""
        if box is None
        else f" inside --remove-box [{box[0]}, {box[1]}, {box[2]}, {box[3]}]"
    )
    names = ", ".join(f"{layer}/{datatype}" for layer, datatype in pairs)
    return (
        f"nothing removed from cell '{cell_name}': no shape on layer(s) "
        f"{names}{where} -- no output written"
    )
