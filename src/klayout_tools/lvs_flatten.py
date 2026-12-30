"""Keep-list netlist flatten helper for ``klt lvs`` (issue #5322).

Split out of :mod:`klayout_tools.lvs_combine` to keep that file under its
per-file size ceiling.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Collection
from typing import Any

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


def _holds_devices(netlist: Any, top: str | None) -> bool:
    """Whether the compared ``top`` of a layout netlist, or anything beneath
    it, holds a device."""
    from .lvs import _reachable_circuits

    return any(
        any(True for _ in circuit.each_device())
        for circuit in _reachable_circuits(netlist, top, "layout")
    )


def _stands_for_a_cell(circuit: Any, supplies: Collection[str]) -> bool:
    """Whether flattening the pin-only ``circuit`` would only delete instances
    of a logic cell: it is instantiated, declares a signal pin, and has each
    pin on its own net. A rail-only or pinless stub is fill or tap. A
    feed-through module (``assign y = a;``) ties two pins to one net, and has
    to be flattened to join its callers' nets."""
    pins = list(circuit.each_pin())
    nets = [circuit.net_for_pin(pin.id()) for pin in pins]
    names = [net.expanded_name() for net in nets if net is not None]
    return (
        any(True for _ in circuit.each_ref())
        and any(pin.name().upper() not in supplies for pin in pins)
        and len(set(names)) == len(names)
    )


def flatten_reference(
    netlist: Any,
    top: str | None,
    flatten: bool | list[str],
    layout_netlist: Any,
    gate_level: bool,
    supply_nets: list[str],
    expanded_subckts: frozenset[str],
    layout_top: str | None,
    layout_declared: Collection[str],
    composite_cells: Collection[str] = (),
) -> dict[str, Any] | None:
    """Apply the same keep rule before comparison or after stack normalization."""
    from .lvs import _flatten_netlist_safely

    root_selected_circuit(netlist, top)
    return _flatten_netlist_safely(
        netlist,
        "reference",
        keep=resolved_keep(
            flatten,
            netlist,
            layout_netlist,
            gate_level,
            supply_nets,
            expanded_subckts,
            layout_top,
            layout_declared,
            composite_cells,
        ),
        top=top,
    )


def resolved_keep(
    flatten: bool | list[str],
    reference_netlist: Any,
    layout_netlist: Any,
    gate_level: bool,
    supply_nets: list[str],
    expanded_subckts: frozenset[str],
    layout_top: str | None,
    layout_declared: Collection[str],
    composite_cells: Collection[str] = (),
) -> list[str] | None:
    """The keep-list ``options.flatten_reference`` resolves to on the reference
    side (issue #9935).

    A keep-list is taken as given. A boolean ``True`` spares the pin-only
    stubs that pair with a black box the layout kept -- a reference circuit
    with nothing in it whose name the layout holds as a pin-only circuit too
    -- so they still pair after the design's own module hierarchy is
    flattened. Flattening such a stub merges nothing: it only deletes the
    instance, after which nothing on the layout side has a counterpart.

    ``expanded_subckts`` contains the declarations in the FinFET reference
    read by KLayout. For a declared, empty circuit with only rail or supply
    pins (including no pins), require a layout *instance* (issue #11937).
    Extraction can retain an uncalled circuit for a fill or tap's rail text.
    A nested CDL call can also produce a pinless reader placeholder when its
    definition was omitted during conversion. Keep those placeholders and
    planar stubs whenever the layout declares their namesake, so a missing
    instance still produces a mismatch.

    A cell the layout does not declare at all has nothing to pair with, yet
    flattening its stub would delete the reference instance and so hide that
    the layout lacks it (issue #11995). Such a stub is also kept
    (:func:`_stands_for_a_cell`) when the layout cannot be holding the cell's
    transistors instead: no device sits beneath ``layout_top``, or the cell is
    one of ``composite_cells``, which the Verilog half of a composite
    reference instantiates and whose devices its SPICE half does not describe.
    ``layout_declared`` names the layout's circuits before its own flatten,
    which removes the black boxes it inlines.

    The automatic keep rule applies to ``gate-level-verilog`` references.
    Return ``None`` for a bare ``Netlist.flatten()`` when nothing qualifies.
    """

    if isinstance(flatten, list):
        return flatten
    if not flatten or not gate_level:
        return None
    declared: set[str] = set()
    instantiated: set[str] = set()
    for circuit in layout_netlist.each_circuit():
        if _is_pin_only(circuit):
            name = circuit.name.upper()
            declared.add(name)
            if any(True for _ in circuit.each_ref()):
                instantiated.add(name)
    rails = RAIL_PIN_NAMES | {name.upper() for name in supply_nets}
    supplies = rails | POWER_PINS
    known = {name.upper() for name in layout_declared}
    by_cell = not _holds_devices(layout_netlist, layout_top)
    keep: list[str] = []
    for circuit in reference_netlist.each_circuit():
        if not _is_pin_only(circuit):
            continue
        name = circuit.name.upper()
        needs_instance = name in expanded_subckts and all(
            pin.name().upper() in rails for pin in circuit.each_pin()
        )
        eligible = instantiated if needs_instance else declared
        absent = (
            name not in known
            and (by_cell or name in composite_cells)
            and _stands_for_a_cell(circuit, supplies)
        )
        if name in eligible or absent:
            keep.append(circuit.name)
    return keep or None


def flatten_keeping(netlist: Any, keep: list[str] | None) -> tuple[int, int, str]:
    """Flatten ``netlist`` in place, optionally sparing circuits named by ``keep``.

    With no ``keep`` this is exactly ``netlist.flatten()``. Otherwise every
    circuit that is *called* by another circuit is flattened into its callers,
    except those whose name matches a ``keep`` glob (case-insensitive
    ``fnmatch``) -- e.g. pin-only stubs of abstracted cells. Top circuits are
    never flattened away (there is nothing to inline them into).

    Returns ``(circuits_before, circuits_after, note)``; the counts exclude
    the kept circuits, so they say how much hierarchy was actually removed.
    ``note`` is the disclosure suffix for the ``topology.flattened`` warning
    (``" (kept un-flattened: A, B)"``), or ``""`` when nothing was kept.
    """

    before = sum(1 for _ in netlist.each_circuit())
    if not keep:
        netlist.flatten()
        return before, sum(1 for _ in netlist.each_circuit()), ""
    patterns = [g.lower() for g in keep]
    kept: list[str] = []
    doomed = []
    for circuit in netlist.each_circuit():
        if any(fnmatch.fnmatchcase(circuit.name.lower(), g) for g in patterns):
            kept.append(circuit.name)
        elif any(True for _ in circuit.each_ref()):
            doomed.append(circuit)  # called by someone: not a top circuit
    for circuit in doomed:
        netlist.flatten_circuit(circuit)
    note = f" (kept un-flattened: {', '.join(sorted(kept))})" if kept else ""
    after = sum(1 for _ in netlist.each_circuit())
    return before - len(kept), after - len(kept), note


def uncalled_survivors(
    netlist: Any, keep: list[str] | None, top: str | None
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
    patterns = [g.lower() for g in keep or []]
    return sorted(
        (circuit.name, any(True for _ in circuit.each_device()))
        for circuit in netlist.each_circuit()
        if circuit.name != selected.name
        and not any(True for _ in circuit.each_ref())
        and not any(fnmatch.fnmatchcase(circuit.name.lower(), g) for g in patterns)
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
    netlist: Any, side: str, keep: list[str] | None, top: str | None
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
