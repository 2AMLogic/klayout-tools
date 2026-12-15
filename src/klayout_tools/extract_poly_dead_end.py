"""How much of a net's poly series R is a dead-end gate branch (issue #9918).

``klt extract --parasitics`` measures a net's poly role per connected
fragment (:func:`~klayout_tools.extract_fragment_resistance.
_region_n_squares`) and the lumped star spreads the total over the net's
terminals. On a net that ties MOS gates to terminals carrying DC current the
gate comb, strap and lead are a *dead-end branch*: no DC current runs in them,
yet the star put their resistance in series with the non-gate terminals. The
star can only move that resistance if it knows how much of the poly term is
dead-end -- and the net's ``by_layer[]`` total cannot say, because poly that
*does* carry current (a strip joining two resistor heads) is in the same term.

This module answers it where the geometry is, in Pass 1. For each poly
fragment that touches a gate channel it finds the fragment's **non-gate
ports**: the contact landings on it and the device cut faces that are not a
gate channel (a resistor head's body). Current runs between ports, so the
fragment's through path is the part inside the box those ports span, and
everything outside it -- the fingers hanging across a strap, the comb beyond
the last port -- is dead-end:

- a fragment with fewer than two non-gate ports has no through path at all:
  all of its resistance is dead-end;
- otherwise the through path is the fragment clipped to its ports' box,
  measured by the same square count, and the rest of the fragment's own term
  is dead-end;
- a fragment that touches no gate channel is never dead-end here.

The test is deliberately one-sided. A gate stub that sits *between* two
non-gate ports stays in the through path (a lumped number cannot tell it from
the strap), and a through path that detours outside its ports' box is counted
as dead-end; the resistance graph (``--resistance-graph``) is the geometric
answer for such a net. What the clip guarantees is the case the star exists
for: fingers and combs that hang off a through strap cannot take it with them.

This is a **private implementation module, not part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._touching_region_index import index_for
from .extract_fragment_resistance import _region_n_squares
from .extract_star_gate_poly import gate_terminal_flags

if TYPE_CHECKING:
    from collections.abc import Sequence

    import klayout.db as kdb


def _non_gate_port_boxes(
    fragment: kdb.Region,
    channel: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> list[kdb.Box]:
    """The bounding boxes of ``fragment``'s non-gate ports: each contact
    landing on it, and each merged device cut face -- a fragment edge lying
    inside the drawn poly -- that is not part of a gate channel's boundary
    (the gate channels were subtracted, so their faces are cut faces too)."""
    boxes: list[kdb.Box] = []
    area = fragment.bbox()
    if contacts is not None and not contacts.is_empty():
        landings = (index_for(contacts).touching(area) & fragment).merged()
        boxes.extend(polygon.bbox() for polygon in landings.each())
    if drawn is not None and not drawn.is_empty():
        cut = fragment.edges().inside_part(index_for(drawn).touching(area))
        boxes.extend(edge.bbox() for edge in (cut - channel.edges()).merged().each())
    return boxes


def _through_squares(
    fragment: kdb.Region,
    dbu: float,
    channel: kdb.Region,
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> float:
    """The square count of ``fragment``'s through path: the fragment clipped
    to the box of its non-gate ports, ``0.0`` with fewer than two ports. The
    drawn poly is clipped to the same box so the clip lines are free ends,
    not device cut faces, in the measurement."""
    import klayout.db as kdb

    boxes = _non_gate_port_boxes(fragment, channel, contacts, drawn)
    if len(boxes) < 2:
        return 0.0
    span = boxes[0]
    for box in boxes[1:]:
        span = span + box
    # A span that is a line (two cut faces on one x) still has to clip
    # something; any other span is used as it is, so geometry outside it --
    # a gate stub's growth -- cannot reach the measurement.
    window = span.enlarged(1, 1) if span.width() == 0 or span.height() == 0 else span
    through = fragment & kdb.Region(window)
    if through.is_empty():
        return 0.0
    drawn_window = (
        None
        if drawn is None or drawn.is_empty()
        else index_for(drawn).touching(window) & kdb.Region(window)
    )
    return _region_n_squares(
        through, dbu, port_region=contacts, drawn_region=drawn_window
    )


def poly_dead_end_ohm(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    dbu: float,
    sheet_res_ohm_sq: float,
    role_region: kdb.Region,
    role_r_ohm: float,
    fragment_squares: Sequence[float],
    channel_indices: Sequence[int],
    contacts: kdb.Region | None,
    drawn: kdb.Region | None,
) -> float | None:
    """The part of ``net``'s poly series R (``role_r_ohm``) that is dead-end
    gate branch, in ohms -- or ``None`` when the question does not arise: the
    net's terminals are not a mix of MOS gates and non-gate terminals, it has
    no gate channel in this layout, or ``fragment_squares`` (each fragment's
    own square count, in ``role_region.merged()`` order) does not line up
    with its fragments. ``0.0`` is an answer: every gate-touching fragment is
    a through path, so the star keeps the plain split.

    ``channel_indices`` are the layers the poly role subtracts (the gate
    channels); ``contacts`` and ``drawn`` are the net's contact landings and
    the layout-wide drawn poly, as :func:`~klayout_tools.
    extract_fragment_resistance._region_n_squares` takes them.
    """
    import klayout.db as kdb

    flags = gate_terminal_flags(list(net.each_terminal()))
    if not any(flags) or all(flags):
        return None
    channel = kdb.Region()
    for index in channel_indices:
        channel += l2n.polygons_of_net(net, index)
    fragments = list(role_region.merged().each())
    if channel.is_empty() or len(fragments) != len(fragment_squares):
        return None
    dead_squares = 0.0
    for polygon, squares in zip(fragments, fragment_squares, strict=True):
        fragment = kdb.Region(polygon)
        if fragment.interacting(channel).is_empty():
            continue
        through = _through_squares(fragment, dbu, channel, contacts, drawn)
        dead_squares += max(0.0, squares - through)
    return min(role_r_ohm, sheet_res_ohm_sq * dead_squares)
