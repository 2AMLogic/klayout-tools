"""Connectivity rules the flat and hierarchical extractors both declare.

One definition each (issue #11418), so the ``layout.hierarchical`` path
cannot drift from :func:`~klayout_tools.extract._extract_netlist`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


def connect_tap_ties(
    l2n: kdb.LayoutToNetlist,
    nwell: kdb.Region,
    tap: kdb.Region,
    contact: kdb.Region,
    substrate_ties: Sequence[tuple[kdb.Region, kdb.Region]],
) -> None:
    """Tie ``tap`` to its well and contacts, and each substrate slice too.

    A substrate-tie slice is a separately registered layer (a geometric
    subset of ``tap``), so it needs its own ``contact`` connection to join
    the tap ring's routed net (issue #490). It is never a device terminal,
    which is what makes an ordinary ``connect`` safe for it.

    Each slice comes with the cuts that may tie it: ``contact`` itself, or one
    shared subset of it, without the cuts that belong to another body's slice
    of the same tap (issue #12617).
    """
    l2n.connect(tap)
    l2n.connect(nwell, tap)
    l2n.connect(tap, contact)
    subset: kdb.Region | None = None
    for substrate_slice, cuts in substrate_ties:
        if cuts is not contact and cuts is not subset:
            subset = cuts
            l2n.register(cuts)
            l2n.connect(cuts, contact)
        l2n.connect(substrate_slice, cuts)


def connect_metal_stack(
    l2n: kdb.LayoutToNetlist,
    contact: kdb.Region,
    metals: Sequence[kdb.Region],
    vias: Sequence[kdb.Region],
    metal_labels: Sequence[kdb.Texts | None],
) -> None:
    """Join ``contact`` to the metal/via stack and each metal to its labels."""
    if not metals:
        return

    def label(index: int) -> None:
        texts = metal_labels[index] if index < len(metal_labels) else None
        if texts is not None:
            l2n.connect(metals[index], texts)

    l2n.connect(contact, metals[0])
    l2n.connect(metals[0])
    label(0)
    for index, via in enumerate(vias):
        l2n.connect(metals[index], via)
        l2n.connect(via)
        l2n.connect(via, metals[index + 1])
        l2n.connect(metals[index + 1])
        label(index + 1)
