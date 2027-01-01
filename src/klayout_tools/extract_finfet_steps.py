"""The named steps of a FinFET extraction around KLayout's connectivity call
(issue #12536).

The FinFET extractor used to report everything but ``l2n_extract_netlist`` as
``device_extraction``. On a routed block that left a caller with one name for
an hour of work: nothing said whether device recognition, the device combine,
pin promotion or the netlist cleanup was the part that scaled. Each of those is
a stage of its own here, with its own seconds in ``timing.stages``; what runs
between them (layer derivation, the ``connect`` declarations, DEF net names,
probes) stays in ``device_extraction``.

The three steps after the connectivity call work on a netlist, so each takes
its size before it starts: the devices, nets and subcircuit instances summed
over every circuit, and the number of circuits. Most of such a step is one
native call that holds the interpreter lock, during which nothing in this
process can count, so the numbers are the ones the step started with. They
ride the step's heartbeat, and :data:`counts_observer` hands them to a process
that supervises this one.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import TYPE_CHECKING

from .extract_netlist_cleanup import (
    _promote_orphan_named_nets,
    _purge_preserving_named_nets,
)
from .extract_progress import current_timer

if TYPE_CHECKING:
    import klayout.db as kdb

DEVICE_RECOGNITION = "device_recognition"
DEVICE_COMBINATION = "device_combination"
PIN_PROMOTION = "pin_promotion"
NETLIST_CLEANUP = "netlist_cleanup"

#: Called with ``(step, counts)`` as each counted step starts.
counts_observer: ContextVar[Callable[[str, dict[str, int]], None] | None] = ContextVar(
    "klt_step_counts_observer", default=None
)


def netlist_counts(netlist: kdb.Netlist) -> dict[str, int]:
    """Devices, nets and subcircuit instances over every circuit of
    ``netlist``, and its circuits: one pass, linear in the netlist."""
    counts = {"devices": 0, "nets": 0, "circuits": 0, "subcircuits": 0}
    for circuit in netlist.each_circuit():
        counts["circuits"] += 1
        counts["devices"] += sum(1 for _ in circuit.each_device())
        counts["nets"] += sum(1 for _ in circuit.each_net())
        counts["subcircuits"] += sum(1 for _ in circuit.each_subcircuit())
    return counts


@contextlib.contextmanager
def counted_step(name: str, netlist: kdb.Netlist) -> Iterator[None]:
    """Run the block as stage ``name``, reporting ``netlist``'s size at entry.

    The counts are taken before the stage opens, so its seconds are the
    step's own. A plain block without an active timer: nothing is counted.
    """
    timer = current_timer()
    if timer is None:
        yield
        return
    counts = netlist_counts(netlist)
    with timer.stage(name):
        timer.stage_detail(", ".join(f"{n} {unit}" for unit, n in counts.items()))
        observe = counts_observer.get()
        if observe is not None:
            observe(name, counts)
        try:
            yield
        finally:
            timer.stage_detail(None)


def finish_netlist(
    netlist: kdb.Netlist,
    top_name: str,
    declared_pins: frozenset[str] | None,
    pin_warnings: list[str],
    *,
    keep_subcircuit_only_nets: bool,
) -> None:
    """Combine the devices of the extracted ``netlist``, promote its top-level
    pins and purge it, each as a counted step."""
    from .extract import _apply_declared_pins

    with counted_step(DEVICE_COMBINATION, netlist):
        netlist.combine_devices()
    with counted_step(PIN_PROMOTION, netlist):
        netlist.make_top_level_pins()
        # As the planar path (#539): keep a labelled net with no device terminal.
        _promote_orphan_named_nets(netlist)
        if declared_pins is not None:
            _apply_declared_pins(netlist, top_name, declared_pins, pin_warnings)
    with counted_step(NETLIST_CLEANUP, netlist):
        _purge_preserving_named_nets(
            netlist, keep_subcircuit_only_nets=keep_subcircuit_only_nets
        )
