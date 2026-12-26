"""The one flattened-and-merged region rule of ``klt stats`` and ``klt
polygons``.

``klt stats`` reduces a layer's merged geometry to ``merged_area_um2``
(issue #3107); ``klt polygons`` returns the polygons behind that number as
vertex lists (issue #11108). Both read the same region from here, so the
figure and the polygons can never drift apart, and no verb repeats the
flatten-and-merge incantation.

Headless invariant: uses the pip ``klayout`` package's batch database API
(``klayout.db``) only -- no GUI, no Qt. Runnable in CI.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


def merged_region(top_cell: kdb.Cell | None, layer_index: int) -> kdb.Region:
    """The flattened, boolean-merged (unioned) region of one layer under
    ``top_cell``, with KLayout's default coherence.

    A ``Region`` over ``top_cell``'s recursive shape iterator -- every
    instance in the hierarchy, each array element included, carried into
    ``top_cell``'s frame -- keeps only area-bearing shapes (boxes, polygons,
    paths); texts are ignored. Shapes that touch only at a corner merge into
    one polygon whose hull visits the shared corner twice. ``top_cell``
    ``None`` gives an empty ``Region``.
    """
    # Imported lazily, matching _layout.load_layout()'s lazy `klayout.db` import.
    import klayout.db as kdb

    if top_cell is None:
        return kdb.Region()
    return kdb.Region(top_cell.begin_shapes_rec(layer_index)).merged()
