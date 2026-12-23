"""The non-metal conductor roles of ``klt extract --parasitics`` Pass 1, and
the landings that bound a metal level.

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
    present layer -- ``diffusion`` then ``poly``, neither when the deck
    curates no such coefficient. The subtract list is empty except for the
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
    if parasitics_deck.poly is not None:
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


def _metal_port_regions(
    contacts: kdb.Region | None, vias: list[kdb.Region], level: int
) -> list[kdb.Region]:
    """One net's inter-layer landings on metal ``level`` (issue #2359): the
    contacts underneath level ``0``, plus the via layers immediately below
    and above it (``vias[level - 1]`` and ``vias[level]``, index-aligned with
    ``deck.vias``).

    These are the points a lumped series current can actually enter or leave
    this net's conductor on this level through -- everything else on the
    fragment is a stub, not a terminal. Returned **one region per landing
    layer**, never pre-merged (issue #7028): a li1 pad joining a licon row
    to an mcon row has two distinct interfaces, and combining them into one
    point cloud lets the rows' own span pick the current axis. Returns an
    empty list when the caller supplied no contact/via geometry, which
    simply leaves every fragment on the whole-fragment fit.
    """
    ports: list[kdb.Region] = []
    if level == 0 and contacts is not None:
        ports.append(contacts)
    if 0 <= level - 1 < len(vias):
        ports.append(vias[level - 1])
    if 0 <= level < len(vias):
        ports.append(vias[level])
    return ports
