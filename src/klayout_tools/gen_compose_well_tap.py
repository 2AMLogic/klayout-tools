"""Well-tap repair for a bare well pin in ``klt gen-compose`` (#8879).

Ordinary compose reports a metal backbone that ends at a port drawn on the
deck's well layer as unroutable (the #7943 operator ruling): no via reaches a
well, so without further input the only honest answer is an open net. This
module is the other half of that ruling -- a deck-derived way to make the
connection possible, requested per endpoint with
``connectivity[].well_taps``:

.. code-block:: json

    {"net": "N", "pins": [...], "well_taps": [{"block": "WEST", "port": "B"}]}

The repair is one well tie at the named endpoint (:mod:`.gen_compose_well_tap_site`
reads it off the family's own decks: sky130A ``tap`` under ``nsdm``, gf180mcu
and sg13g2 Nplus- or nSD-covered diffusion, a contact and the first
conductor). The tie is the ladder the diffusion-class branch of
:func:`.gen_compose_routing._resolve_via_drop_layer` already draws for a
``tap``/``active`` port -- the contact cut, its landing pads on the diffusion
and on the first conductor, and the ordinary metals ladder up to the
backbone -- plus the implant over the tie's diffusion. A repaired
endpoint is therefore routed by the ordinary router under every ordinary
check, and the GDS a caller gets by replaying the request is the GDS the
planner accepted.

A site without room for a legal tie leaves the net open with the constraint
in the diagnostic. :func:`arm`/:func:`report` are the two ``compose()``
hooks, and :func:`repairs_in`/:func:`with_repairs` feed the same candidate to
the layer search and the planner fallback.
"""

from __future__ import annotations

import copy
from typing import Any, NamedTuple

from .gen_compose_base import (
    GenComposeError,
    LayerRuleError,
    _port_has_geometry,
)
from .gen_compose_landing_pads import _marked_via_drop_entry
from .gen_compose_layer_rules import _port_own_layer
from .gen_compose_well_tap_site import (
    WellTapStack,
    _dbu,
    site_constraint,
    stack_for,
    tap_floor,
)

#: Why ordinary compose leaves a metal route to a well pin open -- the
#: sentence ``_resolve_via_drop_layer`` returns for it, which :func:`report`
#: recognizes a leg's rejection by.
BARE_WELL_REASON = "a bare N-well pin requires a contacted well tap"

_OFF_METALS_REASON = (
    "a well tap lands its contact on the deck's first conductor, so the "
    "backbone must be drawn on a metal plane of the deck's metals stack -- "
    "route this net on a metal layer_role"
)


class PinLadder(NamedTuple):
    """Via-drop resolution for one endpoint: the ladder (``None`` when no
    drop is needed or none resolves), the rejection, the endpoint's two
    terminal landing layers, the well tie when this is a repaired pin, and
    the endpoint's own port layer (``None`` for a well tap: its diffusion
    tie is the ladder's first terminal landing and keeps the full pad)."""

    ladder: tuple[tuple[tuple[int, int], tuple[int, int], tuple[int, int]], ...] | None
    error: str | None
    terminals: tuple[tuple[int, int], tuple[int, int]]
    stack: WellTapStack | None
    port_layer: tuple[int, int] | None = None


class WellTapLog:
    """What one composition did about bare well pins (#8879), and the
    compose() context its sites are resolved in.

    ``suggested``/``applied`` map a net to the endpoints a caller adds to
    its ``connectivity[].well_taps`` (left open this run) or that this run
    drew a tie for; ``failed`` lists a requested tie with no legal site and
    the constraint that kept it from being drawn. ``armed`` holds the ties
    :func:`arm` readied for a net's router until :func:`report` sees which
    ones a routed leg drew -- only those become ``applied``. ``deck`` is
    ``None`` for a declare-only request, which arms and reports nothing.
    """

    def __init__(
        self, deck: Any, variant: str, sizes: Any, geometry: Any, dbu: float
    ) -> None:
        self.deck = deck
        self.variant = variant
        self.sizes = sizes
        self.geometry = geometry
        self.dbu = dbu
        self.suggested: dict[str, list[dict[str, str]]] = {}
        self.applied: dict[str, list[dict[str, str]]] = {}
        self.armed: dict[str, list[dict[str, str]]] = {}
        self.failed: list[dict[str, str]] = []


def pin_ladder(
    deck: Any,
    route_layer: tuple[int, int],
    port_layer: tuple[int, int],
    port: dict[str, Any],
) -> PinLadder:
    """Resolve one endpoint's via drop, honoring a well tap armed by :func:`arm`.

    An unarmed port gets exactly what ``_resolve_via_drop_layer`` always
    returned. An armed one (its dict carries the :class:`WellTapStack` under
    ``"well_tap"``) resolves through the deck's tie instead: the tap
    diffusion is the ladder's first terminal landing, so the writer never
    sizes it as a minimal-ladder intermediate.
    """
    from .gen_compose_routing import (  # deferred: that module imports this one
        _resolve_via_drop_layer,
    )

    stack = port.get("well_tap")
    if stack is None:
        ladder, error = _resolve_via_drop_layer(deck, route_layer, port_layer)
        return PinLadder(ladder, error, (port_layer, route_layer), None, port_layer)
    if route_layer not in deck.metals:
        return PinLadder(None, _OFF_METALS_REASON, (port_layer, route_layer), stack)
    ladder, error = _resolve_via_drop_layer(deck, route_layer, stack.tap)
    return PinLadder(ladder, error, (stack.tap, route_layer), stack)


def drop_entries(
    pos: tuple[float, float],
    resolved: PinLadder,
    port: dict[str, Any],
    block_id: str,
) -> list[dict[str, Any]]:
    """One ``via_drops`` entry per hop of ``resolved.ladder``.

    Built exactly as ``_resolve_via_drops`` always built them; a well tap's
    contact hop also carries the tie, which :func:`draw_implant` reads to
    draw the implant under its diffusion landing.
    """
    from .gen_compose_routing import (
        _drop_array,
    )  # deferred: that module imports this one

    terminals, port_layer = resolved.terminals, resolved.port_layer
    entries = [
        _marked_via_drop_entry(
            pos, terminals, hop, _drop_array(port, hop[0]), block_id, port_layer
        )
        for hop in resolved.ladder or ()
    ]
    if resolved.stack is not None:
        entries[0]["well_tap"] = {
            "tap": resolved.stack.tap,
            "implant": resolved.stack.implant,
            "implant_margin_um": resolved.stack.implant_margin_um,
        }
    return entries


def draw_implant(
    layout: Any,
    top: Any,
    drop: dict[str, Any],
    landing_pair: tuple[int, int],
    landing_box: Any,
    dbu: float,
) -> None:
    """Draw the implant a well-tap tie needs under its diffusion landing.

    No-op for every other drop and landing, and for a tie whose family
    draws no implant: only a well tap's ``tap`` landing on a family whose
    tie carries one (gf180mcu, sg13g2, sky130) draws a square, the tap
    landing grown by the stack's implant margin.
    """
    tap = drop.get("well_tap")
    if tap is None or tap["implant"] is None or landing_pair != tap["tap"]:
        return
    margin = _dbu(tap["implant_margin_um"], dbu)
    top.shapes(layout.layer(*tap["implant"])).insert(
        landing_box.enlarged(margin, margin)
    )


def parse_well_taps(
    raw: Any, pins: list[dict[str, str]], net: str, index: int
) -> list[dict[str, str]]:
    """Validate ``connectivity[{index}].well_taps`` -- endpoints of *this* net.

    Each entry is a ``{block, port}`` naming one of the entry's own ``pins``
    (a repair is tied to the leg it belongs to); repeating one, or naming a
    pin the net does not route to, is an application error.
    """
    where = f"request.connectivity[{index}] (net '{net}').well_taps"
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise GenComposeError(f"{where} must be an array of objects")
    named = {(pin["block"], pin["port"]) for pin in pins}
    taps: list[dict[str, str]] = []
    for position, entry in enumerate(raw):
        key = _tap_endpoint(entry, f"{where}[{position}]")
        if key in named and key not in {(t["block"], t["port"]) for t in taps}:
            taps.append({"block": key[0], "port": key[1]})
            continue
        raise GenComposeError(_bad_tap_message(where, position, key, named))
    return taps


def arm(
    log: WellTapLog,
    net: str,
    index: int,
    entry: dict[str, Any],
    blocks: dict[str, dict[str, Any]],
    offsets_um: dict[str, dict[str, float]],
) -> None:
    """Resolve every well tap ``entry`` requests, before the net is routed.

    A legal site arms the port (its dict gains the :class:`WellTapStack`,
    which :func:`pin_ladder` reads) so the ordinary router draws the tie; an
    impossible one is recorded and left alone, so the net stays open and
    :func:`report` can explain the constraint.
    """
    where = f"request.connectivity[{index}] (net '{net}').well_taps"
    for tap in entry["well_taps"]:
        port = _well_port(blocks, tap, log.deck, where)
        stack = _required_stack(log.deck, log.variant, where)
        _require_tap_floor(stack, log.variant, log.sizes, where)
        offset = offsets_um[tap["block"]]
        pos = (float(port["x_um"]) + offset["x"], float(port["y_um"]) + offset["y"])
        constraint = site_constraint(
            stack,
            log.deck,
            log.variant,
            pos,
            tap["block"],
            log.geometry,
            log.dbu,
            log.sizes,
        )
        if constraint is None:
            blocks[tap["block"]]["ports"][tap["port"]] = {**port, "well_tap": stack}
            log.armed.setdefault(net, []).append(dict(tap))
        else:
            log.failed.append({"net": net, **tap, "reason": constraint})


def report(
    log: WellTapLog,
    net: str,
    index: int,
    result: dict[str, Any],
    blocks: dict[str, dict[str, Any]],
) -> None:
    """Record the ties this net drew and name the repair on every leg the
    bare-well rejection left open.

    An armed tie is ``applied`` only when a routed leg ends at its endpoint
    (the router draws a routed leg's via drops, tie included); the leg's
    ``reason`` (and the net reason quoting it) gains how to request the tie;
    ``log.suggested`` records the replayable endpoint for a caller, unless
    the caller already asked and the site had no room. A family whose deck
    declares no well tie offers no repair (``arm`` refuses it the same way).
    """
    if log.deck is None or stack_for(log.deck, log.variant) is None:
        return
    _settle_applied(log, net, result)
    failed = {
        (item["block"], item["port"]): item["reason"]
        for item in log.failed
        if item["net"] == net
    }
    for leg in result["legs"]:
        reason = leg["reason"] or ""
        if leg["routed"] or BARE_WELL_REASON not in reason:
            continue
        hint = _leg_hint(log, net, index, leg, blocks, failed)
        leg["reason"] = reason + hint
        result["reason"] = (result["reason"] or "").replace(reason, leg["reason"], 1)


def _settle_applied(log: WellTapLog, net: str, result: dict[str, Any]) -> None:
    """Promote the net's armed ties that a routed leg drew to ``applied``.

    A tie nothing drew -- every leg at its endpoint failed, or the route
    plane is off the deck's metals -- is neither applied nor suggested; the
    open leg's own ``reason`` says why the net stayed open.
    """
    drawn = {
        (pin["block"], pin["port"])
        for leg in result["legs"]
        if leg["routed"]
        for pin in leg["pins"]
    }
    for tap in log.armed.pop(net, ()):
        if (tap["block"], tap["port"]) in drawn:
            log.applied.setdefault(net, []).append(tap)


def with_report(response: dict[str, Any], log: WellTapLog) -> dict[str, Any]:
    """``response`` plus its additive ``well_taps`` block, when there is one.

    Absent for every request with no bare well endpoint, so those responses
    are unchanged. ``stack`` names the family's tie so a caller can read what
    ``applied`` drew without resolving the decks itself.
    """
    deck = log.deck
    stack = None if deck is None else stack_for(deck, log.variant)
    if stack is None or not (log.suggested or log.applied or log.failed):
        return response
    response["well_taps"] = {
        "suggested": log.suggested,
        "applied": log.applied,
        "failed": log.failed,
        "stack": {
            "well": _layer_json(stack.well),
            "tap": _layer_json(stack.tap),
            "implant": None if stack.implant is None else _layer_json(stack.implant),
            "contact": _layer_json(stack.contact),
            "conductor": _layer_json(stack.conductor),
        },
    }
    return response


def repairs_in(report: Any) -> dict[str, list[dict[str, str]]]:
    """``well_taps.suggested`` of a compose report -- the endpoints a caller
    copies into ``connectivity[].well_taps`` -- or ``{}`` for anything else
    (a report with no bare well pin, or a raised ``GenComposeError``)."""
    if not isinstance(report, dict):
        return {}
    return copy.deepcopy(report.get("well_taps", {}).get("suggested", {}))


def with_repairs(
    request: dict[str, Any], repairs: dict[str, list[dict[str, str]]]
) -> dict[str, Any]:
    """``request`` with ``repairs`` (``{net: [{block, port}]}``) added to
    ``connectivity[].well_taps`` -- the exact document a caller replaying the
    suggestion runs. ``request`` itself when there is nothing to add."""
    if not repairs:
        return request
    clone = copy.deepcopy(request)
    for entry in clone["connectivity"]:
        for tap in repairs.get(entry["net"], ()):
            if tap not in entry.setdefault("well_taps", []):
                entry["well_taps"].append(dict(tap))
    return clone


def note_repairs(
    block: dict[str, Any], repairs: dict[str, list[dict[str, str]]]
) -> None:
    """Record ``repairs`` in a ``layer_suggestions`` block when non-empty."""
    if repairs:
        block["well_taps"] = copy.deepcopy(repairs)


# --- request, port and diagnostic helpers ------------------------------------


def _tap_endpoint(entry: Any, where: str) -> tuple[str, str]:
    if (
        not isinstance(entry, dict)
        or not isinstance(entry.get("block"), str)
        or not isinstance(entry.get("port"), str)
    ):
        raise GenComposeError(
            f"{where} must be a JSON object with string 'block'/'port' fields"
        )
    return entry["block"], entry["port"]


def _bad_tap_message(
    where: str, position: int, key: tuple[str, str], named: set[tuple[str, str]]
) -> str:
    what = (
        "is not one of this net's pins -- a well tap repairs an endpoint the "
        "net routes to"
        if key not in named
        else "is named twice"
    )
    return (
        f"{where}[{position}] names port '{key[1]}' of block '{key[0]}', which {what}"
    )


def _port(
    blocks: dict[str, dict[str, Any]], pin: dict[str, str]
) -> dict[str, Any] | None:
    port = (blocks.get(pin["block"], {}).get("ports") or {}).get(pin["port"])
    return port if isinstance(port, dict) else None


def _well_port(
    blocks: dict[str, dict[str, Any]],
    tap: dict[str, str],
    deck: Any,
    where: str,
) -> dict[str, Any]:
    """The port a well tap names, which must be a bare well pin of ``deck``."""
    port = _port(blocks, tap)
    if port is None or _port_own_layer(port) != deck.nwell:
        found = "no layer" if port is None else str(_port_own_layer(port))
        raise GenComposeError(
            f"{where} names port '{tap['port']}' on block '{tap['block']}', "
            f"which is drawn on layer {found}, not on the PDK's well layer "
            f"{deck.nwell} -- a well tap only repairs a bare well pin"
        )
    return port


def _required_stack(deck: Any, variant: str, where: str) -> WellTapStack:
    stack = None if deck is None else stack_for(deck, variant)
    if stack is None:
        raise GenComposeError(
            f"{where}: the resolved PDK family's extraction deck declares no "
            "well tie (neither a tap layer nor a tap implant), so a bare well "
            "pin cannot be repaired"
        )
    return stack


def _require_tap_floor(
    stack: WellTapStack, variant: str, sizes: Any, where: str
) -> None:
    """The tap diffusion is the contact hop's landing pad: under a
    ``routing.landing_pad_size_um`` override it must still clear the deck's
    own tap floors, exactly as every other landing pad must clear its
    pair's."""
    side = sizes.drawn_side(stack.tap, stack.contact, None)
    floor, rule = tap_floor(variant, stack, sizes)
    if side < floor - 1e-9:
        raise LayerRuleError(
            f"{where}: the tap diffusion it draws on layer {stack.tap} would "
            f"be {side:.4g}um wide, below the well-tie floor '{rule}' "
            f"requires (>= {floor:.4g}um) -- raise "
            "routing.landing_pad_size_um or omit it to keep the default pads"
        )


def _leg_hint(
    log: WellTapLog,
    net: str,
    index: int,
    leg: dict[str, Any],
    blocks: dict[str, dict[str, Any]],
    failed: dict[tuple[str, str], str],
) -> str:
    """What to append to a bare-well leg's reason: per well-layer endpoint,
    either why the requested tie was not drawn or how to request it (each
    part carries the space that separates it from the rejection)."""
    deck = log.deck
    parts: list[str] = []
    for pin in leg["pins"]:
        port = _port(blocks, pin)
        if (
            port is None
            or not _port_has_geometry(port)
            or _port_own_layer(port) != deck.nwell
        ):
            continue
        key = (pin["block"], pin["port"])
        if key in failed:
            parts.append(
                f" The well tap requested for '{key[0]}.{key[1]}' was not "
                f"drawn: {failed[key]}. The net stays open."
            )
            continue
        # One entry per endpoint: a bundle net can leave several legs open at
        # the same bare well pin, and `parse_well_taps` rejects a repeated
        # endpoint, so a duplicated suggestion would not replay.
        suggested = log.suggested.setdefault(net, [])
        entry = {"block": key[0], "port": key[1]}
        if entry not in suggested:
            suggested.append(entry)
        parts.append(_replay_hint(index, deck, key))
    return "".join(parts)


def _replay_hint(index: int, deck: Any, key: tuple[str, str]) -> str:
    """How to request the tie at ``key`` -- the field a caller adds, spelled
    so it can be replayed straight from ``well_taps.suggested``."""
    return (
        f" To connect '{key[0]}.{key[1]}', request the deck's well tie (tap "
        f"{deck.tap or deck.active}, contact {deck.contact}, conductor "
        f'{deck.metals[0]}) by adding {{"block": "{key[0]}", "port": '
        f'"{key[1]}"}} to request.connectivity[{index}].well_taps'
    )


def _layer_json(layer: tuple[int, int]) -> dict[str, int]:
    return {"layer": layer[0], "datatype": layer[1]}
