"""Flat NMOS bulk-net evidence for substrate-layer body pins (issue #8325).

Abstract-cell extraction binds a LEF-merged substrate pin (sky130 ``VNB``,
gf180mcu ``VPW``) to the deck's synthesized substrate global (``vsubs``), so
the abstract netlist cannot tell a tied substrate from an untied one: every
instance's pin reads the same net whether the tap cells are present, cut or
wired to the wrong rail. A *flat* extraction of the same GDS can -- its NMOS
body terminals resolve to the net the drawn substrate taps reach: the labelled
ground rail when tied, the deck's substrate global when no tap survives, the
wrong rail when miswired.

This module obtains that flat census -- only when
``options.power_connectivity.expected_nets`` names a substrate-layer LEF pin
that a placed instance carries and the layout is a GDS this run extracts
itself -- and folds the answer into ``power_connectivity`` at pin-name level.
With ``keep_extracted`` it retains the census for a compatible ``resume_extract`` run.
**A pin is graded only on devices attributable to it**: each NMOS carries the
GDS cells on its instance path (the flat extraction's own positional
attribution, ``device_instance_paths``), and a pin is checked against the
devices inside a placed instance of a cell whose LEF declares that pin --
never against the whole layout, where another master's or another substrate
island's bodies would be blamed on (or vouch for) the pin. Every attributable
body must reach the net ``expected_nets`` declares, and never the deck's
synthesized identity even when the declared name differs from it only in
case; otherwise the pin gets one ``power.unexpected_pin_net`` finding naming
the net(s) reached. Bulk nets are told apart by net, not by label text
(issue #11233): two disjoint nets of one circuit that share a name -- one
label text per island -- are spelled ``VSS`` and ``VSS$1``, and only the
first satisfies an expectation of ``VSS``, so a tap network fragmented into
same-labelled islands no longer reads as one. No device-to-instance mapping
is reported (a repeated placement's index is ambiguous in a flat netlist),
so a finding's ``nets[].instances`` stays empty and its counts are NMOS
devices. When the evidence cannot be attributed or had -- a pre-extracted
``layout.netlist``, a failed extraction, no NMOS, no NMOS inside the
declaring cells -- the pin stays in ``excluded_pins`` with a reason naming
the cause: indeterminate is never reported as a match.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from .extract_detect_substrate_label import is_synthesized_substrate_net_name
from .extract_progress import announce, stage
from .lvs_base import (
    POWER_STATUS_MATCH,
    POWER_STATUS_MISMATCH,
    RULE_POWER_UNEXPECTED_PIN_NET,
)
from .lvs_power_pins import (
    _EXCLUDED_SUBSTRATE_EXTRACTION_FAILED_REASON,
    _EXCLUDED_SUBSTRATE_NO_GDS_REASON,
    _EXCLUDED_SUBSTRATE_UNATTRIBUTED_REASON,
    SUBSTRATE_PIN_METHOD_FLAT_DEVICE_BULK,
    _observed_substrate_pin_cells,
    _respelled_nets,
)
from .lvs_substrate_checkpoint import (
    FlatNmosBulk,
    NmosBody,
    census_path,
    read_census,
    write_census,
)

if TYPE_CHECKING:
    import klayout.db as kdb


#: Position of ``device_instance_paths`` (issue #1666, the 14th return) in
#: :func:`~klayout_tools.extract.extract_netlist_from_layout`'s result tuple.
_DEVICE_INSTANCE_PATHS: Final = 13


def nmos_bodies(
    netlist: Any,
    nfet_class: str,
    top_cell_name: str | None = None,
    instance_paths: Mapping[int, Sequence[Mapping[str, Any]]] | None = None,
) -> list[NmosBody]:
    """One :class:`NmosBody` per ``nfet_class`` device in ``netlist`` with a
    ``B`` terminal (every circuit; a flat extraction has one). Read straight
    off the ``kdb.Device`` the way ``klt extract``'s own
    ``devices[].nets["b"]`` is, so a deck-global body reads ``vsubs`` and a
    tapped one reads the rail's own name -- except that a net whose name an
    earlier net of its circuit already holds is spelled ``VSS$1``, as the
    power rows spell it (:func:`~klayout_tools.lvs_power_pins._respelled_nets`,
    issue #11233), so disjoint same-labelled islands stay distinct.
    ``instance_paths`` is the extraction's ``device_instance_paths`` (keyed by
    ``Device.id()`` of the ``top_cell_name`` circuit); a device with no entry
    has an empty path."""
    return list(_iter_nmos_bodies(netlist, nfet_class, top_cell_name, instance_paths))


def _iter_nmos_bodies(
    netlist: Any,
    nfet_class: str,
    top_cell_name: str | None,
    instance_paths: Mapping[int, Sequence[Mapping[str, Any]]] | None,
) -> Iterator[NmosBody]:
    paths = instance_paths or {}
    for circuit in netlist.each_circuit():
        circuit_paths = paths if circuit.name == top_cell_name else {}
        respelled = {
            (ref.device().id(), ref.terminal_id()): spelling
            for net, spelling in _respelled_nets(circuit)
            for ref in net.each_terminal()
        }
        for device in circuit.each_device():
            device_class = device.device_class()
            if device_class.name != nfet_class:
                continue
            cells = tuple(
                str(step["cell"]).upper() for step in circuit_paths.get(device.id(), ())
            )
            for terminal in device_class.terminal_definitions():
                if terminal.name.upper() != "B":
                    continue
                net = device.net_for_terminal(terminal.id())
                name = net.expanded_name() if net is not None else None
                name = respelled.get((device.id(), terminal.id()), name)
                yield NmosBody(name, cells)


def _unsuffixed(name: str) -> str:
    """``name`` without the ``$<k>`` a respelled net carries (issue #11233), so
    a bulk net is judged by its own name: the deck's synthesized substrate
    identity stays itself when a drawn net of that name makes it
    ``vsubs$1``. An anonymous ``$<cluster id>`` is a name of its own."""
    base, dollar, digits = name.rpartition("$")
    return base if dollar and digits.isdigit() and base else name


def _bulk_hint(offending: list[str | None], expected: str, substrate_net: str) -> str:
    """The reading of an offending bulk net that is one of the deck's
    synthesized substrate identities (``vsubs`` or a ``vsubs_iso<n>`` island,
    issue #1128): no drawn tap connects those bodies to a rail. When the
    declared net differs from the synthesized one only in case, says that a
    drawn net of that name is a different conductor no body reaches. Both are
    read off the net's own name, whatever ``$<k>`` a same-named drawn net
    made it carry."""
    synthesized = [
        net
        for net in offending
        if net is not None
        and is_synthesized_substrate_net_name(_unsuffixed(net), substrate_net)
    ]
    if not synthesized:
        return ""
    hint = (
        f"{substrate_net!r} (or {substrate_net}_iso<n>) is the deck's "
        "synthesized substrate global, reached when no drawn substrate tap "
        "connects those bodies to a rail. "
    )
    if any(_unsuffixed(net).upper() == expected for net in synthesized):
        hint += (
            f"The expected net {expected!r} differs from it only in case: a "
            "drawn net of that name is a different conductor, which no "
            "NMOS body reaches. "
        )
    return hint


def substrate_pin_findings(
    pin: str, expected: str, devices: Sequence[NmosBody], substrate_net: str
) -> list[dict[str, Any]]:
    """The ``power.unexpected_pin_net`` finding for substrate ``pin`` when any
    of its attributable NMOS ``devices`` has its body on a net other than
    ``expected``; ``[]`` when every one reaches it (issue #8325). One finding
    per pin name, like every other power finding. A body on the deck's
    synthesized substrate identity (``substrate_net`` or one of its
    ``_iso<n>`` islands) is never a match, whatever ``expected`` is called: a
    drawn net that case-folds to the same name is a different conductor. The
    same goes for a later net of one name (issue #11233): a body on ``VSS$1``
    does not reach ``VSS``, so two same-labelled islands tie to two nets and
    the second is named. ``nets[]`` groups the offending bulk nets with their
    NMOS counts and an empty ``instances`` sample (``instances_truncated``
    true: no placement mapping is reported, so none can be listed); the
    finding's ``instance_count`` is the number of ``devices`` the answer rests
    on."""
    offending: Counter[str | None] = Counter()
    for device in devices:
        if (
            device.net is None
            or is_synthesized_substrate_net_name(_unsuffixed(device.net), substrate_net)
            or device.net.upper() != expected
        ):
            offending[device.net] += device.count
    if not offending:
        return []
    total = sum(device.count for device in devices)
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
                f"{sum(offending.values())} of {total} NMOS "
                "device(s) inside the placed cell(s) that declare it tie "
                f"their body to a different net -- {reached}. "
                f"{_bulk_hint(list(offending), expected, substrate_net)}"
                "A net the substrate taps reach instead of the expected one "
                "names the rail they are wired to: check the tap or fill-tie "
                "cells' substrate contacts and that rail. The abstract compare "
                "cannot see this "
                "-- it binds the pin to the synthesized substrate global"
            ),
            "instance_count": total,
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

    Only ``expected_nets`` keys naming a substrate-layer LEF pin a placed
    instance carries (:func:`_observed_substrate_pin_cells`, read off the
    block's ``excluded_pins``) take part -- and only then is
    ``substrate_bulk`` called, which is what keeps the flat extraction off
    every other ``klt lvs`` run. Each such pin is graded on the NMOS devices
    inside a placed instance of the cells that declare it, never on the whole
    layout. An answered pin leaves ``excluded_pins`` and
    ``unchecked_expected_pins``, joins ``power_pins``, and is named by
    ``substrate_pin_method``; a finding is added when any of its bodies
    reaches another net, and ``status`` is re-derived from the findings (a
    block that had nothing else to check becomes a real verdict now that it
    has, carrying the resolved ``expected_nets`` and every declared pin
    nothing observed in ``unchecked_expected_pins``). A pin the flat evidence
    could not answer keeps today's disclosure -- listed in both -- with
    ``reason`` naming the cause. Every other block is returned with
    ``substrate_pin_method: null``.
    """
    expected_nets = expected_nets or {}
    pin_cells = _observed_substrate_pin_cells(
        expected_nets, substrate_layer_pins, block["excluded_pins"]
    )
    if not pin_cells:
        block.setdefault("substrate_pin_method", None)
        return block
    with stage("substrate_bulk"):
        pins = ", ".join(sorted(pin_cells))
        announce(f"substrate_bulk checking power_connectivity.expected_nets for {pins}")
        bulk = (
            substrate_bulk()
            if substrate_bulk is not None
            else FlatNmosBulk(reason=_EXCLUDED_SUBSTRATE_NO_GDS_REASON)
        )
    answered: list[str] = []
    reasons: dict[str, str] = {}
    findings: list[dict[str, Any]] = []
    for pin, cells in sorted(pin_cells.items()):
        devices = [dev for dev in bulk.devices if cells.intersection(dev.cells)]
        if bulk.reason is not None or not devices:
            reasons[pin] = (
                bulk.reason
                or _EXCLUDED_SUBSTRATE_UNATTRIBUTED_REASON.format(
                    cells=", ".join(sorted(cells))
                )
            )
            continue
        answered.append(pin)
        findings.extend(
            substrate_pin_findings(pin, expected_nets[pin], devices, bulk.substrate_net)
        )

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
    if answered:
        block["power_pins"] = sorted(set(block["power_pins"]) | set(answered))
        # A block promoted from "unchecked" starts with empty declaration
        # fields: state the resolved declaration and derive the unobserved
        # pins from the whole request, so none vanishes behind the verdict.
        block["expected_nets"] = dict(sorted(expected_nets.items()))
        block["unchecked_expected_pins"] = sorted(
            set(expected_nets) - set(block["power_pins"])
        )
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


def _layout_revision(path: str) -> tuple[int, ...]:
    """Detect a rewrite or replacement between fingerprinting and the native read."""
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def layout_substrate_bulk(
    layout_spec: Mapping[str, Any], request_dir: str, opts: Any
) -> FlatNmosBulk:
    """The flat NMOS body census of ``request.layout`` (issue #8325), or why
    none could be had.

    ``"file" in layout_spec`` is the inline-extraction shape; the pre-extracted
    ``layout.netlist`` shape has no GDS to analyse and reads as indeterminate.
    The census is :func:`nmos_bodies` over
    :func:`~klayout_tools.extract.extract_netlist_from_layout` run on the same
    file, deck, top, deck options, label layers and pin options (label scope
    included) as the abstract extraction -- with no abstraction, so the
    abstracted cells' taps and devices are seen -- which keeps its net names
    the abstract run's; each device's GDS cell path is that extraction's own
    ``device_instance_paths``.
    A failed extraction and a layout with no NMOS are indeterminate too, never
    a verdict. Imported lazily so a test can replace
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
    pin_options = parse_layout_pin_options(layout_spec, engine=opts.engine)
    extract_options: dict[str, Any] = {
        "top": layout_spec.get("top"),
        "top_cell_pins_only": pin_options.top_cell_pins_only,
        "declared_pins": pin_options.declared_pins,
        "pin_source_cells": pin_options.pin_source_cells,
        "rename_declared_pins": pin_options.rename_declared_pins,
        "deck_options": opts.deck_options,
        "label_layers": opts.label_layers,
        "def_net_names": opts.def_net_names,
        "def_pins": opts.def_pins,
        "join_same_named_nets": opts.join_same_named_nets,
        "label_scope": pin_options.label_scope,
    }
    extractors: list[kdb.LayoutToNetlist] = []
    try:
        revision = _layout_revision(layout_file) if opts.keep_extracted else None
        path = (
            census_path(request_dir, layout_file, deck_name, extract_options)
            if opts.keep_extracted or opts.resume_extract
            else None
        )
        if opts.resume_extract and path is not None:
            retained = read_census(path)
            if retained is not None:
                announce(f"substrate_bulk reusing retained census from {path}")
                return retained
        announce("substrate_bulk running flat extraction for NMOS body nets")
        extraction = extract_netlist_from_layout(
            layout_file, deck_name, extractor_out=extractors, **extract_options
        )
        deck = get_extraction_deck(deck_name, opts.deck_options, opts.label_layers)
        if revision is not None and revision != _layout_revision(layout_file):
            raise ExtractError("layout changed during the flat substrate extraction")
    except (ExtractError, OSError) as exc:
        return FlatNmosBulk(
            reason=_EXCLUDED_SUBSTRATE_EXTRACTION_FAILED_REASON.format(error=exc)
        )
    netlist, top_cell_name = extraction[0], extraction[1]
    bodies = _iter_nmos_bodies(
        netlist,
        deck.nfet_class,
        top_cell_name,
        extraction[_DEVICE_INSTANCE_PATHS],
    )
    devices = tuple(
        NmosBody(body.net, body.cells, count) for body, count in Counter(bodies).items()
    )
    bulk = FlatNmosBulk.completed(devices, deck.substrate_net)
    if opts.keep_extracted and path is not None:
        write_census(path, bulk)
    return bulk
