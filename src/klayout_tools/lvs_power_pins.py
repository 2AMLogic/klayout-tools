"""Resolve and classify the layout pins used by gate-level LVS power checks."""

from __future__ import annotations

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


#: ``power_connectivity.well_pin_method.method`` (issue #8319): the abstract
#: extraction bound each instance's n-well body pin to the restored well
#: conductor under it.
WELL_PIN_METHOD_ABSTRACT_WELL_CONDUCTOR = "abstract-well-conductor"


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
    resolved to no net at all. A row whose ``(master, pin)`` is in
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
        for sub in circuit.each_subcircuit():
            ref = sub.circuit_ref()
            if ref is None:
                continue
            for pin in ref.each_pin():
                name = pin.name()
                if not name or name.upper() not in power_pin_names:
                    continue
                net = sub.net_for_pin(pin.id())
                rows.append(
                    {
                        "circuit": circuit.name,
                        "instance": sub.expanded_name(),
                        "cell": ref.name,
                        "pin": name.upper(),
                        "net": net.expanded_name() if net is not None else None,
                        "well_layer": (ref.name.upper(), name.upper())
                        in well_layer_pins,
                    }
                )
    return rows


_EXCLUDED_WELL_PIN_REASON = (
    "well/substrate-layer LEF pin; its per-instance net comes from "
    "probing whatever conductor crosses the well, and substrate "
    "continuity through the cells' taps is not modelled in "
    "abstract-cell extraction, so it is not checked"
)

#: Issue #8319: an n-well pin in a pre-extracted netlist without the
#: ``NWELL_BODY_BINDING_MARKER`` header -- its net may be the old probe's.
_EXCLUDED_UNMARKED_NWELL_PIN_REASON = (
    "well/substrate-layer LEF pin on an n-well layer, in a layout netlist "
    "not marked as extracted with the n-well body binding (issue #8319), so "
    "its per-instance net may come "
    "from probing whatever conductor crosses the well; re-extract it with "
    "`klt extract --abstract-cells` from this klt to check it"
)


def _excluded_well_pins(
    rows: list[dict[str, Any]],
    nwell_pins: frozenset[tuple[str, str]] = frozenset(),
) -> list[dict[str, Any]]:
    """``power_connectivity.excluded_pins[]`` (issue #4363): one entry per pin
    name whose rows were set aside because the LEF draws it on a well/substrate
    layer. A pin whose every row is an n-well pin (``nwell_pins``) carries the
    issue #8319 re-extraction reason instead."""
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
                _EXCLUDED_UNMARKED_NWELL_PIN_REASON
                if all(
                    (row["cell"].upper(), row["pin"]) in nwell_pins for row in members
                )
                else _EXCLUDED_WELL_PIN_REASON
            ),
        }
        for pin, members in sorted(by_pin.items())
    ]
