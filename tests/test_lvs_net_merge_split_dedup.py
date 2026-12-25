"""One ``net.split``/``net.merged`` entry per distinct net (issue #10817).

``_classify_net_mismatches`` labels a one-sided leftover net beside a
renamed pairing. This file pins that the label is reported once per net
however often the comparer's event stream repeats it, that two nets sharing
a name -- what a flatten produces for every copy of a cell's internal nets
-- stay two entries, and that the label is worded as a classification of an
unmatched object. The fixture style follows ``tests/test_lvs.py`` without
growing that ratcheted file.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.lvs_fake_nets import FakeConnectedNet as _FakeConnectedNet
from helpers.lvs_fake_nets import FakeNamed as _FakeNamed
from helpers.lvs_fake_nets import wire_together as _wire_together
from klayout_tools import lvs
from klayout_tools.lvs_mismatch import _classify_net_mismatches, _make_compare_logger

_RENAMED = ((1, "B_X"), (1, "B_Y"))


@pytest.mark.parametrize(
    ("side", "category"),
    [("layout", lvs.CATEGORY_NET_SPLIT), ("reference", lvs.CATEGORY_NET_MERGED)],
)
def test_repeated_events_for_one_net_give_one_entry(side, category):
    """A net the comparer reports twice counts once: identity is the net's
    compare scope and its circuit-local attachments."""
    leftover = _FakeConnectedNet("A_DANGLE")
    renamed_layout, renamed_reference = (
        _FakeConnectedNet("B_X"),
        _FakeConnectedNet("B_Y"),
    )
    if side == "layout":
        _wire_together(leftover, renamed_layout)
        _wire_together(renamed_reference, _FakeConnectedNet("B_TAIL"))
        leftover_event, leftover_key = (leftover, None), ((1, "A_DANGLE"), None)
    else:
        _wire_together(renamed_layout, _FakeConnectedNet("B_TAIL"))
        _wire_together(leftover, renamed_reference)
        leftover_event, leftover_key = (None, leftover), (None, (1, "A_DANGLE"))
    entries = _classify_net_mismatches(
        [leftover_event, leftover_event, (renamed_layout, renamed_reference)],
        event_keys=[leftover_key, leftover_key, _RENAMED],
    )

    assert [e["category"] for e in entries] == [category]
    assert "not proof" in entries[0]["description"]


def test_terminal_less_net_is_identified_by_the_object():
    """A stand-in with no attachment list to read is told apart by the
    object itself: the same one twice is one entry, two of the same name are
    two."""
    net, other = _FakeNamed("A"), _FakeNamed("A")
    renamed = (_FakeNamed("X"), _FakeNamed("Y"))

    events = _classify_net_mismatches([(net, None), (net, None), renamed])
    assert [e["category"] for e in events] == [lvs.CATEGORY_NET_SPLIT]

    events = _classify_net_mismatches([(net, None), (other, None), renamed])
    assert [e["category"] for e in events] == [lvs.CATEGORY_NET_SPLIT] * 2


def test_same_named_distinct_nets_keep_one_net_split_each():
    """Two nets of one circuit that share a name are two nets, whatever the
    name says: they have different circuit-local attachments."""
    first, second = _FakeConnectedNet("N1"), _FakeConnectedNet("N1")
    renamed_layout, renamed_reference = (
        _FakeConnectedNet("B_X"),
        _FakeConnectedNet("B_Y"),
    )
    _wire_together(first, second, renamed_layout)
    _wire_together(renamed_reference, _FakeConnectedNet("B_TAIL"))
    leftover_key = ((1, "N1"), None)

    entries = _classify_net_mismatches(
        [(first, None), (second, None), (renamed_layout, renamed_reference)],
        event_keys=[leftover_key, leftover_key, _RENAMED],
    )

    assert [e["category"] for e in entries] == [lvs.CATEGORY_NET_SPLIT] * 2
    assert [e["net"]["layout_structural_id"] for e in entries] == [
        "D_N1_N1_B_X.t0",
        "D_N1_N1_B_X.t1",
    ]


def test_real_comparer_reports_each_same_named_net_once(tmp_path):
    """Against the real comparer: the layout holds two nets named ``X1``
    (``X2`` is renamed after the SPICE read), each unmatched beside the
    renamed ``MID_L`` <-> ``MID`` pairing. The comparer reports each once,
    and both keep an entry -- a repeated name in a real report is many nets,
    not a duplicated event."""
    layout_path = tmp_path / "layout.spice"
    layout_path.write_text(
        ".subckt chip IN OUT\nR1 IN MID_L 1k\nR2 MID_L OUT 2k\n"
        "D0 X1 MID_L diode\nD1 X2 MID_L diode\n.ends\n"
    )
    reference_path = tmp_path / "ref.spice"
    reference_path.write_text(
        ".subckt chip IN OUT\nR1 IN MID 1k\nR2 MID OUT 2k\n.ends\n"
    )
    layout, reference = kdb.Netlist(), kdb.Netlist()
    layout.read(str(layout_path), kdb.NetlistSpiceReader())
    reference.read(str(reference_path), kdb.NetlistSpiceReader())
    layout.top_circuit().net_by_name("X2").name = "X1"
    logger = _make_compare_logger(layout.top_circuit(), reference.top_circuit())
    comparer = kdb.NetlistComparer(logger)
    comparer.same_circuits(layout.top_circuit(), reference.top_circuit())
    assert not comparer.compare(layout, reference, logger)
    assert len([1 for _a, b in logger.net_mismatches if b is None]) == 2

    entries = _classify_net_mismatches(
        logger.net_mismatches,
        event_keys=logger.net_mismatch_keys,
        net_ids=logger.net_ids,
    )

    split = [e for e in entries if e["category"] == lvs.CATEGORY_NET_SPLIT]
    assert [e["net"]["layout"] for e in split] == ["X1", "X1"]
    assert len({e["net"]["layout_structural_id"] for e in split}) == 2


@pytest.mark.parametrize("side", ["layout", "reference"])
@pytest.mark.parametrize("same_name", [False, True])
def test_real_nets_with_colliding_attachment_strings(tmp_path, side, same_name):
    """SPICE R1 and C1 share the reported device name and terminal names."""
    smaller = tmp_path / "smaller.spice"
    smaller.write_text(
        ".subckt TOP IN OUT P1 P2\nR2 IN MID_L 1k\nR3 MID_L OUT 2k\n.ends\n"
    )
    larger = tmp_path / "larger.spice"
    larger.write_text(
        ".subckt TOP IN OUT P1 P2\nR2 IN MID 1k\nR3 MID OUT 2k\n"
        "R1 P1 MID 5k\nC1 P2 MID 1p\n.ends\n"
    )
    layout, reference = kdb.Netlist(), kdb.Netlist()
    paths = (larger, smaller) if side == "layout" else (smaller, larger)
    for netlist, path in zip((layout, reference), paths, strict=True):
        netlist.read(str(path), kdb.NetlistSpiceReader())
    larger_netlist = layout if side == "layout" else reference
    if same_name:
        larger_netlist.top_circuit().net_by_name("P2").name = "P1"
    logger = _make_compare_logger(layout.top_circuit(), reference.top_circuit())
    comparer = kdb.NetlistComparer(logger)
    comparer.same_circuits(layout.top_circuit(), reference.top_circuit())
    assert not comparer.compare(layout, reference, logger)
    entries = _classify_net_mismatches(
        logger.net_mismatches,
        event_keys=logger.net_mismatch_keys,
        net_ids=logger.net_ids,
    )
    category = lvs.CATEGORY_NET_SPLIT if side == "layout" else lvs.CATEGORY_NET_MERGED
    nets = [e["net"] for e in entries if e["category"] == category]
    assert sorted(n[side] for n in nets) == (
        ["P1", "P1"] if same_name else ["P1", "P2"]
    )
    assert [n[f"{side}_structural_id"] for n in nets] == ["1.a", "1.a"]


def test_separate_wrappers_of_one_real_net_deduplicate(tmp_path):
    from klayout_tools.lvs_net_identity import distinct_net_events

    path = tmp_path / "net.spice"
    path.write_text(".subckt TOP A B\nR1 A B 1k\n.ends\n")
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    circuit = netlist.top_circuit()
    first, second = circuit.net_by_name("A"), circuit.net_by_name("A")
    assert first is not second
    key = ((1, "A"), None)
    events = [(first, key), (second, key)]
    assert distinct_net_events(events) == [events[0]]


def test_same_named_internal_nets_with_colliding_device_names(tmp_path):
    from klayout_tools.lvs_net_identity import distinct_net_events

    path = tmp_path / "net.spice"
    path.write_text(".subckt TOP A B\nR1 X1 A 1k\nC1 X2 B 1p\n.ends\n")
    netlist = kdb.Netlist()
    netlist.read(str(path), kdb.NetlistSpiceReader())
    circuit = netlist.top_circuit()
    first, second = circuit.net_by_name("X1"), circuit.net_by_name("X2")
    second.name = "X1"
    key = ((1, "X1"), None)
    events = [(first, key), (second, key), (first, key)]
    assert distinct_net_events(events) == events[:2]
