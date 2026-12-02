"""Flat NMOS bulk-net evidence for substrate-layer body pins (issue #8325).

Abstract-cell extraction binds a LEF-merged substrate pin (sky130 ``VNB``,
gf180mcu ``VPW``) to the deck's synthesized substrate global (``vsubs``), so
the abstract netlist cannot tell a tied substrate from an untied one: every
instance's pin reads the same net whether the tap cells are present, cut or
wired to the wrong rail. A *flat* extraction of the same GDS can -- its NMOS
body terminals resolve to the net the drawn substrate taps reach: the labelled
ground rail when tied, the deck's substrate global when no tap survives, the
wrong rail when miswired.

This module runs that flat extraction once -- only when
``options.power_connectivity.expected_nets`` names a substrate-layer LEF pin
and the layout is a GDS this run extracts itself -- and folds the answer into
``power_connectivity`` at pin-name level: every NMOS bulk net must be the net
``expected_nets`` declares for the pin, or the pin gets one
``power.unexpected_pin_net`` finding naming the net(s) reached. No
device-to-instance mapping is attempted (a flat netlist's ``instance_path`` is
ambiguous for repeated placements), so a finding's ``nets[].instances`` stays
empty for this method and its counts are NMOS devices. When the flat evidence
cannot be had -- a pre-extracted ``layout.netlist``, a failed extraction, no
NMOS -- the pin stays in ``excluded_pins`` with a reason naming the cause:
indeterminate is never reported as a match.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .lvs_base import (
    POWER_STATUS_MATCH,
    POWER_STATUS_MISMATCH,
    RULE_POWER_UNEXPECTED_PIN_NET,
)
from .lvs_power_pins import (
    _EXCLUDED_SUBSTRATE_EXTRACTION_FAILED_REASON,
    _EXCLUDED_SUBSTRATE_NO_GDS_REASON,
    _EXCLUDED_SUBSTRATE_NO_NMOS_REASON,
    SUBSTRATE_PIN_METHOD_FLAT_DEVICE_BULK,
    _expected_substrate_pins,
)


@dataclass(frozen=True)
class FlatNmosBulk:
    """:func:`layout_substrate_bulk`'s result. ``nets`` maps each NMOS bulk
    net name to the number of NMOS devices whose body reached it (``None`` is
    a body on no net), over ``device_count`` NMOS devices; ``substrate_net``
    is the deck's synthesized substrate global, for the finding's hint. When
    no census could be had, ``reason`` carries the ``excluded_pins`` reason
    instead and the counts stay empty."""

    nets: Mapping[str | None, int] = field(default_factory=dict)
    device_count: int = 0
    substrate_net: str = "vsubs"
    reason: str | None = None


def nmos_bulk_nets(netlist: Any, nfet_class: str) -> dict[str | None, int]:
    """``{bulk net name: NMOS device count}`` over every ``nfet_class`` device
    in ``netlist`` with a ``B`` terminal (every circuit; a flat extraction has
    one). Read straight off the ``kdb.Device`` the way ``klt extract``'s own
    ``devices[].nets["b"]`` is, so a deck-global body reads ``vsubs`` and a
    tapped one reads the rail's own name."""
    counts: dict[str | None, int] = {}
    for circuit in netlist.each_circuit():
        for device in circuit.each_device():
            device_class = device.device_class()
            if device_class.name != nfet_class:
                continue
            for terminal in device_class.terminal_definitions():
                if terminal.name.upper() != "B":
                    continue
                net = device.net_for_terminal(terminal.id())
                name = net.expanded_name() if net is not None else None
                counts[name] = counts.get(name, 0) + 1
    return counts


def _bulk_hint(offending: list[str | None], substrate_net: str) -> str:
    """:data:`FlatNmosBulk.substrate_net`'s reading, when a bulk net is one of
    the deck's synthesized substrate identities (``vsubs`` or a
    ``vsubs_iso<n>`` island, issue #1128): no drawn tap reaches those bodies."""
    if any(
        net is not None
        and (net == substrate_net or net.startswith(f"{substrate_net}_iso"))
        for net in offending
    ):
        return (
            f"{substrate_net!r} (or {substrate_net}_iso<n>) is the deck's "
            "synthesized substrate global, reached when no drawn substrate tap "
            "connects those bodies to a rail. "
        )
    return ""


def substrate_pin_findings(
    pin: str, expected: str, bulk: FlatNmosBulk
) -> list[dict[str, Any]]:
    """The ``power.unexpected_pin_net`` finding for substrate ``pin`` when any
    NMOS bulk net differs from ``expected``; ``[]`` when every one reaches it
    (issue #8325). One finding per pin name, like every other power finding.
    ``nets[]`` groups the offending bulk nets with their NMOS counts and an
    empty ``instances`` sample (``instances_truncated`` true: the flat netlist
    carries no placement mapping, so none can be listed); the finding's
    ``instance_count`` is the NMOS census the answer rests on."""
    offending = {
        net: count
        for net, count in bulk.nets.items()
        if net is None or net.upper() != expected
    }
    if not offending:
        return []
    groups: list[dict[str, Any]] = [
        {
            "net": net,
            "instance_count": offending[net],
            "instances": [],
            "instances_truncated": True,
        }
        # `None` (a body on no net) sorts first, then net names alphabetically.
        for net in sorted(offending, key=lambda name: (name is not None, name or ""))
    ]
    reached = "; ".join(
        f"{'no net' if group['net'] is None else repr(group['net'])} "
        f"({group['instance_count']} NMOS device(s))"
        for group in groups
    )
    return [
        {
            "rule": RULE_POWER_UNEXPECTED_PIN_NET,
            "severity": "error",
            "pin": pin,
            "expected_net": expected,
            "description": (
                f"substrate body pin {pin!r} must reach net {expected!r} "
                "(options.power_connectivity.expected_nets) but "
                f"{sum(offending.values())} of {bulk.device_count} NMOS "
                "device(s) in the flat extraction tie their body to a "
                f"different net -- {reached}. "
                f"{_bulk_hint(list(offending), bulk.substrate_net)}"
                "A net the substrate taps reach instead of the expected one "
                "names the rail they are wired to: check the tap or fill-tie "
                "cells' substrate contacts and that rail. The abstract compare "
                "cannot see this "
                "-- it binds the pin to the synthesized substrate global"
            ),
            "instance_count": bulk.device_count,
            "nets": groups,
        }
    ]


def apply_substrate_pins(
    block: dict[str, Any],
    expected_nets: dict[str, str] | None,
    substrate_layer_pins: frozenset[tuple[str, str]],
    substrate_bulk: Callable[[], FlatNmosBulk] | None,
) -> dict[str, Any]:
    """Fold the flat answer into a finished ``power_connectivity`` ``block``
    (issue #8325), in place, and return it.

    Only ``expected_nets`` keys naming a substrate-layer LEF pin
    (:func:`_expected_substrate_pins`) take part -- and only then is
    ``substrate_bulk`` called, which is what keeps the flat extraction off
    every other ``klt lvs`` run. An answered pin leaves ``excluded_pins`` and
    ``unchecked_expected_pins``, joins ``power_pins``, and is named by
    ``substrate_pin_method``; a finding is added when any NMOS bulk net
    differs, and ``status`` is re-derived from the findings (a block that had
    nothing else to check becomes a real verdict now that it has). A pin the
    flat evidence could not answer keeps today's disclosure -- listed in both
    -- with ``reason`` naming the cause. Every other block is returned with
    ``substrate_pin_method: null``.
    """
    expected_nets = expected_nets or {}
    expected = _expected_substrate_pins(expected_nets, substrate_layer_pins)
    if not expected:
        block.setdefault("substrate_pin_method", None)
        return block
    bulk = (
        substrate_bulk()
        if substrate_bulk is not None
        else FlatNmosBulk(reason=_EXCLUDED_SUBSTRATE_NO_GDS_REASON)
    )
    answered: list[str] = []
    reasons: dict[str, str] = {}
    findings: list[dict[str, Any]] = []
    for pin in expected:
        if bulk.reason is not None:
            reasons[pin] = bulk.reason
            continue
        answered.append(pin)
        findings.extend(substrate_pin_findings(pin, expected_nets[pin], bulk))

    excluded = [
        {**entry, "reason": reasons[entry["pin"]]} if entry["pin"] in reasons else entry
        for entry in block["excluded_pins"]
        if entry["pin"] not in answered
    ]
    # A block with nothing but body pins to check counts no instance; the
    # answered pins' own excluded entries carry theirs (a lower bound when
    # several share an instance).
    answered_instances = [
        entry["instance_count"]
        for entry in block["excluded_pins"]
        if entry["pin"] in answered
    ]
    block["excluded_pins"] = excluded
    block["unchecked_expected_pins"] = [
        pin for pin in block["unchecked_expected_pins"] if pin not in answered
    ]
    if answered:
        block["power_pins"] = sorted(set(block["power_pins"]) | set(answered))
        if not block["instance_count"] and answered_instances:
            block["instance_count"] = max(answered_instances)
        block["findings"] = sorted(
            block["findings"] + findings, key=lambda finding: finding["pin"]
        )
        block["finding_count"] = len(block["findings"])
        block["status"] = (
            POWER_STATUS_MISMATCH if block["findings"] else POWER_STATUS_MATCH
        )
        block["reason"] = None
    block["substrate_pin_method"] = (
        {"method": SUBSTRATE_PIN_METHOD_FLAT_DEVICE_BULK, "pins": answered}
        if answered
        else None
    )
    return block


def layout_substrate_bulk(
    layout_spec: Mapping[str, Any], request_dir: str, opts: Any
) -> FlatNmosBulk:
    """The flat NMOS bulk-net census of ``request.layout`` (issue #8325), or
    why none could be had.

    ``"file" in layout_spec`` is the inline-extraction shape; the pre-extracted
    ``layout.netlist`` shape has no GDS to analyse and reads as indeterminate.
    The census is :func:`nmos_bulk_nets` over
    :func:`~klayout_tools.extract.extract_netlist_from_layout` run on the same
    file, deck, top, deck options, label layers and pin options as the abstract
    extraction -- with no abstraction, so the abstracted cells' taps and
    devices are seen -- which keeps its net names the abstract run's. A
    failed extraction and a layout with no NMOS are indeterminate too, never a
    verdict. Imported lazily so a test can replace
    ``klayout_tools.extract.extract_netlist_from_layout`` for this call alone.
    """
    if "file" not in layout_spec:
        return FlatNmosBulk(reason=_EXCLUDED_SUBSTRATE_NO_GDS_REASON)
    from ._paths import resolve_relative
    from .decks import get_extraction_deck
    from .extract import ExtractError, extract_netlist_from_layout
    from .lvs_pin_options import parse_layout_pin_options

    layout_file = resolve_relative(layout_spec["file"], request_dir)
    deck_name = layout_spec["deck"]
    pin_options = parse_layout_pin_options(layout_spec)
    try:
        netlist, _top_cell_name, *_ = extract_netlist_from_layout(
            layout_file,
            deck_name,
            top=layout_spec.get("top"),
            top_cell_pins_only=pin_options.top_cell_pins_only,
            declared_pins=pin_options.declared_pins,
            pin_source_cells=pin_options.pin_source_cells,
            rename_declared_pins=pin_options.rename_declared_pins,
            deck_options=opts.deck_options,
            label_layers=opts.label_layers,
            def_net_names=opts.def_net_names,
            def_pins=opts.def_pins,
            join_same_named_nets=opts.join_same_named_nets,
        )
        deck = get_extraction_deck(deck_name, opts.deck_options, opts.label_layers)
    except (ExtractError, OSError) as exc:
        return FlatNmosBulk(
            reason=_EXCLUDED_SUBSTRATE_EXTRACTION_FAILED_REASON.format(error=exc)
        )
    nets = nmos_bulk_nets(netlist, deck.nfet_class)
    if not nets:
        return FlatNmosBulk(reason=_EXCLUDED_SUBSTRATE_NO_NMOS_REASON)
    return FlatNmosBulk(
        nets=nets,
        device_count=sum(nets.values()),
        substrate_net=deck.substrate_net,
    )
