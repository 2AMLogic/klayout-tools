"""Coordinate spans OASIS output can carry (issues #10531, #10534, #10539).

KLayout's OASIS writer takes every coordinate its reader held, and writes a
cell whose x or y span, the cell origin included, exceeds
:data:`OASIS_MAX_SPAN` database units as a rectangle with the wrong corners,
or as a stream it cannot read back. It reports neither.

The limit and the per-cell measure are stated here once. ``klt draw`` applies
them as it places each shape, ``klt rescale`` to every cell of its copy, and
:func:`klayout_tools._c_stdout.write_stream` to every cell of the layout it is
about to write, so all of them refuse the same streams. Each caller names the
exception and the closing words of its own refusal.
"""

from __future__ import annotations

#: Per cell and axis, the largest span OASIS carries.
OASIS_MAX_SPAN = 2**31 - 1


class OasisBounds:
    """Keep absolute positions, dimensions and relative offsets within INT_MAX.

    A span past the limit raises ``error_cls``. ``refusal`` closes the
    message, so each verb reports a span in its own error and words.
    """

    def __init__(self, error_cls: type[Exception], refusal: str = "") -> None:
        self._error_cls = error_cls
        self._refusal = refusal
        # OASIS can encode the first position relative to the cell origin.
        self.left = self.bottom = self.right = self.top = 0

    def include(
        self, left: int, bottom: int, right: int, top: int, source: str
    ) -> None:
        self.left = min(self.left, left)
        self.bottom = min(self.bottom, bottom)
        self.right = max(self.right, right)
        self.top = max(self.top, top)
        # KLayout Box.width()/height() would wrap here. Subtract Python ints.
        for axis, span in (
            ("x", self.right - self.left),
            ("y", self.top - self.bottom),
        ):
            if span > OASIS_MAX_SPAN:
                raise self._error_cls(
                    f"{source} makes the OASIS {axis} span {span} database units "
                    f"(maximum {OASIS_MAX_SPAN}, including the cell origin)"
                    f"{self._refusal}"
                )

    def include_geometry(self, box, source: str, dx: int = 0, dy: int = 0) -> None:
        """Include every copy in an axis-aligned array, before native translation."""
        if not box.empty():
            self.include(
                box.left + min(0, dx),
                box.bottom + min(0, dy),
                box.right + max(0, dx),
                box.top + max(0, dy),
                source,
            )


def include_cell_extent(bounds: OasisBounds, layout, cell, source: str) -> None:
    """Include in ``bounds`` every shape and placement origin ``cell`` holds."""
    for layer in layout.layer_indexes():
        layer_source = f"{source} layer {layout.get_info(layer)}"
        for i, shape in enumerate(cell.shapes(layer).each()):
            shape_source = f"{layer_source} shape[{i}]"
            if shape.is_path():
                # OASIS stores centerline points. A negative end extension
                # puts the end point outside the physical bounding box.
                for point in shape.each_point():
                    bounds.include(point.x, point.y, point.x, point.y, shape_source)
            box = shape.bbox()
            if box.empty() and shape.is_polygon():
                # Once read from GDS2, a polygon whose box is too wide or tall
                # for int32 reports an empty box; its own box holds its extent.
                box = shape.polygon.bbox()
            bounds.include_geometry(box, shape_source)
    for i, inst in enumerate(cell.each_inst()):
        # Placement records encode origins, even for an off-centre child.
        anchor = inst.cplx_trans.disp
        ax, ay = inst.a.x * (inst.na - 1), inst.a.y * (inst.na - 1)
        bx, by = inst.b.x * (inst.nb - 1), inst.b.y * (inst.nb - 1)
        bounds.include(
            anchor.x + min(0, ax) + min(0, bx),
            anchor.y + min(0, ay) + min(0, by),
            anchor.x + max(0, ax) + max(0, bx),
            anchor.y + max(0, ay) + max(0, by),
            f"{source} instance[{i}]",
        )


def require_oasis_span(
    layout, output_format: str, error_cls: type[Exception], refusal: str = ""
) -> None:
    """Hold every cell of ``layout`` to :data:`OASIS_MAX_SPAN` when the stream
    is written as OASIS; any other format is not checked, since it carries
    every coordinate KLayout's reader held.

    Each cell is measured in its own coordinates. ``refusal`` closes each
    message, as it does for :class:`OasisBounds`.
    """
    if output_format != "OASIS":
        return
    for cell in layout.each_cell():
        include_cell_extent(
            OasisBounds(error_cls, refusal), layout, cell, f"cell '{cell.name}'"
        )
