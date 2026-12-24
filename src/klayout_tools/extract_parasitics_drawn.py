"""Whole-layout drawn regions the ``klt extract --parasitics`` pass reads
(issue #10570, split out of :mod:`klayout_tools.extract_parasitics` when that
size-ratchet-capped module had to grow: the function itself is unchanged).

A leaf -- it imports only ``klayout.db`` -- and, like the rest of the
parasitics subsystem, a **private implementation module, not part of the
public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


def _drawn_region(
    layout: kdb.Layout, top_cell: kdb.Cell, drawn_layer: tuple[int, int] | None
) -> kdb.Region:
    """The merged union of ``drawn_layer``'s geometry everywhere under
    ``top_cell`` -- the whole-layout counterpart of
    :func:`_instance_drawn_mask` (which skips depth 0), used by the
    per-fragment square count to tell a conductor fragment's free ends from
    its device interfaces (issue #2359).

    Read from the **layout layer index** (``layout.find_layer``), never from
    an ``l2n.register()`` handle, for the reason spelled out in
    :func:`_instance_drawn_mask`'s docstring: the two are unrelated integer
    spaces. Read here rather than reusing ``extract.py``'s own like-named
    locals because those have had the recognised device geometry (drawn
    resistor bodies, transistor gates) cut out of them by the time the
    parasitics pass runs -- which is exactly the geometry whose *absence*
    marks a device interface, so a fragment measured against them would find
    no cut edge anywhere.

    **Always merged, never trusting ``Region.is_merged()``**: the merged flag
    can read ``True`` on a region that still holds separate, abutting (even
    duplicate) polygons, and ``Edges.inside_part`` -- the primitive that
    finds cut edges -- does not apply merged semantics on the fly. An
    unmerged drawn layer would report a shared edge between two abutting
    drawn boxes as a boundary and find no cut at all, silently disabling the
    direction correction on the very geometry it exists for.

    Returns an empty ``Region`` when ``drawn_layer`` is ``None`` or the layer
    carries no shapes in the stream, in which case no fragment on that role
    ever acquires a device-interface port.
    """
    import klayout.db as kdb

    if drawn_layer is None:
        return kdb.Region()
    layer_index = layout.find_layer(*drawn_layer)
    if layer_index is None:
        return kdb.Region()
    return kdb.Region(top_cell.begin_shapes_rec(layer_index)).merged()
