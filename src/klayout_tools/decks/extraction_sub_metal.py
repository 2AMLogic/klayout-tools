"""Conductor levels below ``metals[0]`` of an
:class:`~klayout_tools.decks.ExtractionDeck` (issue #11529).

A curated deck describes one ``contact`` cut layer joining ``poly`` and
diffusion to ``metals[0]``, so a process with separate gate and diffusion
contact conductors below its first metal could not be described. A
coefficient file declares those levels as :class:`SubMetalLevel` entries
(``sub_metals``), each bound to its own layer and joined to its neighbours
by :class:`SubMetalCut` layers. No built-in deck declares one; the
``ExtractionDeck.sub_metals`` default is empty, so every curated deck's
behaviour is unchanged. The ground R/C of each level is the matching
``ParasiticsDeck.sub_metals`` entry, index-aligned as ``metals`` is.
"""

from __future__ import annotations

from dataclasses import dataclass

#: What a cut's ``joins`` may name besides a ``metals`` index or another
#: ``sub_metals`` level: the poly role, or the MOS source/drain role.
JOINS_POLY = "poly"
JOINS_DIFFUSION = "diffusion"


@dataclass(frozen=True)
class SubMetalCut:
    """One cut layer of a :class:`SubMetalLevel`.

    ``layer`` is the ``(layer, datatype)`` of the cut shapes. ``joins`` names
    the conductor the cut lands on: :data:`JOINS_POLY`, :data:`JOINS_DIFFUSION`
    (every recognised MOS source/drain region), a ``metals`` index, or the
    ``name`` of another ``sub_metals`` level. The level's own conductor is
    the other end of every cut it declares."""

    name: str
    layer: tuple[int, int]
    joins: str | int


@dataclass(frozen=True)
class SubMetalLevel:
    """A conductor level below ``metals[0]``: its ``name`` (the role token
    coupling rows use), its drawn ``layer`` and the ``cuts`` joining it to
    its neighbours. Ground R/C come from ``ParasiticsDeck.sub_metals``."""

    name: str
    layer: tuple[int, int]
    cuts: tuple[SubMetalCut, ...] = ()

    @property
    def layers(self) -> frozenset[tuple[int, int]]:
        """The level's conductor and cut layers."""
        return frozenset([self.layer, *(cut.layer for cut in self.cuts)])
