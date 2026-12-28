"""Substrate-role LEF pins of an abstracted cell (issues #3749, #4571, #10972, #11003).

A ``--abstract-cell-lef`` ``PIN`` with a ``PORT`` box on a substrate layer
(``pwell``/``psub`/``subs``) is the cell's substrate body, not a point on a
routed conductor. :func:`substrate_pin_names` classifies one cell type's LEF
pins into :class:`SubstratePins`, and
:func:`~klayout_tools.extract_abstract._wire_abstract_cells` asks
:meth:`SubstratePins.binds` whether to connect an instance's pin to the
deck's synthesized substrate global instead of the net its probe found: a
whole-substrate pin, never probed, always; a *mixed* pin -- a substrate box
beside a routing box, sky130 ``tap_1``'s ``VNB`` -- per instance, when its
routing boxes reached nothing routed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from .extract_abstract_pin_join import lef_layer_is_substrate

if TYPE_CHECKING:
    from collections.abc import Iterable

    import klayout.db as kdb


class SubstratePins(NamedTuple):
    """One cell type's substrate-role LEF pins, by pin name."""

    #: Every ``PORT`` box on a substrate layer: the cell's body, whatever the
    #: cell draws (#3749, #4571, #10972).
    whole: set[str]
    #: A substrate box beside a routing box, the pin's own strap (#11003).
    mixed: set[str]

    def binds(self, pin: str, net: kdb.Net | None) -> bool:
        """Whether ``pin`` is bound to the substrate global rather than left
        on ``net``, what probing its routing boxes found.

        A whole-substrate pin always. A mixed one when its routing boxes
        reached nothing routed: no net, or an unnamed one with no device
        terminal and no other subcircuit pin -- an unwired tap's own strap,
        which used to leave one isolated net per instance (#11003). A net
        anything else touches keeps the pin (#10174's routed mixed pin).
        """
        return pin in self.whole or (
            pin in self.mixed
            and (
                net is None
                or not (net.name or net.terminal_count() or net.subcircuit_pin_count())
            )
        )


def substrate_pin_names(
    lef_macros: dict[str, tuple[str, dict[str, list[dict[str, Any]]]]],
    cell_name: str,
    lef_pin_names: Iterable[str],
) -> SubstratePins:
    """:class:`SubstratePins` of the LEF pins among ``lef_pin_names``: pins
    merged into the cell's labels, or every resolved pin of a LEF-only cell."""
    whole: set[str] = set()
    mixed: set[str] = set()
    for name in lef_pin_names:
        boxes = lef_macros[cell_name][1].get(name) or []
        layers = [str(box.get("layer") or "") for box in boxes]
        flags = [lef_layer_is_substrate(layer) for layer in layers]
        if flags and all(flags):
            whole.add(name)
        elif any(flags):
            mixed.add(name)
    return SubstratePins(whole, mixed)
