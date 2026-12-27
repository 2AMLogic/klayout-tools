"""The :class:`OperandSpec` descriptor of the operand checks (issue #11358).

Declaration only, with no package imports: ``decks.rules`` needs the class at
runtime (``typing.get_type_hints(DrcRule)``), and :mod:`klayout_tools.drc_operand`,
which evaluates it, sits downstream of the decks package.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OperandSpec:
    """The checked region of an operand check: ``clip`` plain-intersected,
    then, with ``select``, further intersected with the whole polygons of
    ``select[0]`` that touch ``select[1]``.

    ``edge_length_um`` is the edge length ``"edge_length_space"`` selects
    and the one ``"operand_separation"`` exempts. ``slot_length_um`` is the
    edge length that marks a polygon of the operand as a slot for
    ``"operand_separation"``. Both are real micrometre distances, rescaled
    against the layout's own database unit. An invalid
    descriptor raises :class:`ValueError` at construction; how it combines
    with its rule is for
    :func:`klayout_tools.drc_operand.validate_operand_rule` to check.
    """

    clip: tuple[tuple[int, int], ...]
    select: tuple[tuple[int, int], tuple[int, int]] | None = None
    edge_length_um: float | None = None
    slot_length_um: float | None = None

    def __post_init__(self) -> None:
        if not self.clip:
            raise ValueError("clip must name at least one layer")
        if self.edge_length_um is not None and self.edge_length_um <= 0:
            raise ValueError("edge_length_um must be positive")
        if self.slot_length_um is not None and self.slot_length_um <= 0:
            raise ValueError("slot_length_um must be positive")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every layer this spec reads, in declaration order."""
        return (*self.clip, *self.select) if self.select else self.clip

    def geometry_layers(self) -> set[tuple[int, int]]:
        """Layers whose boundaries can form the operand."""
        layers = set(self.clip)
        if self.select is not None:
            layers.add(self.select[0])
        return layers
