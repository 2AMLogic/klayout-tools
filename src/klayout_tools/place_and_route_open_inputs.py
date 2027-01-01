"""`klt place-and-route`'s netlist pre-flight check for open inputs (issue
#11674): an instance input pin no connection names, or a net cells read and
nothing drives.

Both are silent all the way through a real OpenROAD run: the unconnected
pin has no net, so every other net routes and the report says
``unrouted_net_count: 0`` and ``route_drc_violation_count: 0``; the pin
floats, and every reader of an undriven net is ``x`` in a four-state gate
simulation. ``klt synthesize`` reports the same findings on the netlist it
writes (``structural.open_inputs``, exit 3), so this is the safety net for a
netlist that reached P&R without them -- an older ``klt``, a hand-edited or
third-party netlist -- exactly as :func:`place_and_route_request.
_reject_unsupported_netlist_constructs` is for the constructs it refuses.
The scan itself is :mod:`klayout_tools.netlist_connectivity_scan`, shared
with synthesize so the two cannot disagree; this module resolves the pin
directions P&R has at hand -- the standard-cell LEF and each declared
macro's LEF -- and turns the findings into a :class:`PlaceAndRouteError`.
"""

from __future__ import annotations

from collections.abc import Sequence

from .netlist_connectivity_scan import (
    lef_pin_directions,
    scan_open_inputs,
    summarize_open_inputs,
)
from .place_and_route_base import PlaceAndRouteError

_ADVICE = (
    "An input pin nothing connects has no net: OpenROAD routes every other "
    "net and reports no unrouted nets while the pin floats, and every reader "
    "of a net nothing drives is X in a four-state gate simulation. Connect "
    "the port in the RTL, or tie it on purpose in the RTL so the intent is "
    "in the source, then re-run `klt synthesize` (its `structural."
    "open_inputs` names the same findings). RTL that must not be edited "
    "can have its undriven nets (not its open pins) tied by `klt "
    'synthesize` with `synthesis.tie_undriven: "zero"` in the request. In '
    "a hand-edited netlist, connect or tie each pin and drive each net in "
    "the netlist itself."
)


def reject_open_inputs(
    netlist_path: str,
    hdl_toplevel: str,
    cell_lef: str,
    macros: Sequence[dict] = (),
    io_lefs: Sequence[str] = (),
) -> None:
    """Raise :class:`PlaceAndRouteError` naming every open input pin and
    undriven net under ``hdl_toplevel`` in ``netlist_path``, by module,
    instance, port or net and 1-based line, when the netlist has any.

    Pin directions come from ``cell_lef`` and from each ``macros[]`` entry's
    ``lef`` (its ``lef_master``'s pins under the entry's ``cell_name``); a
    cell none of them describes is neither checked nor trusted, the same
    posture as the synthesize-side scan. A netlist that cannot be read is
    not an error here: :func:`place_and_route_request._resolve_netlist` has
    already established the file exists, and OpenROAD's own reader remains
    the authority on its contents.
    """
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return
    pin_directions = lef_pin_directions(cell_lef)
    for lef in io_lefs:
        pin_directions.update(lef_pin_directions(lef))
    for macro in macros:
        directions = lef_pin_directions(macro["lef"]).get(macro["lef_master"])
        if directions is not None:
            pin_directions[macro["cell_name"]] = directions
    scan = scan_open_inputs(text, pin_directions=pin_directions, top=hdl_toplevel)
    if scan["open_input_pins"] or scan["undriven_nets"]:
        raise PlaceAndRouteError(
            summarize_open_inputs(netlist_path, scan) + "\n" + _ADVICE
        )


__all__ = ["reject_open_inputs"]
