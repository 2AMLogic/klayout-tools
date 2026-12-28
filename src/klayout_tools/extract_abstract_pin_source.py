"""Where an abstracted cell's resolved pins came from (issue #9929).

``abstracted_cells[].resolution_source`` is the record a reader of a
committed ``klt lvs`` report consults to learn how a black box's pins were
resolved. Inline extraction draws the texts ``layout.abstract_cell_pins``
declares (issue #9145) into the loaded layout before
:func:`~klayout_tools.extract_abstract._resolve_abstract_cell_pins` reads
the cell, so without provenance a cell whose own labels a generator
stripped reads ``"in_cell_labels"`` exactly like a labelled one.

:func:`resolution_source` tells them apart from two reads of the same cell:
:func:`~klayout_tools.extract_abstract.in_cell_pin_labels` before the
request drew anything (the labels the file carries) and after (every label
the cell resolves). A LEF merge is beside it: ``"lef_abstract"`` and the
merged ``lef_path`` are reported as before.

:data:`CellLabels` is one cell's
:func:`~klayout_tools.extract_abstract.in_cell_pin_labels` result,
``{<pin name>: [(<access point>, <probe role>), ...]}``; :data:`FileLabels`
keys it by cell index.
"""

from __future__ import annotations

import klayout.db as kdb

CellLabels = dict[str, list[tuple[kdb.Point, str]]]

FileLabels = dict[int, CellLabels]


def resolution_source(labelled: CellLabels, file_labels: CellLabels | None) -> str:
    """``resolution_source`` of a cell whose pins resolve from ``labelled``.

    ``file_labels`` is the same cell's labels as the file carried them;
    ``None`` when the request declared nothing. Every label in ``labelled``
    that the file carried reads ``"in_cell_labels"`` and every one the
    request drew ``"request"``; a cell with both reads
    ``"in_cell_labels+request"``. A declared point repeating a label the
    file carries is not drawn again, so it stays the file's.
    """
    if file_labels is None:
        return "in_cell_labels"
    carried = {
        (name, point.x, point.y, role)
        for name, points in file_labels.items()
        for point, role in points
    }
    keys = [
        (name, point.x, point.y, role)
        for name, points in labelled.items()
        for point, role in points
    ]
    if all(key in carried for key in keys):
        return "in_cell_labels"
    if any(key in carried for key in keys):
        return "in_cell_labels+request"
    return "request"
