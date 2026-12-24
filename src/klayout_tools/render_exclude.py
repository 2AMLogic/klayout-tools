"""In-memory cell and datatype exclusion for ``klt render`` (issue #9381).

Post-fill full-die streams carry dummy-fill cells (``*_fill_cell``,
``METAL*_FILL``) and fill datatypes that paint the core as an opaque wash.
``--exclude-cells`` and ``--exclude-datatypes`` drop them from the copy the
offscreen view shows; the stream on disk is never written, and ``layers[]``
keeps describing that stream.

The filtering happens in a standalone ``klayout.db`` layout *before*
``LayoutView.show_layout()`` hands it to the view, never by editing the
layout of a view that has already loaded it. On the pinned klayout (0.30)
that is unsafe: deleting the cellview's active cell segfaults, and deleting
any other cell leaves the view drawing the deleted geometry (both reproduced
2026-12-08). ``kdb.Layout.read()`` plus ``show_layout()`` writes the images
``LayoutView.load_layout()`` writes, byte for byte.

``delete_cell`` removes a cell with every instance of it but not its
children: a child no longer instanced anywhere becomes a top cell, which
the view would then draw at the origin. So every cell that was reachable
only through a deleted cell is deleted with it, while a child another kept
cell still instances survives.

Headless like the rest of ``render.py``.
"""

from __future__ import annotations

import os
from collections.abc import Set
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from ._c_stdout import native_stdout_to_stderr, read_layout
from ._jsonnum import is_int
from ._magic_input import MagicInputError, refuse_magic_input

if TYPE_CHECKING:
    import klayout.db as kdb
    import klayout.lay as lay


def load_view_layout(
    view: lay.LayoutView,
    path: str,
    top: str | None,
    exclude_cells: list[str] | None,
    exclude_datatypes: list[int] | None,
    error_cls: type[Exception],
) -> None:
    """Load ``path`` into ``view``'s single cellview, without the excluded
    cells and datatypes; raise ``error_cls`` when one cannot be honored.

    For a regular file without exclusions this uses ``view.load_layout``.
    Pipe input and exclusions use the shared reader before showing the layout.

    * ``exclude_cells`` -- cell-name globs, ``fnmatch`` semantics and
      case-sensitive. Every cell whose name matches any glob is deleted,
      with every instance of it and every cell that was reachable only
      through it; a cell another kept cell still instances survives. A
      glob matching no cell removes nothing.
    * ``exclude_datatypes`` -- datatypes whose shapes, on any layer and in
      every cell, are cleared. The layers stay declared, so a layer whose
      shapes were all cleared still gets its (blank) per-layer PNG.

    Both are display only. ``top`` is the cell ``--top`` names, or ``None``
    when the stream is rendered without it. A Magic layout raises
    ``error_cls`` before anything is shown (issue #10749). If the file
    cannot be read, the caller receives KLayout's own error and can label
    it like any other unreadable layout.

    Raises ``error_cls`` if an entry is malformed (a blank glob, or a
    datatype that is not a non-negative integer), if ``exclude_cells``
    matches ``top``, or -- when ``top`` is ``None`` -- if it matches every
    top cell of the stream: the last two would draw nothing, which must not
    pass for a render. The error is raised before ``view`` shows anything.
    """
    # Imported lazily, mirroring render.py's lazy `klayout.lay` import, so
    # `klt --version` and argument parsing don't pay the module's load cost.
    import klayout.db as kdb

    patterns = _checked_globs(exclude_cells, error_cls)
    datatypes = _checked_datatypes(exclude_datatypes, error_cls)
    if not patterns and not datatypes and os.path.isfile(path):
        refuse_magic_input(path, error_cls)
        with native_stdout_to_stderr():
            view.load_layout(path, False)
        return

    layout = kdb.Layout()
    try:
        read_layout(layout, path)
    except MagicInputError as exc:
        raise error_cls(str(exc)) from exc
    if patterns:
        _delete_cells(layout, top, patterns, error_cls)
    for index in layout.layer_indexes():
        if layout.get_info(index).datatype in datatypes:
            layout.clear_layer(index)
    view.show_layout(layout, False)


def _checked_globs(
    exclude_cells: list[str] | None, error_cls: type[Exception]
) -> list[str]:
    """The globs as given, without verbatim repeats; a blank one raises."""
    if exclude_cells is None:
        return []
    patterns: list[str] = []
    for pattern in exclude_cells:
        if not isinstance(pattern, str) or not pattern.strip():
            raise error_cls(
                "--exclude-cells entries must be non-empty cell-name globs, "
                f"got {pattern!r}"
            )
        if pattern not in patterns:
            patterns.append(pattern)
    return patterns


def _checked_datatypes(
    exclude_datatypes: list[int] | None, error_cls: type[Exception]
) -> set[int]:
    """The datatypes as a set; anything but a non-negative integer raises
    (``True`` is an ``int`` to Python, not a datatype)."""
    if exclude_datatypes is None:
        return set()
    datatypes: set[int] = set()
    for datatype in exclude_datatypes:
        if not is_int(datatype) or datatype < 0:
            raise error_cls(
                "--exclude-datatypes entries must be non-negative integers, "
                f"got {datatype!r}"
            )
        datatypes.add(datatype)
    return datatypes


def _delete_cells(
    layout: kdb.Layout, top: str | None, patterns: list[str], error_cls: type[Exception]
) -> None:
    doomed = {
        cell.cell_index()
        for cell in layout.each_cell()
        if any(fnmatchcase(cell.name, pattern) for pattern in patterns)
    }
    if not doomed:
        return

    tops = [cell.cell_index() for cell in layout.top_cells()]
    kept = [index for index in tops if index not in doomed]
    if top is not None and layout.cell(top).cell_index() in doomed:
        matching = [pattern for pattern in patterns if fnmatchcase(top, pattern)]
        raise error_cls(
            f"--exclude-cells {matching[0]!r} matches the --top cell {top!r}: "
            "the top cell cannot be excluded"
        )
    if top is None and tops and not kept:
        names = ", ".join(layout.cell(index).name for index in tops)
        raise error_cls(
            f"--exclude-cells matches every top cell of the stream ({names}): "
            "nothing would be left to render"
        )

    # Cells the kept tops still reach once the matched ones are gone; the
    # rest of what was reachable is deleted with them, or it would become
    # a top cell.
    orphans = _reachable(layout, tops) - _reachable(layout, kept, doomed)
    layout.delete_cells(sorted(doomed | orphans))


def _reachable(
    layout: kdb.Layout, roots: list[int], skip: Set[int] = frozenset()
) -> set[int]:
    """Cell indices of ``roots`` and of every cell below them, not
    descending into a cell in ``skip``."""
    seen: set[int] = set()
    stack = list(roots)
    while stack:
        index = stack.pop()
        if index not in seen and index not in skip:
            seen.add(index)
            stack.extend(layout.cell(index).each_child_cell())
    return seen
