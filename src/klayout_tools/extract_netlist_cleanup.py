"""Keep named layout nets connected through KLayout netlist cleanup."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


def _promote_orphan_named_nets(netlist: kdb.Netlist) -> None:
    """Promote to pins the top-circuit named nets ``make_top_level_pins()``
    silently skips (issue #539).

    ``Netlist.make_top_level_pins()``'s docstring says it "will turn all
    named nets of top-level circuits ... into pins", but empirically
    (verified directly against ``klayout.db``, independent of this module)
    it only promotes a named net that already has at least one device
    terminal or subcircuit pin attached -- the same internal "not floating"
    test ``Net.is_floating()``/``purge()`` use. A net that is *only* named
    (e.g. a bond pad, seal ring, or RDL segment carrying a pin-purpose
    label but touching zero recognised devices) is skipped entirely, even
    though it is real, distinct, and correctly labelled.

    Called right after ``netlist.make_top_level_pins()`` and *before* the
    below-top-label/declared-pins demotion passes, so a net this function
    promotes is still subject to exactly the same demotion rules as a
    "normally" promoted one -- no separate code path for orphan nets to
    silently diverge from.
    """
    for circuit in netlist.top_circuits():
        for net in circuit.each_net():
            if not net.name:
                continue
            if net.pin_count() > 0:
                continue
            if net.terminal_count() or net.subcircuit_pin_count():
                continue
            pin = circuit.create_pin(net.name)
            circuit.connect_pin(pin, net)


def _purge_preserving_named_nets(
    netlist: kdb.Netlist, *, keep_subcircuit_only_nets: bool = False
) -> None:
    """Run ``Netlist.purge()`` without discarding named/labelled nets that
    are currently exposed as a pin but have no device terminal and no
    subcircuit pin attached (issue #539).

    ``Netlist.purge()``'s own floating-net definition -- "no device and no
    subcircuit on it" -- does *not* treat a pin connection as exempting a
    net: verified directly against ``klayout.db`` that manually creating
    and connecting a pin to such a net and then calling ``purge()`` still
    removes the net *and* its pin, and (when nothing else keeps the owning
    circuit alive) the circuit itself. A circuit whose nets are only ever
    named/labelled -- zero recognised devices -- would otherwise purge to
    an empty netlist even though its nets are real, distinct, and
    correctly labelled (the bug this issue reports).

    By default, snapshot only pinned floating nets. An unpinned floating
    net has no SPICE representation, so dropping it keeps the in-memory
    netlist consistent with a SPICE round trip (including for `klt lvs`).

    The FinFET ``--def-net-names`` path sets ``keep_subcircuit_only_nets``
    (issue #10321) to also snapshot named nets with subcircuit pins but no
    device terminal. If purge removes the device-free subcircuits, the
    parent net still supplies geometry for SPEF, including for an internal
    macro-to-macro route. Recreate its circuit and net as needed, restoring
    a circuit pin only if the net originally had one.

    A recreated circuit/net also carries its predecessor's
    ``Circuit.cell_index``/``Net.cluster_id`` across the purge. That pair is
    the key ``LayoutToNetlist`` uses to find a net's shapes, so a rescued net
    stays fully queryable -- ``polygons_of_net`` (and therefore
    :func:`_compute_parasitics`, which runs *after* this pass and iterates
    every surviving net) returns its real geometry instead of faulting inside
    KLayout's hierarchical network processor on the default cluster id ``0``.
    Without it, ``klt extract --parasitics`` crashed with an unhandled
    internal ``RuntimeError`` on exactly the device-less labelled layouts this
    function exists to preserve (bond pads, seal rings, RDL segments,
    power-mesh straps -- all plausible parasitic-extraction targets).

    A circuit with genuinely no devices *and* no named/labelled nets finds
    no survivors to snapshot here, so it purges to nothing exactly as
    before -- this function only ever *adds back* named nets ``purge()``
    would otherwise silently drop, never changes behaviour for the
    legitimate "nothing extracted" case.

    **Restore-matching is by ``cluster_id``, not by ``name`` (issue #1540).**
    Two or more distinct, device-free pinned nets on the *same* circuit can
    legitimately share one ``name`` string -- the exact "flat extraction of a
    layout with internally-repeated sub-cells" collision this issue reports
    (e.g. a ring of identical stages, each junction node carrying no device
    of its own). Matching the restore loop's "does this net already exist"
    check by ``name`` (as this function did before #1540) collapses every
    later same-named survivor onto the *first* one restored: the second
    survivor's own ``cluster_id`` is silently discarded, the two distinct
    islands merge into one recreated ``kdb.Net`` object, and one of the two
    real, physically-separate nets vanishes from the response entirely --
    not merely mis-labelled, genuinely gone. Verified directly against
    ``klayout.db`` before this fix: a device-free two-net-one-name fixture
    (mirroring this function's own bond-pad/seal-ring/RDL motivating case)
    extracted only one of the two nets. Matching by ``cluster_id`` instead
    -- unique across every net *object* on a circuit, the same identity
    :func:`_compute_parasitics`'s ``net_id`` and this issue's own
    ``nets[].net_id`` already rely on for this exact "several distinct nets,
    one label" shape (issue #765/#811) -- restores each survivor to its own
    distinct net regardless of how many others share its name.
    """
    import klayout.db as kdb

    survivors: list[tuple[str, int, str, int, bool]] = []
    for circuit in netlist.each_circuit():
        for net in circuit.each_net():
            if not net.name or net.terminal_count():
                continue
            had_pin = net.pin_count() > 0
            has_subcircuit_pins = net.subcircuit_pin_count() > 0
            if (had_pin and not has_subcircuit_pins) or (
                keep_subcircuit_only_nets and has_subcircuit_pins
            ):
                survivors.append(
                    (
                        circuit.name,
                        circuit.cell_index,
                        net.name,
                        net.cluster_id,
                        had_pin,
                    )
                )

    netlist.purge()

    for circuit_name, cell_index, net_name, cluster_id, had_pin in survivors:
        circuit = netlist.circuit_by_name(circuit_name)
        if circuit is None:
            circuit = kdb.Circuit()
            circuit.name = circuit_name
            # Re-link the recreated circuit to the layout cell it was
            # extracted from (issue #563): `LayoutToNetlist`'s shape queries
            # (`polygons_of_net`, used by `_compute_parasitics`) look the
            # net's cluster up in the per-cell cluster store keyed by
            # `Circuit.cell_index`. A bare `kdb.Circuit()` leaves that at its
            # default, so every later shape query against a net it owns would
            # fault inside KLayout's hierarchical network processor.
            circuit.cell_index = cell_index
            netlist.add(circuit)

        # By `cluster_id` when non-zero, by `name` only for the `0` sentinel
        # (issue #1540; the docstring says why a name key collapses distinct
        # same-named survivors). `0` -- what `_compute_parasitics` guards too --
        # is never tied to a real `LayoutToNetlist` cluster: every net of a
        # hand-built `kdb.Netlist`, which all share it, so key on `name` there.
        if cluster_id != 0:
            restored_net = next(
                (n for n in circuit.each_net() if n.cluster_id == cluster_id), None
            )
        else:
            restored_net = next(
                (
                    n
                    for n in circuit.each_net()
                    if n.name == net_name and n.cluster_id == 0
                ),
                None,
            )
        if restored_net is None:
            restored_net = circuit.create_net(net_name)
            # Same rationale as `cell_index` above, for the other half of the
            # (cell, cluster) key: `Net.cluster_id` is what ties a net back to
            # the connectivity cluster `LayoutToNetlist` extracted it from. A
            # freshly created net starts at cluster 0 -- the sentinel KLayout
            # asserts against (`id > 0 was not true in
            # LayoutToNetlist.polygons_of_net`) -- so a rescued net must carry
            # the id its purged predecessor had, or `klt extract --parasitics`
            # crashes on exactly the device-less labelled layouts (bond pads,
            # seal rings, RDL, power straps) issue #539 exists to preserve.
            restored_net.cluster_id = cluster_id

        if had_pin and restored_net.pin_count() == 0:
            pin = circuit.create_pin(net_name)
            circuit.connect_pin(pin, restored_net)
