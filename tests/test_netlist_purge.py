"""Unit tests for ``klayout_tools._netlist_purge`` -- the one whole-netlist
empty-net purge that extraction (``--abstract-cells``, issue #620) and
``klt lvs`` (post-``combine_devices()`` cleanup, issue #500) share.

Both stages used to carry a private copy of the same ten-line traversal --
``extract._purge_truly_floating_nets`` and ``lvs_combine._purge_emptied_nets``
-- identical apart from the order they tested the three counts in, so a
connectivity change could land on one command only (issue #8841). The copies
were folded into one helper imported under both existing names; these tests
pin the shared rule, the netlist-wide scope, and that identity.
"""

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract, lvs, lvs_combine, lvs_gate_level_prune
from klayout_tools._netlist_purge import purge_unconnected_nets

#: Two circuits, so the netlist-wide scope is under test, carrying one net of
#: every shape the rule must tell apart (issue #8841's own evidence): a
#: pin-only net (``A``), device-terminal-only nets (``T1``, ``T2``, ``C1``),
#: a net attached only to a child-instance pin (``SUB_ONLY``), and a net with
#: both a pin and a terminal (``P``). The two deliberately empty nets are
#: added by :func:`_two_circuit_netlist`, one per circuit -- SPICE cannot
#: declare a net nothing refers to.
_SUBCIRCUIT_SPICE = """\
.subckt child P
Rc P c1 1k
.ends
.subckt top A
Rt t1 t2 1k
X1 sub_only child
.ends
"""

#: A device-free child -- the shape a black-box abstraction has by definition
#: (issue #620) -- wired to a parent net by a single subcircuit pin.
_BLACKBOX_SPICE = """\
.subckt blackbox P
.ends
.subckt top
X1 w blackbox
.ends
"""


def _read(path: Path, spice: str) -> kdb.Netlist:
    path.write_text(spice)
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    return netlist


def _two_circuit_netlist(path: Path) -> kdb.Netlist:
    netlist = _read(path, _SUBCIRCUIT_SPICE)
    netlist.circuit_by_name("top").create_net("top_empty")
    netlist.circuit_by_name("child").create_net("child_empty")
    return netlist


def _nets(netlist: kdb.Netlist) -> dict[str, set[str]]:
    """``{circuit: {net name}}``, lower-cased: the SPICE reader upper-cases
    the names it reads while ``create_net`` keeps the one it is given."""
    return {
        circuit.name: {net.expanded_name().lower() for net in circuit.each_net()}
        for circuit in netlist.each_circuit()
    }


_EVERY_NAME = [
    pytest.param(purge_unconnected_nets, id="shared-helper"),
    pytest.param(extract._purge_truly_floating_nets, id="extract"),
    pytest.param(lvs_combine._purge_emptied_nets, id="lvs_combine"),
    pytest.param(lvs._purge_emptied_nets, id="lvs"),
    pytest.param(lvs_gate_level_prune._purge_emptied_nets, id="lvs_gate_level_prune"),
]


@pytest.mark.parametrize("purge", _EVERY_NAME)
def test_purge_removes_only_unattached_nets(tmp_path, purge):
    """The rule: a net goes only when it has no pin, no device terminal *and*
    no subcircuit pin -- on every circuit, so the child's empty net goes too
    -- and every net with any attachment survives."""
    netlist = _two_circuit_netlist(tmp_path / "n.spice")
    assert _nets(netlist) == {
        "TOP": {"a", "t1", "t2", "sub_only", "top_empty"},
        "CHILD": {"p", "c1", "child_empty"},
    }

    purge(netlist)

    assert _nets(netlist) == {
        "TOP": {"a", "t1", "t2", "sub_only"},
        "CHILD": {"p", "c1"},
    }


@pytest.mark.parametrize("purge", _EVERY_NAME)
def test_purge_leaves_everything_but_nets_alone(tmp_path, purge):
    """Narrower than ``Netlist.purge()`` / ``Circuit.purge_nets()`` by
    construction: circuits, subcircuit instances, devices and pins are never
    touched, whatever their own nets look like."""
    netlist = _two_circuit_netlist(tmp_path / "n.spice")
    top = netlist.circuit_by_name("top")
    child = netlist.circuit_by_name("child")
    before = (
        len(list(netlist.each_circuit())),
        len(list(top.each_subcircuit())),
        len(list(top.each_device())),
        len(list(child.each_device())),
        top.pin_count(),
        child.pin_count(),
    )

    purge(netlist)

    assert (
        len(list(netlist.each_circuit())),
        len(list(top.each_subcircuit())),
        len(list(top.each_device())),
        len(list(child.each_device())),
        top.pin_count(),
        child.pin_count(),
    ) == before


@pytest.mark.parametrize("purge", _EVERY_NAME)
def test_purge_keeps_device_free_subcircuit_chain(tmp_path, purge):
    """The property extraction's ``--abstract-cells`` path relies on: a
    device-free child wired to the parent by one subcircuit pin keeps its
    circuit, its instance and the parent net it is wired to. KLayout's own
    ``Netlist.purge()`` judges such a chain unused -- nothing in it reaches a
    real device -- and deletes all three."""
    netlist = _read(tmp_path / "n.spice", _BLACKBOX_SPICE)
    top = netlist.circuit_by_name("top")
    top.create_net("top_empty")

    purge(netlist)

    assert netlist.circuit_by_name("blackbox") is not None
    assert [subcircuit.name for subcircuit in top.each_subcircuit()] == ["1"]
    assert _nets(netlist) == {"TOP": {"w"}, "BLACKBOX": {"p"}}


def test_purge_is_idempotent(tmp_path):
    netlist = _two_circuit_netlist(tmp_path / "n.spice")
    purge_unconnected_nets(netlist)
    once = _nets(netlist)

    purge_unconnected_nets(netlist)

    assert _nets(netlist) == once


def test_both_stages_share_one_purge():
    """The point of issue #8841: both stages -- and every module that imports
    the LVS stage's name -- resolve to the *same* function object, so the
    traversal cannot be edited on one side only."""
    assert extract._purge_truly_floating_nets is purge_unconnected_nets
    assert lvs_combine._purge_emptied_nets is purge_unconnected_nets
    assert lvs._purge_emptied_nets is purge_unconnected_nets
    assert lvs_gate_level_prune._purge_emptied_nets is purge_unconnected_nets
