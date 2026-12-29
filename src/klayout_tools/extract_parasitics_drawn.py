"""Whole-layout drawn regions the ``klt extract --parasitics`` pass reads
(issue #10570, split out of :mod:`klayout_tools.extract_parasitics` when that
size-ratchet-capped module had to grow: the functions themselves are
unchanged; ``_role_drawn_regions`` followed in issue #11237 for the same
reason).

A leaf -- it imports ``klayout.db`` and, for type hints only, the deck type
-- and, like the rest of the parasitics subsystem, a **private
implementation module, not part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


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


def _role_drawn_regions(
    layout: kdb.Layout | None,
    top_cell: kdb.Cell | None,
    deck: ExtractionDeck,
    non_metal_role_names: set[str],
) -> dict[str, kdb.Region]:
    """One :func:`_drawn_region` per conductor role, keyed by the role name
    :func:`_compute_parasitics` uses (``"poly"``/``"diffusion"``, and
    ``"metal<i>"`` per metal level) -- the device-interface half of the
    per-fragment square count's port question (issue #2359).

    Built once per *role*, never per net: one recursive shape scan per
    conductor layer, independent of net count. Every level of
    ``deck.metals`` is read, coefficient or not: the non-adjacent-overlap
    diagnostic (issue #10570) needs each intervening level's drawn union as
    its shield, and the square count simply never looks a coefficient-less
    level up. Returns an empty dict when ``layout``/``top_cell`` are absent
    (``_compute_parasitics`` is callable without them), in which case no
    fragment anywhere acquires a device-interface port, every fragment falls
    back to the whole-fragment fit, and no overlap finding is reported.
    """
    if layout is None or top_cell is None:
        return {}
    role_drawn_layer = {"diffusion": deck.active, "poly": deck.poly}
    role_drawn_layer.update({level.name: level.layer for level in deck.sub_metals})
    drawn = {
        role_name: _drawn_region(layout, top_cell, role_drawn_layer.get(role_name))
        for role_name in non_metal_role_names
    }
    drawn.update(
        {
            f"metal{i}": _drawn_region(layout, top_cell, layer)
            for i, layer in enumerate(deck.metals)
        }
    )
    return drawn
