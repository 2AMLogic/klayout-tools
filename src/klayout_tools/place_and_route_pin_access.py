"""Standard-cell pin-access pre-flight for ``klt place-and-route`` (issue
#10010, parent #10008 gap 2).

A ``request.library.route_layers`` cap can start the signal range two or
more layers above the layer the cells pin out on. OpenROAD's detailed
router still reaches such a pin -- by stacking vias through the closed
layer, with no wire there -- but its global-route guides no longer reach
every one of them, and on a dense block ``detailed_route`` then aborts with
``[ERROR DRT-0218] Guide is not connected to design for net``: #10008's
~124k-instance sky130hd block (range ``met2``-``met5``, pins on ``li1``)
failed on 59 nets after floorplan, placement, CTS and global routing had
all run, with a message naming neither the pin nor the range.

Characterized live on OpenROAD ``26Q3-1510-g6cb3f2b704`` (sky130A
``f6eeac7dad08``): an 18-cell and a 1,056-cell probe both routed to zero
violations under ``met2``-``met5`` with 0 um of wire on ``li1``/``met1``
(37 ``li1`` and 37 ``met1`` up-vias on the small probe -- identical to its
``met1``-``met5`` control), so the abort is **not** deterministic and this
is a warning about a risk, never a finding that a given net fails. What the
narrowed range did change on both probes is the global router's view:
``estimate_parasitics -global_routing`` reported ``[WARNING EST-0026]
Missing route to pin`` for 3 and 175 cell pins respectively, none under
the default range.

Deliberately **not** flagged:

- a pin on the layer *immediately* below the range. Every supported
  platform's default range reserves exactly that one layer for pin access
  (sky130hd ``met1``-``met5`` over ``li1`` pins, gf180mcu and sg13g2
  ``Metal2``-... over ``Metal1`` pins, ASAP7 ``M2``-``M7``), and one via
  reaches the range's lowest layer from it. Measured on a real
  ``sky130_fd_sc_hd.lef``: 1,707 signal pins sit on ``li1`` and 56 on
  ``met1``, so flagging every pin below the range would warn on the working
  default for nearly every cell in the library.
- a pin with any shape inside the range, or on a layer the library's
  :data:`~klayout_tools.place_and_route_layers._ROUTING_LAYER_STACK` does
  not declare: the stack has no opinion on the latter, and OpenROAD's own
  diagnostics stay the authority. A pin with no parsed ``PORT`` shape at
  all is likewise skipped (issue #464's own no-``PORT`` check owns that).
- ``USE POWER``/``GROUND`` pins, which the PDN and the row rails reach
  rather than signal routing, and ``USE NC`` pins, which are never wired.

A warning, never a refusal: the LEF shows where the pin shapes are, and the
characterization above shows the engine can still route them under the
narrowed range. :func:`pin_access_risk` is the pure analysis over the
resolved cell LEF; :func:`pin_access_warning` composes the ``warnings[]``
string; :func:`preflight_pin_access` is the orchestrator's one call -- that
slice, announced to stderr by :func:`announce_pin_access` before the first
stage runs so the diagnosis is visible even when ``detailed_route`` aborts
and no response is assembled.

The module lives outside ``place_and_route.py``/``place_and_route_request.
py`` to keep those files under their size ceilings (the
``place_and_route_deck_warnings.py`` precedent).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import _warn
from .lef_header import parse_lef_header, parse_lef_macro_pin_ports
from .place_and_route_base import STAGE_ORDER
from .place_and_route_layers import (
    _ROUTING_LAYER_STACK,
    _signal_routing_layers,
)

#: LEF pin ``USE`` values signal routing never has to reach: the power
#: rails (``add_global_connection`` plus the PDN) and never-wired pins. Any
#: other value -- ``SIGNAL``, ``CLOCK``, ``ANALOG``, ``RESET``, ``SCAN``,
#: ``TIEOFF`` -- is a routed signal, and so is an absent ``USE`` (the LEF
#: default is ``SIGNAL``).
_NON_SIGNAL_USES = frozenset({"POWER", "GROUND", "NC"})


@dataclass(frozen=True)
class PinAccessRisk:
    """What :func:`pin_access_risk` found in a resolved cell LEF."""

    cell_library: str
    #: The ``"<low>-<high>"`` signal range the request opens.
    layer_range: str
    #: Every layer an affected signal pin sits on, in stack order.
    pin_layers: tuple[str, ...]
    #: Cells with at least one affected signal pin.
    cell_count: int
    #: One affected ``(cell, pin)``, the first in LEF order.
    example: tuple[str, str]
    #: The layers between the affected pins and the range, which the range
    #: closes as well.
    closed_layers: tuple[str, ...]
    #: The narrowest range that restores single-via access to every affected
    #: pin: the same ``high``, with ``low`` moved to the layer directly
    #: above the highest ``pin_layers`` entry.
    suggested_range: str


def _non_signal_pins(text: str) -> set[tuple[str, str]]:
    return {
        (macro["name"], pin["name"])
        for macro in parse_lef_header(text)["macros"]
        for pin in macro["pins"]
        if (pin["use"] or "").upper() in _NON_SIGNAL_USES
    }


def _below_pin_access(
    boxes: list[dict[str, Any]], stack: tuple[str, ...], reachable_from: int
) -> bool:
    """``True`` when every shape of one pin sits below stack index
    ``reachable_from`` (the layer one via below the range) and none is on a
    layer the stack does not declare. ``False`` for a pin with no parsed
    shape -- there is no evidence either way for it here."""
    indexes = [stack.index(box["layer"]) for box in boxes if box["layer"] in stack]
    return (
        bool(indexes) and len(indexes) == len(boxes) and max(indexes) < reachable_from
    )


def pin_access_risk(
    cell_library: str, library: dict[str, Any] | None, cell_lef: str | None
) -> PinAccessRisk | None:
    """The pin-access risk the resolved ``cell_lef`` evidences under
    ``cell_library``'s signal range (:func:`pin_access_warnings` names the
    scope), or ``None``.

    ``None`` is also the answer whenever the evidence cannot support a
    claim: an unverified ``cell_library`` (``_signal_routing_layers`` has no
    opinion), no cell LEF, a LEF this cannot read (OpenROAD reports that
    itself -- :func:`validate_tech_lef_track_offsets`'s own posture), or a
    LEF no signal pin of which is affected. Never raises.
    """
    routable = _signal_routing_layers(cell_library, library)
    if routable is None or not cell_lef:
        return None
    stack = _ROUTING_LAYER_STACK[cell_library]
    low_index = stack.index(routable[0])
    try:
        with open(cell_lef, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    non_signal = _non_signal_pins(text)
    pin_layers: set[str] = set()
    cells: set[str] = set()
    example: tuple[str, str] | None = None
    for cell, pins in parse_lef_macro_pin_ports(text).items():
        for pin, boxes in pins.items():
            below = _below_pin_access(boxes, stack, low_index - 1)
            if (cell, pin) in non_signal or not below:
                continue
            pin_layers.update(box["layer"] for box in boxes)
            cells.add(cell)
            example = example or (cell, pin)
    if example is None:
        return None
    lowest = min(stack.index(layer) for layer in pin_layers)
    highest = max(stack.index(layer) for layer in pin_layers)
    return PinAccessRisk(
        cell_library=cell_library,
        layer_range=f"{routable[0]}-{routable[-1]}",
        pin_layers=tuple(layer for layer in stack if layer in pin_layers),
        cell_count=len(cells),
        example=example,
        closed_layers=stack[lowest + 1 : low_index],
        suggested_range=f"{stack[highest + 1]}-{routable[-1]}",
    )


def pin_access_warning(risk: PinAccessRisk) -> str:
    """The ``warnings[]`` string for one :class:`PinAccessRisk`: the range,
    the pin layer(s), an example cell and pin, the consequence, and the
    request adjustment."""
    cell, pin = risk.example
    low, _, high = risk.suggested_range.partition("-")
    return (
        "standard-cell pin access at risk (issue #10010): signal routing "
        f"range {risk.layer_range} for cell_library '{risk.cell_library}' "
        f"excludes {', '.join(risk.closed_layers)}, the only layer(s) between "
        f"the range and {', '.join(risk.pin_layers)}, where the signal pins "
        f"of {risk.cell_count} cells sit (e.g. {cell} {pin}); the detailed "
        "router then reaches such a pin only by stacking vias through the "
        "excluded layer, and a pin its global-route guide does not reach "
        "aborts detailed_route with DRT-0218 (guide is not connected to "
        "design for net) after global_route has completed; widen the range, "
        "e.g. request.library.route_layers "
        f'{{"low": "{low}", "high": "{high}"}}'
    )


def pin_access_warnings(
    cell_library: str,
    library: dict[str, Any] | None,
    cell_lef: str | None,
    target_stage: str = "route",
) -> list[str]:
    """The zero-or-one-element ``warnings[]`` slice for the pin-access
    pre-flight: ``[]`` before the ``"route"`` stage (the range routes
    nothing), for an unverified library, or when the cell LEF evidences no
    excluded pin -- so an unaffected request's ``warnings`` array is
    byte-identical to a pre-#10010 run."""
    if STAGE_ORDER.index(target_stage) < STAGE_ORDER.index("route"):
        return []
    risk = pin_access_risk(cell_library, library, cell_lef)
    return [pin_access_warning(risk)] if risk is not None else []


def preflight_pin_access(
    cell_library: str,
    library: dict[str, Any] | None,
    cell_lef: str | None,
    target_stage: str,
) -> list[str]:
    """The orchestrator's one call (issue #10010): the pin-access
    ``warnings`` slice for the run, announced to stderr before any stage
    runs and returned for the response's ``warnings`` array and the
    ``DRT-0218`` route-failure hint."""
    warnings = pin_access_warnings(cell_library, library, cell_lef, target_stage)
    announce_pin_access(warnings)
    return warnings


def announce_pin_access(warnings: list[str]) -> None:
    """Write each pre-flight pin-access ``warnings`` entry to stderr now,
    before any OpenROAD stage runs (issue #10010).

    A route stage that aborts on this very risk never assembles a response,
    so the response's ``warnings`` array alone would stay silent in the one
    case that needs the diagnosis most. Emitted through
    :func:`klayout_tools._warn.warn`, so ``--format json`` defers the lines
    (issue #6935): they are flushed beside a produced report, and dropped
    in favour of the error envelope -- whose message carries the same
    diagnosis as a ``--`` clause (:func:`~klayout_tools.place_and_route_
    hints.pin_access_hint`) when the engine reported ``DRT-0218``.
    """
    for warning in warnings:
        _warn.warn(f"klt place-and-route: warning: {warning}")
