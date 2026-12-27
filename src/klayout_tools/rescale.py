"""Rewrite a GDSII/OASIS stream at a chosen, coarser database unit, exactly
(issue #10340).

Pure library: :func:`run_rescale` returns plain Python data (a
JSON-serialisable ``dict``) and never prints, mirroring ``cut.py``.
Serialisation and human-readable formatting live in the CLI command module
(``cli/rescale_cmd.py``).

Why this exists: a deck can require one database unit -- gf180mcu's runset
emits a whole-design ``DBU`` marker unless ``layout.dbu == 0.001`` -- and no
``klt`` verb used to move an *existing* stream onto it. ``klt gen-compose``
picks the composed unit itself, ``klt clip``/``klt cut``/``klt gen`` keep the
input's or the PDK's unit and take none, and ``klt draw`` takes one only for
shapes described in JSON. A stream drawn at 0.0005 could not be brought to
0.001 except by regenerating it (whose generators may have changed geometry)
or by editing GDS records by hand.

What it does: every stored database value -- each coordinate, a path's width
and extensions, a text's anchor and size, an instance's displacement and
array vectors -- is divided by one whole ``factor``, the target unit over the
stream's own, and the unit itself is rewritten. Stored values and cell-local
shape outlines must both fit the target grid. A finer or nonmultiple target
and any off-grid coordinate are refused before writing. Grid checks and
unit conversion use
:func:`klayout_tools.gen_compose_dbu.rescale_stream`, the whole-stream form
of what ``klt gen-compose`` takes per block.

Nothing else changes. The stream is read, rescaled in place, and written
back through the shared :func:`~klayout_tools._layout.write_layout` -- no
flattening, no renaming, every cell of the stream including those under a
second top cell. What the copy can carry is what KLayout's reader held, as
for every ``klt``-written stream. OASIS cannot carry a cell whose x or y
span, the cell origin included, exceeds ``2**31 - 1`` database units, and
KLayout's writer silently writes such a cell wrong or as a stream it cannot
read, so an OASIS copy with such a cell is refused before anything is
written, by the rule ``klt draw`` applies (issue #10534); a GDS2 copy of
the same stream is written.

The copy is one GDSII or OASIS file. An output name that selects KLayout's
Magic writer is refused (issue #10742): a Magic layout is one file per cell
and stores no database unit, so it cannot be staged as one file or carry the
target.

Headless invariant: uses only the pip ``klayout`` package's batch database
API (``klayout.db``) -- no GUI, no Qt, and no dependency on the standalone
``klayout`` application binary.
"""

from __future__ import annotations

import os
from tempfile import TemporaryDirectory
from typing import Any

from ._c_stdout import output_dbu_problem, stream_format
from ._jsonnum import is_finite_number
from ._layout import load_layout, write_layout
from .draw_validation import _oasis_cell_extent, _OasisBounds
from .gen_compose_dbu import DbuReconcileError, rescale_stream


class RescaleError(Exception):
    """Raised when no rescaled stream can be written: an unreadable input, a
    ``target_dbu`` that is not a positive finite number or that the output's
    stream format cannot carry, an output name that selects Magic output, an
    output path that is the input, a target unit the stream's own does not
    divide a whole number of times (a finer one included), a stored value the
    factor does not divide, a rescaled cell whose coordinate span OASIS output
    cannot carry, or a write failure. The CLI turns this into a clean stderr
    message + exit code 1, never a traceback."""


def _selects_magic_writer(output_name: str) -> bool:
    """Whether KLayout writes ``output_name`` with its Magic writer, by the
    same name-to-format selection the shared writer applies."""
    import klayout.db as kdb  # lazy, as in _layout.load_layout()

    return stream_format(output_name, kdb.SaveLayoutOptions()) == "MAG"


#: How a refused OASIS coordinate span closes its message, as this verb's
#: other refusals close theirs.
_SPAN_REFUSAL = ", so the request is refused and no output is written"


def _require_oasis_span(output_name: str, layout) -> None:
    """Refuse a rescaled stream with a cell OASIS cannot carry (issue #10534).

    KLayout's OASIS writer takes every coordinate its reader held, and writes
    a cell whose x or y span, the cell origin included, exceeds ``2**31 - 1``
    database units as a rectangle with the wrong corners, or as a stream it
    cannot read back. It reports neither. The rule is ``klt draw``'s, on
    every cell of the stream after it was divided by the factor. GDS2 output
    carries each such coordinate and is not checked.
    """
    import klayout.db as kdb  # lazy, as in _layout.load_layout()

    if stream_format(output_name, kdb.SaveLayoutOptions()) != "OASIS":
        return
    for cell in layout.each_cell():
        _oasis_cell_extent(
            _OasisBounds(RescaleError, _SPAN_REFUSAL),
            layout,
            cell,
            f"cell '{cell.name}'",
        )


def run_rescale(
    layout_path: str, output_path: str, *, target_dbu: float
) -> dict[str, Any]:
    """Write a copy of ``layout_path`` at ``output_path`` with its database
    unit rewritten from the stream's own to ``target_dbu`` (micrometres); the
    input itself is never modified.

    ``target_dbu`` must be a positive finite number, and one the stream's own
    unit divides a whole number of times: the ``factor`` every stored value is
    divided by. A finer target, or one that is not a whole multiple, raises
    :class:`RescaleError`; so does a stream carrying any value the factor does
    not divide, including an off-grid outline vertex even if its path's
    stored width divides. Every cell is checked before writing. A target equal
    to the stream's own unit is ``factor`` ``1``: the stream is copied as it
    is, its unit written back exactly as given.

    ``target_dbu`` must also be a unit the stream format ``output_path``
    names can carry (:func:`klayout_tools._stream_dbu.stream_dbu_problem`).
    KLayout writes an OASIS unit above one metre as a stream it cannot read
    back, and a GDS2 unit below the ``UNITS`` record's range as zero, so one
    the format cannot carry is refused before the input is read (issue
    #10381). An ``output_path`` whose name selects KLayout's Magic writer is
    refused at the same point (issue #10742): the write is staged as the one
    file that name gives, a Magic layout is one file per cell, and none of
    them stores the database unit.

    For OASIS output, every cell of the rescaled stream must also fit the
    coordinate span OASIS carries (:func:`_require_oasis_span`, issue
    #10534); one that does not is refused before anything is written.

    Returns a dict matching the schema ``docs/cli/rescale.md`` documents::

        {
            "schema_version": 1,
            "file": <layout_path as provided>,
            "output": <output_path as provided>,
            "source_dbu_um": <the input stream's database unit, float>,
            "target_dbu_um": <target_dbu as given, float>,
            "factor": <target_dbu_um / source_dbu_um, int>,
            "cell_count": <int>,
        }

    ``cell_count`` counts every cell of the stream, all of which the copy
    preserves and rescales.

    Raises :class:`RescaleError` for a missing/unreadable input layout, a bad
    ``target_dbu``, an ``output_path`` that selects Magic output or that is
    ``layout_path``, a lossy request, a cell too wide for OASIS output, or a
    write failure. The output path is updated atomically after a successful
    write.
    """
    if not is_finite_number(target_dbu) or target_dbu <= 0:
        raise RescaleError(
            "target_dbu must be a positive finite number of micrometres, "
            f"got {target_dbu!r}"
        )
    # The requested name selects both the stream format and compression.
    output_name = os.path.basename(output_path)
    if _selects_magic_writer(output_name):
        raise RescaleError(
            f"Magic output is not supported: '{output_path}' selects KLayout's "
            "Magic writer, and a Magic file does not store the database unit, "
            "so the request is refused and no output is written -- name a "
            "GDSII (.gds) or OASIS (.oas) output instead"
        )
    problem = output_dbu_problem(output_name, target_dbu)
    if problem:
        raise RescaleError(
            f"the target dbu={target_dbu} {problem}, so the request is refused "
            "and no output is written"
        )
    destination = (
        os.path.realpath(output_path) if os.path.islink(output_path) else output_path
    )
    try:
        same_file = os.path.samefile(layout_path, destination)
    except (FileNotFoundError, NotADirectoryError):
        same_file = os.path.realpath(destination) == os.path.realpath(layout_path)
    except OSError as exc:
        raise RescaleError(f"could not compare input and output paths: {exc}") from exc
    if same_file:
        raise RescaleError(
            "--output must differ from the input: klt rescale writes a copy, "
            "it never edits a stream in place"
        )

    layout = load_layout(layout_path, RescaleError)
    source_dbu = layout.dbu
    try:
        factor = rescale_stream(layout, target_dbu)
    except DbuReconcileError as exc:
        raise RescaleError(f"'{layout_path}' {exc}") from exc

    cell_count = layout.cells()
    _require_oasis_span(output_name, layout)
    try:
        with TemporaryDirectory(
            dir=os.path.dirname(destination) or ".", prefix=".klt-rescale-"
        ) as staging_dir:
            staged_path = os.path.join(staging_dir, output_name)
            write_layout(layout, staged_path, RescaleError)
            os.replace(staged_path, destination)
    except (OSError, RescaleError) as exc:
        detail = exc.__cause__ or exc
        raise RescaleError(f"could not write output '{output_path}': {detail}") from exc

    return {
        "schema_version": 1,
        "file": layout_path,
        "output": output_path,
        "source_dbu_um": source_dbu,
        "target_dbu_um": target_dbu,
        "factor": factor,
        "cell_count": cell_count,
    }
