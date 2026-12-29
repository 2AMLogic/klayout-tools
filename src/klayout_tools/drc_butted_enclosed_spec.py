"""The :class:`ButtedDiffusionSpec` descriptor of ``check="butted_enclosed"``
(issue #11309).

Declaration only, with no package imports: ``decks.rules`` needs the class at
runtime (``typing.get_type_hints(DrcRule)``), and
:mod:`klayout_tools.drc_butted_enclosed`, which evaluates it, sits downstream
of the decks package. Same split as :mod:`klayout_tools.drc_operand_spec`.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ButtedDiffusionSpec:
    """The butted diffusion a ``"butted_enclosed"`` rule measures on.

    A butted pair is one ``diffusion`` split between two implants: a polygon
    of ``diffusion`` under ``implant`` that touches a polygon of ``diffusion``
    under ``other_implant`` without sharing area with it. Each cut
    (``DrcRule.layer``) that touches such a polygon must be enclosed by the
    butted ``implant`` polygons by ``DrcRule.threshold_dbu``. gf180mcu's
    ``CO.5a`` takes ``implant`` as ``Nplus`` and ``CO.5b`` as ``Pplus``, both
    on ``Comp``.

    An invalid descriptor raises :class:`ValueError` at construction; how it
    combines with its rule is
    :func:`klayout_tools.drc_butted_enclosed.validate_butted_enclosed`'s to
    check.
    """

    diffusion: tuple[int, int]
    implant: tuple[int, int]
    other_implant: tuple[int, int]

    def __post_init__(self) -> None:
        if len({self.diffusion, self.implant, self.other_implant}) != 3:
            raise ValueError("diffusion, implant and other_implant must differ")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every layer this spec reads, in declaration order."""
        return (self.diffusion, self.implant, self.other_implant)

    def geometry_layers(self) -> set[tuple[int, int]]:
        """Layers whose boundaries can form the enclosure: the butted region
        is ``diffusion`` under ``implant``; ``other_implant`` only selects
        the polygons that touch it."""
        return {self.diffusion, self.implant}
