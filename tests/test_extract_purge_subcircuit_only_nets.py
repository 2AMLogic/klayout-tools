"""``_purge_preserving_named_nets`` can keep a net wired only to a device-free
subcircuit (issue #10321).

``Netlist.purge()`` judges a whole subcircuit chain unused when it reaches no
device, and deletes the device-free circuit, its ``SubCircuit`` instance *and*
the pinned, named parent net it was wired to. The default rescue treats a
subcircuit pin as an anchor and so misses such a net -- one step removed from
issue #539's orphan -- which planar extraction and ``klt lvs`` keep. The FinFET
post-route path opts into ``keep_subcircuit_only_nets`` through its
``--def-net-names`` run, where a hard macro placed from an abstract LEF view is
exactly such a device-free cell.
"""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools.extract import _purge_preserving_named_nets


def _netlist_with_a_device_free_macro() -> kdb.Netlist:
    netlist = kdb.Netlist()
    resistor_class = kdb.DeviceClassResistor()
    resistor_class.name = "RES"
    netlist.add(resistor_class)
    macro = kdb.Circuit()
    macro.name = "macro_block"
    netlist.add(macro)
    macro.connect_pin(macro.create_pin("A"), macro.create_net(""))
    top = kdb.Circuit()
    top.name = "TOP"
    netlist.add(top)
    net_in_a = top.create_net("in_a")
    net_in_a.cluster_id = 7
    top.connect_pin(top.create_pin("in_a"), net_in_a)
    top.create_subcircuit(macro, "u_macro").connect_pin(0, net_in_a)
    macro_link = top.create_net("macro_link")
    macro_link.cluster_id = 8
    for instance in ("u_left", "u_right"):
        top.create_subcircuit(macro, instance).connect_pin(0, macro_link)
    top.create_net("floating_internal")
    net_out = top.create_net("out")
    top.connect_pin(top.create_pin("out"), net_out)
    top.create_device(resistor_class, "R1").connect_terminal(0, net_out)
    return netlist


def test_purge_preserving_named_nets_drops_a_subcircuit_only_net_by_default():
    """The default, which planar extraction and ``klt lvs`` keep: the
    device-free circuit goes, and with it the pinned net it was wired to.

    The macro's own net is unnamed, as ``LayoutToNetlist`` leaves it: a
    *named* pinned net on a dropped circuit is rescued with that circuit
    under the issue #539/#563 rule already."""
    netlist = _netlist_with_a_device_free_macro()
    top = netlist.circuit_by_name("TOP")
    assert top.nets_by_name("in_a")[0].subcircuit_pin_count() == 1

    _purge_preserving_named_nets(netlist)

    assert netlist.circuit_by_name("macro_block") is None
    top_after = netlist.circuit_by_name("TOP")
    assert top_after is not None
    assert top_after.pin_count() == 1
    assert {net.name for net in top_after.each_net()} == {"out"}


def test_purge_preserving_named_nets_can_keep_a_net_wired_only_to_a_device_free_cell():
    """The opt-in: the net and its pin come back on the ``cluster_id`` their
    predecessor carried, and the device-free circuit and its instance stay
    purged."""
    netlist = _netlist_with_a_device_free_macro()
    _purge_preserving_named_nets(netlist, keep_subcircuit_only_nets=True)

    assert netlist.circuit_by_name("macro_block") is None
    top_after = netlist.circuit_by_name("TOP")
    assert top_after is not None
    assert [sc.name for sc in top_after.each_subcircuit()] == []
    assert top_after.pin_count() == 2
    in_a = top_after.nets_by_name("in_a")[0]
    assert in_a.pin_count() == 1
    assert in_a.cluster_id == 7
    (macro_link,) = top_after.nets_by_name("macro_link")
    assert macro_link.pin_count() == 0
    assert macro_link.cluster_id == 8
    assert {net.name for net in top_after.each_net()} == {"out", "in_a", "macro_link"}
