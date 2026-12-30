"""Black boxes under ``options.flatten_layout`` plus ``flatten_reference``
against a SPICE reference (issue #12238).

Flattening a pin-only circuit merges nothing: it only deletes the instance.
With both options on, both sides lost their black-box instances and whatever
was left matched, however many there were and however they were wired. The
keep-lists here leave those instances in place, so both flattens collapse only
the hierarchy around them. A gate-level reference has its own stub rule
(``lvs_flatten.flatten_reference``).
"""

from __future__ import annotations

import glob
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

from .lvs_composite_reference import is_composite
from .lvs_flatten import _is_pin_only
from .verilog_netlist import RAIL_PIN_NAMES

if TYPE_CHECKING:
    from .lvs_run_options import _LvsRunOptions


def _keeps_black_boxes(reference_spec: Mapping[str, Any], opts: _LvsRunOptions) -> bool:
    """Both sides are flattened, against a SPICE reference: ``plain-element``
    (the default) or ``subckt-call``, with no
    ``reference.gate_level_verilog`` beside it."""
    return (
        opts.flatten_layout
        and bool(opts.flatten_reference)
        and reference_spec.get("form") != "gate-level-verilog"
        and not is_composite(reference_spec)
    )


def _is_black_box(circuit: Any) -> bool:
    """A pin-only circuit that is instantiated and has pins to compare. A
    feed-through (two pins on one net) is not one: its net has to join its
    callers' nets. Neither is a circuit with no pins, which has no
    connectivity to verify."""
    return (
        _is_pin_only(circuit)
        and any(True for _ in circuit.each_ref())
        and any(True for _ in circuit.each_pin())
        and all(net.pin_count() <= 1 for net in circuit.each_net())
    )


def layout_black_boxes(
    netlist: Any,
    top: str | None,
    reference_spec: Mapping[str, Any],
    opts: _LvsRunOptions,
) -> list[str] | None:
    """The keep-list ``options.flatten_layout`` applies: the black boxes
    reachable from the compared ``top``, or ``None`` when there are none or the
    request is not one that keeps them."""
    from .lvs import _reachable_circuits

    if not _keeps_black_boxes(reference_spec, opts):
        return None
    return [
        glob.escape(circuit.name)
        for circuit in _reachable_circuits(netlist, top, "layout")
        if _is_black_box(circuit)
    ] or None


def reference_flatten(
    reference_spec: Mapping[str, Any],
    reference_netlist: Any,
    layout_netlist: Any,
    layout_names: Collection[str],
    opts: _LvsRunOptions,
) -> bool | list[str]:
    """``options.flatten_reference`` as the reference flatten applies it.

    Unchanged, except against a SPICE reference with ``options.flatten_layout``:
    then the reference stubs that stand for a layout black box are kept too,
    whether it is ``true`` or a keep-list (``True`` when there are none).
    ``layout_netlist`` is already flattened, so what it still instantiates is
    what it kept; ``layout_names`` are its upper-cased circuit names from
    *before* that flatten.

    A stub with a signal pin is kept when the layout declares a pin-only
    circuit of its name, so a missing layout call is still compared. A
    rail-only stub (fill, tap) needs the layout to instantiate it, since
    extraction can retain an uncalled circuit for a rail label alone. When the
    layout holds any black box, a signal stub whose name it never had is kept
    as well: that cell is missing from the layout, not flattened by it.
    """
    flatten = opts.flatten_reference
    if not _keeps_black_boxes(reference_spec, opts):
        return flatten
    declared: set[str] = set()
    instantiated: set[str] = set()
    for circuit in layout_netlist.each_circuit():
        if _is_pin_only(circuit):
            declared.add(circuit.name.upper())
            if any(True for _ in circuit.each_ref()):
                instantiated.add(circuit.name.upper())
    rails = RAIL_PIN_NAMES | {name.upper() for name in opts.supply_nets}
    keep = list(flatten) if isinstance(flatten, list) else []
    for circuit in reference_netlist.each_circuit():
        if not _is_pin_only(circuit):
            continue
        name = circuit.name.upper()
        signal = any(pin.name().upper() not in rails for pin in circuit.each_pin())
        paired = name in (declared if signal else instantiated)
        absent = (
            signal
            and bool(instantiated)
            and name not in layout_names
            and _is_black_box(circuit)
        )
        if paired or absent:
            keep.append(glob.escape(circuit.name))
    return keep or True
