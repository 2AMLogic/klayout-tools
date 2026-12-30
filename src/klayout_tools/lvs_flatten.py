"""Keep-list netlist flatten helper for ``klt lvs`` (issue #5322).

Split out of :mod:`klayout_tools.lvs_combine` to keep that file under its
per-file size ceiling.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Callable, Collection, Mapping
from typing import Any

from .lvs_abstract_cells import layout_str_list
from .lvs_base import LvsError
from .lvs_composite_reference import is_composite
from .netlist_digest import declaration_name, header_circuit_names
from .netlist_normalize_scan import spice_name_key
from .verilog_cell_models import POWER_PINS
from .verilog_netlist import RAIL_PIN_NAMES


def root_selected_circuit(netlist: Any, top: str | None) -> None:
    """Keep the selected interior circuit and its descendants before flattening."""
    from .lvs import _prune_extra_top_circuits

    if top is not None:
        selected = netlist.circuit_by_name(top)
        if selected is not None and any(selected.each_ref()):
            _prune_extra_top_circuits(netlist, selected)


def _is_pin_only(circuit: Any) -> bool:
    """No devices and no subcircuit instances of its own -- the shape a
    library stub and an abstracted cell's black box both take."""
    return not any(True for _ in circuit.each_device()) and not any(
        True for _ in circuit.each_subcircuit()
    )


def _is_feed_through(circuit: Any) -> bool:
    """Whether one net joins two of the circuit's pins."""
    return any(net.pin_count() > 1 for net in circuit.each_net())


def _is_black_box(circuit: Any) -> bool:
    """An instantiated pin-only cell with an interface and no feed-through nets."""
    return (
        _is_pin_only(circuit)
        and any(True for _ in circuit.each_ref())
        and any(True for _ in circuit.each_pin())
        and not _is_feed_through(circuit)
    )


def has_gate_level_reference(reference_spec: Mapping[str, Any]) -> bool:
    return reference_spec.get("form") == "gate-level-verilog" or is_composite(
        reference_spec
    )


def layout_keep(
    netlist: Any,
    reference_spec: Mapping[str, Any],
    flatten_reference: bool | list[str],
    top: str | None = None,
) -> set[str] | None:
    """Literal black-box names a layout flatten leaves in place.

    Gate-level references retain their layout cells for power grading (#12209),
    when the reference is flattened too.
    For SPICE, only the compared hierarchy contributes black boxes (#12238),
    with or without ``flatten_reference`` (#12245).
    A feed-through must still join its callers' nets when inlined.
    """
    from .lvs import _reachable_circuits

    gate_level = has_gate_level_reference(reference_spec)
    if gate_level and not flatten_reference:
        return None
    circuits = (
        netlist.each_circuit()
        if gate_level
        else _reachable_circuits(netlist, top, "layout")
    )
    return {circuit.name for circuit in circuits if _is_black_box(circuit)} or None


def abstraction_selection(
    layout_spec: Mapping[str, Any],
    layout_path: str,
    flatten_reference: bool | list[str],
) -> dict[str, bool]:
    """Whether extraction's globs select each GDS cell, keyed by KLayout name.

    The globs are case-sensitive and SPICE names are not, so physical names
    decide: those placed under the top, or any master if none is placed.
    ``{}`` without an inline abstraction or a reference flatten to use it.
    """
    from ._layout import load_layout

    patterns = tuple(layout_str_list(dict(layout_spec), "abstract_cells"))
    if "netlist" in layout_spec or not (patterns and flatten_reference):
        return {}
    layout = load_layout(layout_path, LvsError)
    top = layout_spec.get("top")
    placed = set((layout.cell(top) if top else layout.top_cell()).called_cells())
    found: dict[str, tuple[bool, bool]] = {}  # name key -> (placed, selected)
    for cell in layout.each_cell():
        key = spice_name_key(cell.name)
        matched = any(fnmatch.fnmatchcase(cell.name, p) for p in patterns)
        entry = (cell.cell_index() in placed, matched)
        found[key] = max(entry, found.get(key, entry))
    return {key: selected for key, (_, selected) in found.items()}


def _expected_spice_cells(
    reference_netlist: Any,
    layout_spec: dict[str, Any],
    reference_subckts: Collection[str],
    cell_selection: Mapping[str, bool],
) -> set[str] | None:
    """Reference name keys whose absence the layout can establish, None for all.

    A specialized circuit is selected as its declaration's cell. A cell the
    GDS lacks has no physical case, so the globs match it in any case.
    """
    if "netlist" in layout_spec:
        return None
    patterns = [
        spice_name_key(p) for p in layout_str_list(layout_spec, "abstract_cells")
    ]
    declared = header_circuit_names(reference_subckts)
    expected = set()
    for circuit in reference_netlist.each_circuit():
        name = spice_name_key(circuit.name)
        source = declaration_name(name, declared)
        selected = cell_selection.get(source)
        if selected is None:
            selected = any(fnmatch.fnmatchcase(source, p) for p in patterns)
        if selected:
            expected.add(name)
    return expected


def _holds_devices(netlist: Any, top: str | None) -> bool:
    """Whether the compared ``top`` of a layout netlist, or anything beneath
    it, holds a device."""
    from .lvs import _reachable_circuits

    return any(
        any(True for _ in circuit.each_device())
        for circuit in _reachable_circuits(netlist, top, "layout")
    )


def _stands_for_a_cell(
    circuit: Any, supplies: Collection[str], master_pins: list[str] | None
) -> bool:
    """An instantiated signal-bearing stub with no feed-through wiring.

    The planar converter emits only connected pins. A library master reveals
    the signal pins of a spare even when every instance leaves them open.
    For a design module or an expanded CDL cell, inspect its own interface.
    """
    pins = (
        master_pins
        if master_pins is not None
        else (p.name() for p in circuit.each_pin())
    )
    return (
        any(circuit.each_ref())
        and any(pin.upper() not in supplies for pin in pins)
        and not _is_feed_through(circuit)
    )


def flatten_reference(
    netlist: Any,
    top: str | None,
    flatten: bool | list[str],
    layout_netlist: Any,
    *,
    gate_level: bool,
    supply_nets: list[str],
    reference_subckts: frozenset[str],
    layout_spec: dict[str, Any],
    layout_hierarchy: list[str],
    cell_selection: Mapping[str, bool],
    master_pin_orders: Mapping[str, list[str]] | None = None,
    composite: bool = False,
    layout_flattened: bool = False,
) -> dict[str, Any] | None:
    """Apply the same keep rule before comparison or after stack normalization."""
    from .lvs import _flatten_netlist_safely

    root_selected_circuit(netlist, top)
    keep: list[str] | set[str] | None = flatten if isinstance(flatten, list) else None
    if flatten is True and gate_level:
        keep = _automatic_keep(
            netlist,
            layout_netlist,
            layout_spec.get("top"),
            layout_hierarchy,
            supply_nets,
            frozenset(spice_name_key(name) for name in reference_subckts),
            master_pin_orders or {},
            composite,
        )
    elif not gate_level:
        stubs = _spice_stub_keep(
            netlist,
            layout_netlist,
            set(layout_hierarchy[1:]),
            supply_nets,
            layout_flattened=layout_flattened,
            expected_cells=_expected_spice_cells(
                netlist, layout_spec, reference_subckts, cell_selection
            ),
        )
        # Resolve user globs against all circuits, including device-bearing wrappers.
        matches = _keep_matcher(keep)
        keep = {c.name for c in netlist.each_circuit() if matches(c.name)} | stubs
    uncompared = [] if gate_level else _uncompared_stubs(netlist, keep, top)
    warning = _flatten_netlist_safely(netlist, "reference", keep=keep, top=top)
    if warning is not None and uncompared:
        warning["description"] += (
            "; calls to these pin-only circuit(s) were removed, so their "
            f"instances are NOT verified: {', '.join(uncompared)}"
        )
        warning["details"] = {"uncompared_cells": uncompared}
    return warning


def _uncompared_stubs(
    netlist: Any, keep: list[str] | set[str] | None, top: str | None
) -> list[str]:
    """The compared hierarchy's black boxes a flatten is about to delete."""
    from .lvs import _reachable_circuits

    is_kept = _keep_matcher(keep)
    return sorted(
        circuit.name
        for circuit in _reachable_circuits(netlist, top, "reference")
        if _is_black_box(circuit) and not is_kept(circuit.name)
    )


def _layout_stub_names(layout_netlist: Any) -> tuple[set[str], set[str]]:
    """KLayout name keys for declared and instantiated pin-only layout circuits."""
    declared: set[str] = set()
    instantiated: set[str] = set()
    for circuit in layout_netlist.each_circuit():
        if _is_pin_only(circuit):
            name = spice_name_key(circuit.name)
            declared.add(name)
            if any(True for _ in circuit.each_ref()):
                instantiated.add(name)
    return declared, instantiated


def _spice_stub_keep(
    reference_netlist: Any,
    layout_netlist: Any,
    layout_callees: set[str],
    supply_nets: list[str],
    *,
    layout_flattened: bool,
    expected_cells: set[str] | None,
) -> set[str]:
    """Preserve paired black boxes and calls missing from the selected layout.

    The pre-flatten callees distinguish an inlined wrapper from an absent
    cell. Only a layout flatten preserves a called stub automatically. An
    absent rail-only cell or an unselected physical cell can flatten.
    """
    declared, instantiated = _layout_stub_names(layout_netlist)
    rails = RAIL_PIN_NAMES | {name.upper() for name in supply_nets}
    keep = set()
    for circuit in reference_netlist.each_circuit():
        if not _is_pin_only(circuit) or _is_feed_through(circuit):
            continue
        name = spice_name_key(circuit.name)
        if name in layout_callees:
            keep_stub = layout_flattened and name in instantiated
        else:
            signal = any(pin.name().upper() not in rails for pin in circuit.each_pin())
            expected = expected_cells is None or name in expected_cells
            keep_stub = signal and (
                name in declared or (expected and any(circuit.each_ref()))
            )
        if keep_stub:
            keep.add(circuit.name)
    return keep


def _automatic_keep(
    reference_netlist: Any,
    layout_netlist: Any,
    layout_top: str | None,
    layout_reachable: Collection[str],
    supply_nets: list[str],
    expanded_subckts: frozenset[str],
    master_pin_orders: Mapping[str, list[str]],
    composite: bool,
) -> set[str]:
    """The reference circuits to preserve under boolean flattening (issue #9935).

    Preserve a pin-only reference stub when its namesake is a layout black
    box, so the instances still pair after the design hierarchy is flattened.

    ``expanded_subckts`` contains the declarations in the FinFET reference
    read by KLayout. For a declared, empty circuit with only rail or supply
    pins (including no pins), require a layout *instance* (issue #11937).
    Extraction can retain an uncalled circuit for a fill or tap's rail text.
    A nested CDL call can also produce a pinless reader placeholder when its
    definition was omitted during conversion. Keep those placeholders and
    planar stubs whenever the layout declares their namesake, so a missing
    instance still produces a mismatch.

    Keep an absent cell when the layout hierarchy is device-free. For a
    composite reference only its Verilog library cells qualify, regardless
    of devices on the SPICE side. ``layout_reachable`` identifies the
    compared hierarchy before flattening could erase its instances (#11995).
    """

    declared, instantiated = _layout_stub_names(layout_netlist)
    rails = RAIL_PIN_NAMES | {name.upper() for name in supply_nets}
    supplies = rails | POWER_PINS
    master_pins = {
        spice_name_key(name): pins for name, pins in master_pin_orders.items()
    }
    stubs = {
        spice_name_key(circuit.name): circuit
        for circuit in reference_netlist.each_circuit()
        if _is_pin_only(circuit)
    }
    if composite:
        candidates = set(master_pins)
    elif _holds_devices(layout_netlist, layout_top):
        candidates = set()
    else:
        candidates = set(stubs)
    missing = candidates.difference(layout_reachable)
    keep: set[str] = set()
    for name, circuit in stubs.items():
        needs_instance = name in expanded_subckts and all(
            pin.name().upper() in rails for pin in circuit.each_pin()
        )
        eligible = instantiated if needs_instance else declared
        if name in eligible or (
            name in missing
            and _stands_for_a_cell(circuit, supplies, master_pins.get(name))
        ):
            keep.add(circuit.name)
    return keep


def _keep_matcher(keep: list[str] | set[str] | None) -> Callable[[str], bool]:
    """A set holds exact KLayout names. A user list holds case-insensitive globs."""
    if isinstance(keep, set):
        return keep.__contains__
    patterns = [pattern.lower() for pattern in keep or ()]
    return lambda name: any(
        fnmatch.fnmatchcase(name.lower(), pattern) for pattern in patterns
    )


def flatten_keeping(
    netlist: Any, keep: list[str] | set[str] | None
) -> tuple[int, int, str]:
    """Flatten ``netlist`` in place, optionally sparing circuits named by ``keep``.

    With no ``keep`` this is exactly ``netlist.flatten()``. Otherwise every
    circuit that is *called* by another circuit is flattened into its callers,
    except those in an inferred set of names or matching a caller-supplied
    glob (case-insensitive ``fnmatch``). Top circuits always survive because
    they have no callers to inline them into.

    Returns ``(circuits_before, circuits_after, note)``; the counts exclude
    the kept circuits, so they say how much hierarchy was actually removed.
    ``note`` is the disclosure suffix for the ``topology.flattened`` warning
    (``" (kept un-flattened: A, B)"``), or ``""`` when nothing was kept.
    """

    before = sum(1 for _ in netlist.each_circuit())
    if not keep:
        netlist.flatten()
        return before, sum(1 for _ in netlist.each_circuit()), ""
    is_kept = _keep_matcher(keep)
    kept: list[str] = []
    doomed = []
    for circuit in netlist.each_circuit():
        if is_kept(circuit.name):
            kept.append(circuit.name)
        elif any(True for _ in circuit.each_ref()):
            doomed.append(circuit)  # called by someone: not a top circuit
    for circuit in doomed:
        netlist.flatten_circuit(circuit)
    note = f" (kept un-flattened: {', '.join(sorted(kept))})" if kept else ""
    after = sum(1 for _ in netlist.each_circuit())
    return before - len(kept), after - len(kept), note


def uncalled_survivors(
    netlist: Any, keep: list[str] | set[str] | None, top: str | None
) -> list[tuple[str, bool]]:
    """The circuits nothing instantiates that a flatten leaves beside the
    selected ``top``, as ``(name, has_devices)`` sorted by name (issue
    #10816).

    ``Netlist.flatten()`` keeps every uncalled circuit: beside the top, that
    is a device-less cell the extraction kept without an instance call (fill,
    tap) or an unrelated circuit of a SPICE file. Each is removed before the
    compare, so none is a second top. Never the selected circuit itself, nor
    a kept one, which the ``kept un-flattened`` suffix already names. ``[]``
    when ``top`` is not given or names no circuit in ``netlist``: nothing
    then tells the top apart from the rest.
    """

    selected = netlist.circuit_by_name(top) if top is not None else None
    if selected is None:
        return []
    is_kept = _keep_matcher(keep)
    return sorted(
        (circuit.name, any(True for _ in circuit.each_device()))
        for circuit in netlist.each_circuit()
        if circuit.name != selected.name
        and not any(True for _ in circuit.each_ref())
        and not is_kept(circuit.name)
    )


def uncalled_note(survivors: list[tuple[str, bool]]) -> str:
    """The ``topology.flattened`` clause naming ``uncalled_survivors``, or
    ``""`` when there are none (issue #10816).

    Device-less circuits and those carrying devices are listed apart, so an
    uncalled circuit of a SPICE file is never described as an empty cell.
    """

    if not survivors:
        return ""
    device_less = [name for name, has_devices in survivors if not has_devices]
    with_devices = [name for name, has_devices in survivors if has_devices]
    groups = []
    if device_less:
        groups.append(f"{', '.join(device_less)} (no devices)")
    if with_devices:
        groups.append(f"{', '.join(with_devices)} (with devices)")
    return (
        f"; {len(survivors)} circuit(s) that nothing instantiates are pruned "
        f"before the compare: {' and '.join(groups)}"
    )


def flatten_and_describe(
    netlist: Any, side: str, keep: list[str] | set[str] | None, top: str | None
) -> str | None:
    """Flatten ``netlist`` in place (:func:`flatten_keeping`) and return the
    ``topology.flattened`` description for ``side``, or ``None`` when nothing
    was flattened.

    The ``top-level circuit(s)`` count leaves out the circuits nothing
    instantiates that the flatten left beside ``top``, which the description
    names instead (issue #10816): each is removed before the compare, so
    none is a second top. A side with no such circuit reads exactly as it
    did before.
    """

    circuits_before, circuits_after, kept_note = flatten_keeping(netlist, keep)
    if circuits_before == circuits_after:
        return None
    survivors = uncalled_survivors(netlist, keep, top)
    return (
        f"options.flatten_{side} flattened the {side} netlist before "
        f"comparing: {circuits_before} circuit(s) were collapsed into "
        f"{circuits_after - len(survivors)} top-level circuit(s), substituting "
        "every subcircuit-call instance in place"
        + uncalled_note(survivors)
        + " -- this compare verified topology only after removing the original "
        "hierarchy boundaries on "
        f'this side{kept_note} (see docs/cli/lvs.md, "topology.flattened")'
    )
