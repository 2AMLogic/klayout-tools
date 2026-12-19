"""The one whole-netlist empty-net purge that extraction and ``klt lvs`` share.

Extraction -- its ``--abstract-cells`` path (issue #620) -- and ``klt lvs``
-- the cleanup after ``combine_devices()`` folds matched device groups
(issue #500), and after its short-net drops and gate-level prunes -- each
carried a private copy of the same traversal, ``extract.py``'s
``_purge_truly_floating_nets`` and ``lvs_combine.py``'s
``_purge_emptied_nets``, identical but for the order they tested the three
counts in (issue #8841). Both now import :func:`purge_unconnected_nets`
under those existing names. Each call site keeps the reason *that stage*
purges; this module is only the rule they share.

**The rule is deliberately narrow.** A net goes only when it has no pin, no
device terminal and no subcircuit pin *at the same time*. Nothing else is
ever removed -- not a circuit, not a ``SubCircuit`` instance, not a net with
any attachment, however little that attachment leads to. That is what makes
it safe for both callers where KLayout's own purges are not:
``Netlist.purge()`` judges an entire subcircuit chain unused, and deletes
the circuit, the instance and the parent net it was wired to, whenever the
chain is not transitively connected to a real device -- which is always the
case for a black box, device-free by definition. ``Circuit.purge_nets()``
would drop a genuinely-unused top-level pin's net, silently changing
``counts.pins.*`` and removing a pin the comparer must still see.

:mod:`klayout_tools.extract_hierarchy`'s ``_wire_parent`` keeps its own
net-local copy of the three-count test on purpose: it visits only the nets
a device move touched, on the one circuit it rewires, never the whole
netlist.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


def purge_unconnected_nets(netlist: kdb.Netlist) -> None:
    """Remove every net, on every circuit, that has **no** pin, **no** device
    terminal, and **no** subcircuit pin -- and nothing else.

    The three counts are judged per net, on that net's own circuit: a net
    wired to a child instance's pin, to a device terminal, or to a pin --
    including a top-level pin nothing else uses -- survives, whatever that
    attachment leads to. No circuit and no ``SubCircuit`` instance is ever
    removed.

    Applied across the whole netlist rather than the selected top only, so
    interior nodes emptied in subcircuits below it are cleaned up too.
    """
    for circuit in netlist.each_circuit():
        unconnected = [
            net
            for net in circuit.each_net()
            if net.pin_count() == 0
            and net.terminal_count() == 0
            and net.subcircuit_pin_count() == 0
        ]
        for net in unconnected:
            circuit.remove_net(net)
