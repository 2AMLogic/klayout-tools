"""Whole-body well classification for a drawn resistor (issue #8355).

:class:`ResistorWell` is the optional ``ResistorDevice.well`` declaration.
It judges every connected candidate body against one well layer *before* the
conductor is cut into heads:

- ``inside=False`` keeps a body that overlaps no well area. A body that only
  touches the well edge counts as outside.
- ``inside=True`` keeps a body the well covers completely. The device's ``W``
  terminal is then the well conductor itself, never the substrate
  placeholder. The well joins its contacted tap, which is
  ``AND(tap_requires) AND layer - OR(tap_excludes)`` read from the drawn
  layers, less every tap shape touching a ``tap_not_interacting`` layer (a
  gated diffusion is a MOS source/channel/drain, never a tap). The tap
  joins ``contact``. The well is set up only when an inside body or a MOS
  flavour body on the same well layer (#8896) was extracted, so a layout
  with neither keeps its nets.

A body crossing the well boundary passes neither test, so an outside/inside
sibling pair extracts no device for it. A plain ``excludes`` subtraction
would leave a shortened fragment. The body stays ordinary conductor and the
unclaimed-marker warning (#3138) names it.

This mirrors gf180mcu's runset, where ``ppolyf_u_h`` is ``.not(dnwell)`` and
``ppolyf_u_dw_h`` is ``.and(dnwell)``. ``resistor_with_bulk`` drops a fragment
that reaches only one head, and ``W => dnwell`` sits on ``ntap_dw = ncomp
.not(lvpwell).and(dnwell).not(res_mk)``. See ``docs/cli/extract.md``,
"Drawn resistors inside an isolation well".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ResistorWell:
    """One resistor's well classification (see the module docstring)."""

    layer: tuple[int, int]
    inside: bool = False
    tap_requires: tuple[tuple[int, int], ...] = ()
    tap_excludes: tuple[tuple[int, int], ...] = ()
    tap_not_interacting: tuple[tuple[int, int], ...] = ()

    def __post_init__(self) -> None:
        if self.inside and not self.tap_requires:
            raise ValueError("ResistorWell(inside=True) needs tap_requires")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every drawn layer this declaration reads."""
        return (
            self.layer,
            *self.tap_requires,
            *self.tap_excludes,
            *self.tap_not_interacting,
        )


def check_resistor_well(resistor: Any) -> None:
    """Reject a ``ResistorDevice.well`` the extractor cannot honour: the
    whole-body test needs the default ``overlap`` topology and no split
    terminal, and an inside body's bulk is the well, not the substrate."""
    well = resistor.well
    if well is None:
        return
    if resistor.topology != "overlap" or resistor.anode_marker is not None:
        raise ValueError(
            f"ResistorDevice '{resistor.name}': well needs topology='overlap' "
            "and no anode_marker"
        )
    if well.inside and resistor.bulk_to_substrate:
        raise ValueError(
            f"ResistorDevice '{resistor.name}': an inside-well body's W is the "
            "well, so bulk_to_substrate must be False"
        )


def resistor_well_layers(resistor: Any) -> tuple[tuple[int, int], ...]:
    """The layers ``resistor.well`` reads, or ``()`` without one."""
    return () if resistor.well is None else resistor.well.layers()
