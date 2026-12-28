"""The non-metal conductor roles of ``klt extract --parasitics`` Pass 1, and
the instance-drawn mask of a conductor layer.

Split out of :mod:`klayout_tools.extract_parasitics` (moved byte-for-byte)
to keep that module inside its size ratchet when the poly role gained the
dead-end gate-poly measurement of
:mod:`klayout_tools.extract_poly_dead_end` (issue #9918). A **private
implementation module, not part of the public API**, and a leaf: it imports
no extraction module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck


def _build_non_metal_roles(
    deck: ExtractionDeck, layer_index: dict[str, int], parasitics_deck: ParasiticsDeck
) -> list[tuple[str, Any, list[int], list[int]]]:
    """``(role name, LayerRC, [include indices], [subtract indices])`` for
    every non-metal role that has both a coefficient set and at least one
    present layer, or poly geometry used for cross-layer coupling. The
    roles are ordered diffusion then poly. The subtract list is empty except for the
    poly role, which removes the transistor gate regions. Metal roles are
    handled separately in :func:`_measure_metal_roles` since they participate
    in the vertical-overlap coupling pass.

    Every declared MOS flavour's own SD/gate registrations (issue #1111,
    ``layer_index[f"nfet_sd_{flavour}"]`` etc. -- see ``_extract_netlist``'s
    own registration loop) are folded in alongside the default ``nfet_sd``/
    ``pfet_sd``/``nfet_gate``/``pfet_gate`` indices, so a flavoured
    transistor's own diffusion/gate geometry is measured (or excluded from
    the poly role) exactly like an unflavoured one -- neither role would
    otherwise "see" it at all, silently under-measuring a net that happens
    to carry a flavoured device."""
    flavour_sd_indices: list[int] = []
    flavour_gate_indices: list[int] = []
    for flavour in deck.mos_flavours:
        flavour_sd_indices.append(layer_index[f"nfet_sd_{flavour.flavour}"])
        flavour_sd_indices.append(layer_index[f"pfet_sd_{flavour.flavour}"])
        flavour_gate_indices.append(layer_index[f"nfet_gate_{flavour.flavour}"])
        flavour_gate_indices.append(layer_index[f"pfet_gate_{flavour.flavour}"])

    # Each tuple's leading `str` is the role name reported in a net's
    # `by_layer[]` breakdown (issue #1701) -- `"diffusion"`/`"poly"`, matching
    # the `ParasiticsDeck` field name the coefficient came from.
    non_metal_roles: list[tuple[str, Any, list[int], list[int]]] = []
    if parasitics_deck.diffusion is not None:
        non_metal_roles.append(
            (
                "diffusion",
                parasitics_deck.diffusion,
                [layer_index["nfet_sd"], layer_index["pfet_sd"], *flavour_sd_indices],
                [],
            )
        )
    if parasitics_deck.poly is not None or "poly" in parasitics_deck.cross_layer_roles:
        # Exclude the transistor gate regions from the poly role (issue #226):
        # gate poly sits over the channel (not the substrate these coefficients
        # describe) and its capacitance is already in the device model, so the
        # nfet/pfet gate shapes are subtracted from the net's poly shapes before
        # measuring. These registrations back the device connectivity too and
        # are left untouched -- only the parasitic measurement subtracts them.
        non_metal_roles.append(
            (
                "poly",
                parasitics_deck.poly,
                [layer_index["poly"]],
                [
                    layer_index["nfet_gate"],
                    layer_index["pfet_gate"],
                    *flavour_gate_indices,
                ],
            )
        )
    return non_metal_roles


def _instance_drawn_mask(
    layout: kdb.Layout, top_cell: kdb.Cell, drawn_layer: tuple[int, int] | None
) -> kdb.Region:
    """The merged union of ``drawn_layer``'s geometry across every instance
    placed (directly or transitively) under ``top_cell`` -- i.e. everything
    *not* drawn directly in ``top_cell`` itself -- for the
    ``--parasitics-top-cell-only`` hierarchy split (issue #1704; see
    ``docs/design/parasitics-hierarchy-attribution-spike.md`` section 3.1).

    Built from the **layout layer index** (``layout.find_layer(*drawn_layer)``),
    never from an ``l2n.register()`` handle -- the latter are
    ``LayoutToNetlist``-internal identifiers meaningful only to
    ``polygons_of_net``, an unrelated integer space from a ``kdb.Layout``
    layer index; mixing the two silently reads a plausible-looking wrong
    layer rather than raising.

    ``min_depth = 1`` on the recursive shape iterator skips the depth-0
    shapes (the ones drawn directly on ``top_cell``), so the result is
    exactly the instance subtree's own geometry, transforms applied --
    deliberately *not* ``all_drawn - own_drawn``: that difference form hands
    any top-cell/instance overlap back to the top cell, the bias the spike
    doc's section 3.3 rejects. ``net_region - instance_drawn`` (this mask)
    charges the overlap to the instance side instead, so a caller who has
    already extracted a sub-block separately can cleanly subtract its
    contribution back out of a composed top-level net's R/C.

    Returns an empty ``Region`` when ``drawn_layer`` is ``None`` or the layer
    carries no shapes anywhere in the stream (``find_layer`` returns
    ``None``) -- in either case any net's geometry on that role is empty too
    (built the same way, via ``_layout.region()``), so the split is a no-op.
    """
    import klayout.db as kdb

    if drawn_layer is None:
        return kdb.Region()
    layer_index = layout.find_layer(*drawn_layer)
    if layer_index is None:
        return kdb.Region()
    it = top_cell.begin_shapes_rec(layer_index)
    it.min_depth = 1
    return kdb.Region(it).merged()
