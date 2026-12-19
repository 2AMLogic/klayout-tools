"""Keep-list netlist flatten helper for ``klt lvs`` (issue #5322).

Split out of :mod:`klayout_tools.lvs_combine` to keep that file under its
per-file size ceiling.
"""

from __future__ import annotations

import fnmatch
from typing import Any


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


def resolved_keep(
    flatten: bool | list[str],
    reference_netlist: Any,
    layout_netlist: Any,
    gate_level: bool,
) -> list[str] | None:
    """The keep-list ``options.flatten_reference`` resolves to on the reference
    side (issue #9935).

    A keep-list is taken as given. A boolean ``True`` spares the pin-only
    stubs that pair with a black box the layout kept -- a reference circuit
    with nothing in it whose name the layout holds as a pin-only circuit too
    -- so they still pair after the design's own module hierarchy is
    flattened. Flattening such a stub merges nothing: it only deletes the
    instance, after which nothing on the layout side has a counterpart.
    Scoped to a ``gate-level-verilog`` reference, whose conversion writes
    every library cell as exactly that stub (a pre-extracted
    ``layout.netlist`` carries no abstraction metadata, so the pairing is
    read off the two netlists). ``None`` -- a bare ``Netlist.flatten()`` --
    when nothing qualifies, so every other request is unchanged.
    """

    if isinstance(flatten, list):
        return flatten
    if not flatten or not gate_level:
        return None
    black_boxes = {
        circuit.name.upper()
        for circuit in layout_netlist.each_circuit()
        if _is_pin_only(circuit)
    }
    keep = [
        circuit.name
        for circuit in reference_netlist.each_circuit()
        if _is_pin_only(circuit) and circuit.name.upper() in black_boxes
    ]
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
