"""Every top cell of a multi-top stream in ``klt render`` (issue #9419).

Without ``--top`` the images are documented to cover every top cell, and
``layers[]`` counts shapes across all of them. But ``LayoutView.load_layout``
leaves the view's one cellview addressing a *single* top cell, so a
multi-top stream rendered that cell alone: the other tops were absent from
``overview.png`` and from their per-layer PNGs while ``layers[]`` still
counted them, and ``actual_extent`` described the one cell drawn.

:func:`show_every_top` repairs that by handing the view a copy of the
stream in which one synthetic wrapper cell instantiates every top cell, and
making that wrapper the cellview's cell -- so ``max_hier``, ``zoom_fit`` and
``--fit geometry`` all reach every top. The copy is a standalone
``klayout.db`` layout handed to ``LayoutView.show_layout()`` rather than an
edit to the layout the view has already loaded, so the view takes the final
hierarchy in one go; in the same viewport its images match ``load_layout``'s
pixel for pixel (``tests/test_render_multi_top.py``). The stream on disk is
never written, a single-top stream and a ``--top`` render keep the
``load_layout`` path they had, and ``layers[]`` -- which ``layers_report``
derives from the file -- never sees the wrapper.

Headless like the rest of ``render.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.lay as lay

#: Name of the synthetic cell instantiating every top cell. KLayout keeps
#: cell names unique, so a stream that already uses it keeps its own cell and
#: the wrapper gets another name (``KLT_ALL_TOP_CELLS$1``).
WRAPPER_CELL_NAME = "KLT_ALL_TOP_CELLS"


def show_every_top(
    view: lay.LayoutView, top: str | None, error_cls: type[Exception]
) -> None:
    """Make ``view``'s cellview address every top cell of the stream it shows.

    A no-op unless ``top`` is ``None`` and the stream has more than one top
    cell: a ``--top`` render addresses that cell (``render._prepare_view``)
    and a single-top stream is already shown whole, both unchanged. With
    several tops, the view is shown a copy of its layout in which one
    synthetic cell (``WRAPPER_CELL_NAME``) instantiates every top cell, and
    that cell becomes the one the cellview addresses.

    Call it right after the stream is loaded and before a ``--lyp`` palette
    is applied, since showing a layout resets the view's layer nodes.

    Raises ``error_cls`` if the view does not end up addressing the wrapper.
    """
    # Imported lazily, mirroring layers.py's lazy `klayout.db` import, so
    # `klt --version` and argument parsing don't pay the module's load cost.
    import klayout.db as kdb

    if top is not None:
        return
    shown = view.cellview(0).layout()
    # Collected before the wrapper exists: once created, the wrapper -- no
    # parent yet -- is a top cell of its own.
    tops = [cell.name for cell in shown.top_cells()]
    if len(tops) < 2:
        return

    wrapped = shown.dup()
    wrapper = wrapped.create_cell(WRAPPER_CELL_NAME)
    for name in tops:
        wrapper.insert(kdb.CellInstArray(wrapped.cell(name).cell_index(), kdb.Trans()))

    cellview = view.cellview(view.show_layout(wrapped, False))
    cellview.set_cell_name(wrapper.name)
    # `wrapper.name` names a cell of `wrapped`, so this is not expected to
    # fail -- checked anyway (`cellview.cell is None` on an unknown name)
    # rather than trusting that invariant silently: what an unaddressed
    # cellview draws is a silent wrong answer, not a loud failure.
    if cellview.cell is None:
        raise error_cls(
            f"could not show the top cells of the stream through cell {wrapper.name!r}"
        )
