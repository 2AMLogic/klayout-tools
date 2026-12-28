"""Resolve and classify the layout pins used by gate-level LVS power checks."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from .extract_base import ExtractError

#: LEF ``LAYER`` name fragments that mark a well/substrate-implant pin (issue
#: #4363): a standard-cell body-bias pin (``VNB``/``VPB`` on sky130) is drawn
#: as a ``pwell``/``nwell`` rectangle, not metal.
_WELL_LAYER_TAGS = ("pwell", "nwell", "psub", "nsub", "subs")


def _well_layer_lef_pins(lef_paths: tuple[str, ...]) -> frozenset[tuple[str, str]]:
    """``{(MACRO, PIN)}`` (both upper-cased) for every LEF pin whose ``PORT``
    geometry sits only on well/substrate layers (issue #4363).

    Decided from the LEF pin's own layer, never from its name: an abstract-cell
    probe of such a pin lands on whatever conductor happens to cross the well
    at that point, so its per-instance net is arbitrary rather than a wiring
    fact. Empty when ``lef_paths`` is empty or no LEF is readable (an
    unreadable path was already reported by the extraction itself)."""
    if not lef_paths:
        return frozenset()
    from .extract_abstract import load_abstract_cell_lefs

    try:
        macros = load_abstract_cell_lefs(tuple(lef_paths))
    except ExtractError:
        return frozenset()
    found: set[tuple[str, str]] = set()
    for macro, (_path, pins) in macros.items():
        for pin, boxes in pins.items():
            layers = [str(box.get("layer") or "").lower() for box in boxes]
            if layers and all(
                any(tag in layer for tag in _WELL_LAYER_TAGS) for layer in layers
            ):
                found.add((macro.upper(), pin.upper()))
    return frozenset(found)


def _nwell_layer_lef_pins(lef_paths: tuple[str, ...]) -> frozenset[tuple[str, str]]:
    """The subset of :func:`_well_layer_lef_pins` whose every ``PORT`` box is
    on an n-well layer (issue #8319): sky130 ``VPB``, gf180mcu ``VNW``.

    Abstract-cell extraction binds these to the restored ``nwell`` conductor
    under the instance (``LEF_NWELL_BODY_ROLE`` in ``extract_abstract``), a
    deterministic wiring fact, so :func:`_power_connectivity_report` can check
    them. Substrate-layer pins (``pwell``/``psub``/``subs``) are not in it:
    they bind to the deck's synthesized substrate global instead."""
    if not lef_paths:
        return frozenset()
    from .extract_abstract import lef_layer_is_nwell, load_abstract_cell_lefs

    try:
        macros = load_abstract_cell_lefs(tuple(lef_paths))
    except ExtractError:
        return frozenset()
    found: set[tuple[str, str]] = set()
    for macro, (_path, pins) in macros.items():
        for pin, boxes in pins.items():
            layers = [str(box.get("layer") or "") for box in boxes]
            if layers and all(lef_layer_is_nwell(layer) for layer in layers):
                found.add((macro.upper(), pin.upper()))
    return frozenset(found)


def netlist_nwell_body_bindings(netlist_path: str) -> frozenset[tuple[str, str]]:
    """``{(MASTER, PIN)}`` (upper-cased) that the header comments of the SPICE
    netlist at ``netlist_path`` say ``klt extract`` bound to the well
    conductor (issue #8319). Scope is per master and pin: a binding for one
    master never vouches for another. An unreadable file reads as empty -- the
    pins then stay excluded, never trusted."""
    from .extract_abstract import NWELL_BODY_BINDING_MARKER

    found: set[tuple[str, str]] = set()
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.startswith("*"):
                    if line.strip():
                        break
                    continue
                _head, marker, rest = line.partition(NWELL_BODY_BINDING_MARKER)
                fields = rest.split()
                if marker and len(fields) == 2:
                    found.add((fields[0].upper(), fields[1].upper()))
    except OSError:
        return frozenset()
    return frozenset(found)


def inline_nwell_body_bindings(
    abstracted_cells: list[dict[str, Any]],
) -> frozenset[tuple[str, str]]:
    """The same ``{(MASTER, PIN)}`` set from an inline extraction's
    ``abstracted_cells[]`` report (issue #8319)."""
    return frozenset(
        (str(entry["cell"]).upper(), str(pin).upper())
        for entry in abstracted_cells
        for pin in entry.get("nwell_body_pins", ())
    )


def layout_nwell_body_bindings(
    layout_netlist_path: str | None,
    abstracted_cells: list[dict[str, Any]] | None,
) -> tuple[frozenset[tuple[str, str]], bool]:
    """``(bindings, extraction_known_current)`` for the layout under compare
    (issue #8319): the ``{(MASTER, PIN)}`` the extraction bound, and whether
    that extraction is known to be this klt's. An inline run
    (``layout_netlist_path is None``) is; a pre-extracted netlist is only when
    its header binds some pin, since one with none reads the same whether it
    predates the binding or this klt bound nothing."""
    if layout_netlist_path is None:
        return inline_nwell_body_bindings(abstracted_cells or []), True
    bound = netlist_nwell_body_bindings(layout_netlist_path)
    return bound, bool(bound)


#: ``power_connectivity.well_pin_method.method`` (issue #8319): the abstract
#: extraction bound each instance's n-well body pin to the restored well
#: conductor under it.
WELL_PIN_METHOD_ABSTRACT_WELL_CONDUCTOR = "abstract-well-conductor"

#: ``power_connectivity.substrate_pin_method.method`` (issue #8325): a flat
#: transistor-level extraction of the same GDS answered the substrate-layer
#: pin from every NMOS device's bulk net -- the abstract extraction binds it
#: to the deck's synthesized substrate global, which cannot tell a tied
#: substrate from an untied one.
SUBSTRATE_PIN_METHOD_FLAT_DEVICE_BULK = "flat-device-bulk"


def _observed_substrate_pin_cells(
    expected_nets: dict[str, str] | None,
    substrate_layer_pins: frozenset[tuple[str, str]],
    excluded_pins: list[dict[str, Any]],
) -> dict[str, frozenset[str]]:
    """``{pin: {MASTER, ...}}`` (masters upper-cased) for every
    ``expected_nets`` key that names a substrate-layer LEF pin **a placed
    instance carries** (issue #8325): the pins the flat bulk-net analysis is
    run for, and for each the cells whose own devices may answer it.

    Read off ``excluded_pins`` -- built from the instances the layout netlist
    actually holds -- and narrowed to the ``(master, pin)`` pairs the LEF
    draws on a substrate layer, so a pin only an unplaced macro declares, or
    a master that merely shares the name, is never selected. Empty when
    ``expected_nets`` is ``None`` or names no such pin -- which is what keeps
    the flat extraction from running on every other ``klt lvs``."""
    found: dict[str, frozenset[str]] = {}
    for entry in excluded_pins:
        pin = entry["pin"]
        cells = frozenset(
            cell.upper()
            for cell in entry["cells"]
            if (cell.upper(), pin) in substrate_layer_pins
        )
        if pin in (expected_nets or {}) and cells:
            found[pin] = cells
    return found


def _respelled_nets(circuit: Any) -> Iterator[tuple[Any, str]]:
    """``(net, spelling)`` for every net of ``circuit`` whose name an earlier
    net of it already holds (issue #11196).

    Two ``kdb.Net`` objects are electrically disjoint whatever they are
    called -- inline extraction gives every island labelled ``VDD`` that one
    name -- so grouping rows by name alone reads a fragmented supply as one.
    Later holders take ``$1``, ``$2``, ... in ``each_net()`` order, as
    ``NetlistSpiceWriter`` spells them, so an inline run reports the names a
    written ``layout.netlist`` reads back as. Names are compared upper-cased,
    as the findings compare them. Per circuit only: each circuit's own
    ``VDD`` stays ``VDD``. A ``kdb.Net`` carries no identity to key a lookup
    by, so each reader indexes these pairs by what refers to the net on its
    own side -- :func:`_respelled_net_pins` by subcircuit pin, the NMOS bulk
    census by device terminal (issue #11233).
    """
    taken: set[str] = set()
    last_suffix: dict[str, int] = {}
    for net in circuit.each_net():
        name = net.expanded_name()
        spelling = name
        suffix = last_suffix.get(name.upper(), 0)
        while spelling.upper() in taken:
            suffix += 1
            spelling = f"{name}${suffix}"
        taken.add(spelling.upper())
        if spelling != name:
            last_suffix[name.upper()] = suffix
            yield net, spelling


def _respelled_net_pins(circuit: Any) -> dict[tuple[int, int], str]:
    """``{(subcircuit id, pin id): net spelling}`` for the instance pins of
    ``circuit`` on a net :func:`_respelled_nets` respells."""
    respelled: dict[tuple[int, int], str] = {}
    for net, spelling in _respelled_nets(circuit):
        for ref in net.each_subcircuit_pin():
            respelled[(ref.subcircuit().id(), ref.pin_id())] = spelling
    return respelled


def _power_pin_connections(
    layout_netlist: Any,
    power_pin_names: frozenset[str],
    well_layer_pins: frozenset[tuple[str, str]] = frozenset(),
) -> list[dict[str, Any]]:
    """Every ``(instance, power/ground pin) -> net`` edge in
    ``layout_netlist`` (issue #1952).

    Walks each circuit's subcircuit instances and, for every pin its master
    declares whose (upper-cased) name is in ``power_pin_names`` -- the
    library-derived power-pin universe :func:`_gate_level_power_pin_names`
    computes, never a hardcoded per-PDK name table -- records which net that
    instance actually connects it to. ``net`` is ``None`` when the pin
    resolved to no net at all, and carries a ``$<k>`` suffix when another net
    of the circuit already holds its name (:func:`_respelled_net_pins`, issue
    #11196). A row whose ``(master, pin)`` is in
    ``well_layer_pins`` (:func:`_well_layer_lef_pins`, issue #4363) carries
    ``well_layer: True``; :func:`_power_connectivity_report` sets those aside
    and discloses them instead of checking them.

    **Must run before :func:`_prune_power_only_circuits`**, not
    after. A filler/tap cell is *only* power pins, so pruning removes
    exactly the instances whose power connectivity is the only thing about
    them a compare could ever check -- and an unconditionally-inserted
    filler shorting ``VPWR``/``VGND`` onto a signal net is the concrete
    defect class issue #1442 fixed at the source. Checking after the prune
    would silently exempt them.
    """
    rows: list[dict[str, Any]] = []
    for circuit in layout_netlist.each_circuit():
        respelled = _respelled_net_pins(circuit)
        for sub in circuit.each_subcircuit():
            ref = sub.circuit_ref()
            if ref is None:
                continue
            for pin in ref.each_pin():
                name = pin.name()
                if not name or name.upper() not in power_pin_names:
                    continue
                net = sub.net_for_pin(pin.id())
                spelling = None
                if net is not None:
                    spelling = respelled.get((sub.id(), pin.id()), net.expanded_name())
                rows.append(
                    {
                        "circuit": circuit.name,
                        "instance": sub.expanded_name(),
                        "cell": ref.name,
                        "pin": name.upper(),
                        "net": spelling,
                        "well_layer": (ref.name.upper(), name.upper())
                        in well_layer_pins,
                    }
                )
    return rows


#: Issue #9056: how many instance names the refusal of a ``same_as`` anchor
#: that resolved to no row lists before truncating (``... and N more``). A
#: real rail carries hundreds of instances and the caller needs only to
#: recognise the spelling they meant; the remainder is counted, never dropped.
_SAME_AS_CARRIER_SAMPLE_LIMIT = 10


def _describe_pin_carriers(rows: Sequence[dict[str, Any]], pin: str) -> str:
    """The clause of that refusal naming what this run did check (issue
    #9056): the instances whose ``pin`` rows exist -- the rows' own spelling,
    sorted without regard to case and named once each -- or the statement
    that no checked layout-side instance carries the pin at all.

    The remedy it replaces sent the caller to ``klt extract``'s ``X`` cards,
    which carry the ``klayout`` engine's instance names and not the
    ``klayout-runset`` engine's own extracted netlist. The rows are the ones
    the active engine graded, so the list is right for both."""
    carrying = sorted(
        {row["instance"] for row in rows if row["pin"] == pin},
        key=lambda name: (name.upper(), name),
    )
    if not carrying:
        return f"no checked layout-side instance in this run carries pin {pin!r}"
    limit = _SAME_AS_CARRIER_SAMPLE_LIMIT
    shown = ", ".join(repr(name) for name in carrying[:limit])
    hidden = len(carrying) - limit
    if hidden > 0:
        shown += f", ... and {hidden} more"
    return (
        f"the checked layout-side instances in this run that carry pin {pin!r}: {shown}"
    )


_EXCLUDED_WELL_PIN_REASON = (
    "well/substrate-layer LEF pin; its per-instance net comes from "
    "probing whatever conductor crosses the well, and substrate "
    "continuity through the cells' taps is not modelled in "
    "abstract-cell extraction, so it is not checked"
)

#: Issue #8319: an n-well pin left unbound by an extraction known to be
#: current (an inline run, or a netlist whose header binds other pins).
_EXCLUDED_UNBOUND_NWELL_PIN_REASON = (
    "well/substrate-layer LEF pin on an n-well layer that this extraction "
    "did not bind to the n-well conductor (issue #8319): an access point was "
    "not a well one (e.g. a metal label) or an instance missed the `nwell` "
    "conductor, so its per-instance net is not a well fact; see the "
    "extraction warnings -- re-extracting gives the same result"
)

#: Issue #8319: a pre-extracted netlist with no n-well binding line at all. A
#: pre-#8319 netlist and a current extraction that bound none of its n-well
#: pins read the same, so the reason names both rather than guessing.
_EXCLUDED_UNRECORDED_NWELL_PIN_REASON = (
    "well/substrate-layer LEF pin on an n-well layer, in a layout netlist "
    "that records no n-well body binding (issue #8319); either it was "
    "extracted before that binding existed -- then re-extract it with "
    "`klt extract --abstract-cells` from this klt to check it -- or this klt "
    "extracted it and bound none of its n-well pins, and a re-extract gives "
    "the same result (see the extraction warnings); the two cannot be told "
    "apart from the netlist"
)

#: Issue #8325: a substrate-layer pin ``expected_nets`` named, in a run that
#: compares a pre-extracted ``layout.netlist`` -- no GDS to analyse.
_EXCLUDED_SUBSTRATE_NO_GDS_REASON = (
    "substrate-layer LEF pin named in options.power_connectivity.expected_nets, "
    "but this run compares a pre-extracted layout.netlist, which carries no GDS "
    "to analyse: abstract-cell extraction binds the pin to the synthesized "
    "substrate global, so the tie cannot be established (issue #8325) -- run "
    "klt lvs on the layout GDS (layout.file) to check it"
)

#: Issue #8325: the flat extraction that reads the NMOS bulk nets failed.
_EXCLUDED_SUBSTRATE_EXTRACTION_FAILED_REASON = (
    "substrate-layer LEF pin named in options.power_connectivity.expected_nets, "
    "but the flat extraction that reads the NMOS bulk nets failed (issue "
    "#8325): {error}"
)

#: Issue #8325: the flat extraction recognized no NMOS device.
_EXCLUDED_SUBSTRATE_NO_NMOS_REASON = (
    "substrate-layer LEF pin named in options.power_connectivity.expected_nets, "
    "but the flat extraction found no NMOS device with a body terminal, so no "
    "bulk net evidences whether the substrate is tied (issue #8325)"
)

#: Issue #8325: the flat extraction found NMOS devices, but none inside a
#: placed instance of the cell(s) that declare the pin -- another region's
#: bodies are not evidence about this pin.
_EXCLUDED_SUBSTRATE_UNATTRIBUTED_REASON = (
    "substrate-layer LEF pin named in options.power_connectivity.expected_nets, "
    "but no NMOS device of the flat extraction lies inside a placed instance of "
    "the cell(s) that declare it ({cells}), so no bulk net can be attributed to "
    "the pin (issue #8325)"
)


def _excluded_well_pins(
    rows: list[dict[str, Any]],
    nwell_pins: frozenset[tuple[str, str]] = frozenset(),
    extraction_known_current: bool = False,
) -> list[dict[str, Any]]:
    """``power_connectivity.excluded_pins[]`` (issue #4363): one entry per pin
    name whose rows were set aside because the LEF draws it on a well/substrate
    layer. A pin whose every row is an n-well pin (``nwell_pins``) carries the
    issue #8319 reason instead: "this extraction did not bind it" when
    ``extraction_known_current`` (inline run, or a netlist that binds other
    pins), else the unrecorded-binding reason that does not presume staleness."""
    by_pin: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_pin.setdefault(row["pin"], []).append(row)
    return [
        {
            "pin": pin,
            "cells": sorted({row["cell"] for row in members}),
            "instance_count": len(
                {(row["circuit"], row["instance"]) for row in members}
            ),
            "reason": (
                (
                    _EXCLUDED_UNBOUND_NWELL_PIN_REASON
                    if extraction_known_current
                    else _EXCLUDED_UNRECORDED_NWELL_PIN_REASON
                )
                if all(
                    (row["cell"].upper(), row["pin"]) in nwell_pins for row in members
                )
                else _EXCLUDED_WELL_PIN_REASON
            ),
        }
        for pin, members in sorted(by_pin.items())
    ]
