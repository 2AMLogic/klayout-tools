"""Standard-cell pin-access pre-flight for ``klt place-and-route`` (issue
#10010, parent #10008 gap 2).

A ``request.library.route_layers`` cap can start the signal range two or
more layers above the layer the cells pin out on. With ``met2``-``met5``
over ``li1`` pins, #10008's ~124k-instance sky130hd block reported 59
``[ERROR DRT-0218] Guide is not connected to design for net`` messages
during detailed routing. The narrowed range is a possible contributor.

Characterized live on OpenROAD ``26Q3-1510-g6cb3f2b704`` (sky130A
``f6eeac7dad08``): an 18-cell and a 1,056-cell probe both routed to zero
violations under ``met2``-``met5`` with 0 um of wire on ``li1``/``met1``
(37 ``li1`` and 37 ``met1`` up-vias on the small probe -- identical to its
``met1``-``met5`` control). Neither probe reproduced the abort. Under the narrowed
range, ``estimate_parasitics -global_routing`` reported ``[WARNING EST-0026]
Missing route to pin`` for 3 and 175 cell pins respectively. The 18-cell
default-range control reported none.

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
  all, or any shape the LEF reader cannot classify, is likewise skipped.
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

The same domain's request-level controls live here too (issue #10349).
:class:`PinAccessSettings` is the opt-in ``request.route_pin_access`` block
passing OpenROAD's own ``detailed_route`` pin-access arguments through to
every detailed-route pass. They steer the engine's pin access only: a
candidate landing is validated against the tech LEF alone, so packaged-deck
clearance still depends on the exported geometry. Automatic deck-aware
access-point selection and targeted rerouting are future work.

The module lives outside ``place_and_route.py``/``place_and_route_request.
py`` to keep those files under their size ceilings (the
``place_and_route_deck_warnings.py`` precedent).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from . import _warn
from ._jsonnum import is_int
from .lef_header import parse_lef_header, parse_lef_macro_pin_ports
from .place_and_route_base import STAGE_ORDER, PlaceAndRouteError, format_warning_line
from .place_and_route_layers import (
    _LAYER,
    _ROUTING_LAYER_STACK,
    _routing_stack_for_check,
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
    #: above the lowest of the affected pins' individual highest shapes.
    suggested_range: str


def _non_signal_pins(text: str) -> set[tuple[str, str]]:
    return {
        (macro["name"], pin["name"])
        for macro in parse_lef_header(text)["macros"]
        for pin in macro["pins"]
        if (pin["use"] or "").upper() in _NON_SIGNAL_USES
    }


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
    suggested_low = low_index
    for cell, pins in parse_lef_macro_pin_ports(text, require_complete=True).items():
        for pin, boxes in pins.items():
            layers = {box["layer"] for box in boxes}
            if (cell, pin) in non_signal or not layers or not layers.issubset(stack):
                continue
            highest = max(stack.index(layer) for layer in layers)
            if highest >= low_index - 1:
                continue
            suggested_low = min(suggested_low, highest + 1)
            pin_layers.update(layers)
            cells.add(cell)
            example = example or (cell, pin)
    if example is None:
        return None
    lowest = min(stack.index(layer) for layer in pin_layers)
    return PinAccessRisk(
        cell_library=cell_library,
        layer_range=f"{routable[0]}-{routable[-1]}",
        pin_layers=tuple(layer for layer in stack if layer in pin_layers),
        cell_count=len(cells),
        example=example,
        closed_layers=stack[lowest + 1 : low_index],
        suggested_range=f"{stack[suggested_low]}-{routable[-1]}",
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
        f"excludes {', '.join(risk.closed_layers)}. Affected cells "
        f"({risk.cell_count}) have signal pins confined to "
        f"{', '.join(risk.pin_layers)} (e.g. {cell} {pin}). "
        "Reaching those pins requires stacking vias "
        "through excluded routing layers. If global-route guides miss those pins, "
        "the narrowed range may contribute to DRT-0218 during detailed_route "
        "(guide is not connected to design for net). Widen the range, "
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
    corner: str | None = None,
) -> list[str]:
    """The orchestrator's one call (issue #10010): the pin-access
    ``warnings`` slice for the run, announced to stderr before any stage
    runs and returned for the response's ``warnings`` array and the
    ``DRT-0218`` route-failure hint."""
    warnings = pin_access_warnings(cell_library, library, cell_lef, target_stage)
    announce_pin_access(warnings, corner)
    return warnings


def announce_pin_access(warnings: list[str], corner: str | None = None) -> None:
    """Write each pre-flight pin-access ``warnings`` entry to stderr now,
    before any OpenROAD stage runs (issue #10010).

    A guide-connectivity error can abort the route before a response is
    assembled, so a caller may never see its ``warnings`` array. Emitted through
    :func:`klayout_tools._warn.warn`, so ``--format json`` defers the lines
    (issue #6935): they are flushed beside a produced report, and dropped
    in favour of the error envelope -- whose message carries the same
    diagnosis as a ``--`` clause (:func:`~klayout_tools.place_and_route_
    hints.pin_access_hint`) when the engine reported ``DRT-0218``.
    """
    for warning in warnings:
        _warn.warn(format_warning_line(warning, corner))


#: ``request.route_pin_access`` keys naming one routing layer of the stack.
_PIN_ACCESS_LAYER_KEYS = (
    "via_access_layer",
    "via_in_pin_bottom_layer",
    "via_in_pin_top_layer",
)
_PIN_ACCESS_KEYS = (*_PIN_ACCESS_LAYER_KEYS, "min_access_points", "no_pin_access")
_PIN_ACCESS_WHERE = "request.route_pin_access"
_PIN_ACCESS_LAYER = re.compile(_LAYER)


def _pin_access_layer(raw: dict[str, Any], key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not _PIN_ACCESS_LAYER.fullmatch(value):
        raise PlaceAndRouteError(f"{_PIN_ACCESS_WHERE}.{key} must be a layer name")
    return value


def _pin_access_count(raw: dict[str, Any]) -> int | None:
    value = raw.get("min_access_points")
    if value is None:
        return None
    # The Tcl wrapper requires a positive integer and SWIG passes a C++ int.
    if not is_int(value) or not 1 <= value <= 2147483647:
        raise PlaceAndRouteError(
            f"{_PIN_ACCESS_WHERE}.min_access_points must be an integer in 1..2147483647"
        )
    return value


def _pin_access_switch(raw: dict[str, Any]) -> bool:
    value = raw.get("no_pin_access")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError(f"{_PIN_ACCESS_WHERE}.no_pin_access must be a boolean")
    return value


@dataclass(frozen=True)
class PinAccessSettings:
    """Opt-in ``request.route_pin_access`` (issue #10349): OpenROAD's own
    ``detailed_route`` pin-access arguments, passed to every detailed-route
    pass of the ``"route"`` stage.

    Each option is one ``detailed_route`` argument of the same name
    (``src/drt/src/TritonRoute.tcl``, OpenROAD ``26Q3-1510-g6cb3f2b704``).
    Omitted or ``null`` is "not set", so an omitted block leaves the Tcl
    unchanged; ``no_pin_access`` is the engine's bare switch, so ``true``
    adds ``-no_pin_access`` and ``false`` adds nothing.
    """

    via_access_layer: str | None = None
    via_in_pin_bottom_layer: str | None = None
    via_in_pin_top_layer: str | None = None
    min_access_points: int | None = None
    no_pin_access: bool = False

    @classmethod
    def from_request(cls, request: dict[str, Any]) -> PinAccessSettings:
        """The validated *shape* of the block; which layers exist is
        :meth:`validate_layers`' question, answered once the library is
        known."""
        raw = request.get("route_pin_access")
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise PlaceAndRouteError(f"{_PIN_ACCESS_WHERE} must be a JSON object")
        unknown = sorted(set(raw) - set(_PIN_ACCESS_KEYS))
        if unknown:
            raise PlaceAndRouteError(
                f"{_PIN_ACCESS_WHERE} has unknown key(s): {', '.join(unknown)}"
            )
        return cls(
            via_access_layer=_pin_access_layer(raw, "via_access_layer"),
            via_in_pin_bottom_layer=_pin_access_layer(raw, "via_in_pin_bottom_layer"),
            via_in_pin_top_layer=_pin_access_layer(raw, "via_in_pin_top_layer"),
            min_access_points=_pin_access_count(raw),
            no_pin_access=_pin_access_switch(raw),
        )

    def layers(self) -> tuple[tuple[str, str], ...]:
        """The set layer options as ``(request key, layer)`` pairs."""
        return tuple(
            (key, layer)
            for key, layer in (
                ("via_access_layer", self.via_access_layer),
                ("via_in_pin_bottom_layer", self.via_in_pin_bottom_layer),
                ("via_in_pin_top_layer", self.via_in_pin_top_layer),
            )
            if layer is not None
        )

    def validate_layers(
        self,
        cell_library: str,
        interconnect_corner: str,
        *,
        variant: str | None,
        root: str | None,
        defer_missing_tech: bool,
    ) -> None:
        """Reject the layer values OpenROAD would not act on as asked.

        A layer outside the library's routing stack is an error naming the
        stack: the engine only warns (``DRT-0606``, ``DRT-0607``, ``DRT-0609``)
        and routes as if the option were omitted. The two via-in-pin bounds
        form one inclusive range, so they are given together and not
        reversed: the engine leaves an ungiven bound at its own default, which
        turns a lone bottom layer into an unbounded range and a lone top layer
        into none.
        """
        layers = self.layers()
        if not layers:
            return
        bottom, top = self.via_in_pin_bottom_layer, self.via_in_pin_top_layer
        if (bottom is None) != (top is None):
            raise PlaceAndRouteError(
                f"{_PIN_ACCESS_WHERE}: via_in_pin_bottom_layer and "
                "via_in_pin_top_layer must be given together"
            )
        stack = _routing_stack_for_check(
            cell_library,
            interconnect_corner,
            field="route_pin_access",
            variant=variant,
            root=root,
            defer_missing_tech=defer_missing_tech,
        )
        if stack is None:
            return
        for key, layer in layers:
            if layer not in stack:
                raise PlaceAndRouteError(
                    f"{_PIN_ACCESS_WHERE}.{key}: unknown routing layer '{layer}' "
                    f"(bottom to top: {', '.join(stack)})"
                )
        if bottom is not None and stack.index(bottom) > stack.index(top):
            raise PlaceAndRouteError(
                f"{_PIN_ACCESS_WHERE}: reversed via-in-pin layer range '{bottom}-{top}'"
            )

    def tcl_flags(self) -> str:
        """The ``detailed_route`` arguments these settings add, each preceded
        by a space -- ``""`` when nothing is set."""
        words = [f"-{key} {layer}" for key, layer in self.layers()]
        if self.min_access_points is not None:
            words.append(f"-min_access_points {self.min_access_points}")
        if self.no_pin_access:
            words.append("-no_pin_access")
        return "".join(f" {word}" for word in words)
