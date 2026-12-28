"""Resolving the nets a ``hints.same_nets`` pair names (issue #5322).

A GDS-start request compares the netlist inline extraction produced, where
a net no drawn label reached has no name: KLayout displays it as
``$<cluster id>`` and ``Circuit.net_by_name`` cannot find it, so a pair
naming such a net used to fail with ``layout net '$17' not found`` before
the comparer ran. The layout lookup now binds such a net by its expanded
name, after the stored-name lookup. Lives apart from ``test_lvs.py`` to
respect the file-size ratchet; the GDS-to-verdict regressions are in
``test_lvs_regular_array.py``.
"""

from __future__ import annotations

import re

import klayout.db as kdb
import pytest

from klayout_tools import lvs, lvs_same_nets
from klayout_tools.lvs import LvsError


def _unnamed_hint_circuits(cluster_ids=(17,), literal_dollar_name=False):
    """``(layout circuit, reference circuit, owning netlists)`` for the
    unnamed-net lookup tests. The netlists are returned because a
    ``kdb.Netlist`` destroys its circuits when it is collected, so a test
    keeps the whole tuple alive for as long as it inspects the circuits.

    The shape cannot be written as SPICE: ``NetlistSpiceReader`` reads a
    ``$1`` node as a net *literally named* ``$1`` (cluster ID 0), which the
    stored-name lookup already finds. Inline extraction instead leaves a net
    no drawn label reached with no name at all, so these circuits are built
    through the API the same way.

    The layout circuit carries one unnamed net per ``cluster_ids`` entry --
    an unnamed net's ``expanded_name()`` is ``"$<cluster id>"`` -- plus one
    left at cluster ID 0, and optionally a net literally named ``"$17"``.
    The reference circuit carries ``MID`` and one unnamed net (cluster ID
    5)."""
    netlist = kdb.Netlist()
    layout = kdb.Circuit()
    layout.name = "CELL"
    netlist.add(layout)
    for cluster_id in cluster_ids:
        net = layout.create_net()
        net.cluster_id = cluster_id
    layout.create_net()
    if literal_dollar_name:
        layout.create_net("$17")

    reference_netlist = kdb.Netlist()
    reference = kdb.Circuit()
    reference.name = "CELL"
    reference_netlist.add(reference)
    reference.create_net("MID")
    reference_unnamed = reference.create_net()
    reference_unnamed.cluster_id = 5
    return layout, reference, (netlist, reference_netlist)


def _apply_same_nets_hints(monkeypatch, circuits, pairs):
    """Run :func:`lvs._apply_hints` on a fresh ``NetlistComparer`` over
    ``circuits`` (:func:`_unnamed_hint_circuits`) and return ``(declared
    pairs, equivalent_pins_applied, recorded same_nets calls)``.

    Each call is recorded, as it is made, as ``(layout net name, layout
    net cluster ID, reference net name, must_match)`` -- an unnamed net is
    identified by its empty name and cluster ID, and reading those off the
    ``kdb.Net`` later would read a stale handle."""
    layout_circuit, reference_circuit, _netlists = circuits
    calls = []
    real_same_nets = kdb.NetlistComparer.same_nets

    def _record(self, circuit_a, circuit_b, net_a, net_b, must_match):
        calls.append((net_a.name, net_a.cluster_id, net_b.name, must_match))
        return real_same_nets(self, circuit_a, circuit_b, net_a, net_b, must_match)

    monkeypatch.setattr(kdb.NetlistComparer, "same_nets", _record)
    declared, equivalent_pins_applied = lvs._apply_hints(
        kdb.NetlistComparer(),
        {"same_nets": pairs},
        layout_circuit,
        reference_circuit,
    )
    return declared, equivalent_pins_applied, calls


def test_same_nets_hint_resolves_an_unnamed_layout_net_by_expanded_name(monkeypatch):
    """``Circuit.net_by_name("$17")`` misses a net whose ``Net.expanded_name()``
    is ``$17``; the hint now binds that net, as the hard assertion it always
    was, and is declared under the expanded name the report uses for it."""
    circuits = _unnamed_hint_circuits()

    declared, equivalent_pins_applied, calls = _apply_same_nets_hints(
        monkeypatch, circuits, [["$17", "MID"]]
    )

    assert declared == [("$17", "MID")]
    assert equivalent_pins_applied == {}
    assert calls == [("", 17, "MID", True)]


def test_same_nets_hint_literal_dollar_name_wins_over_an_unnamed_net(monkeypatch):
    """A net literally named ``$17`` and an unnamed net that merely *displays*
    as ``$17`` share an expanded name. The stored name wins, and the
    collision is not treated as an ambiguity."""
    circuits = _unnamed_hint_circuits(literal_dollar_name=True)

    declared, _, calls = _apply_same_nets_hints(monkeypatch, circuits, [["$17", "MID"]])

    assert declared == [("$17", "MID")]
    assert calls == [("$17", 0, "MID", True)]


@pytest.mark.parametrize("layout_name", ["$999", "$0"])
def test_same_nets_hint_unknown_dollar_id_raises(monkeypatch, layout_name):
    """A dollar-prefixed name no unnamed net displays as is the usual
    application error. ``$0`` is one of them: a cluster ID of 0 is KLayout's
    "no cluster" spelling and identifies nothing, so such a net is never
    resolved."""
    circuits = _unnamed_hint_circuits()

    with pytest.raises(
        LvsError, match=re.escape(f"layout net '{layout_name}' not found")
    ):
        _apply_same_nets_hints(monkeypatch, circuits, [[layout_name, "MID"]])


def test_same_nets_hint_ambiguous_expanded_name_raises(monkeypatch):
    """Two unnamed nets displaying as the same ``$17`` (possible in a netlist
    built through the API) name no single net: the request is refused as
    ambiguous, with a message distinct from "not found"."""
    circuits = _unnamed_hint_circuits(cluster_ids=(17, 17))

    with pytest.raises(LvsError, match=r"layout net '\$17' is ambiguous: 2 unnamed"):
        _apply_same_nets_hints(monkeypatch, circuits, [["$17", "MID"]])


@pytest.mark.parametrize("reference_name", ["NOPE", "$5"])
def test_same_nets_hint_unnamed_layout_net_keeps_the_reference_lookup_exact(
    monkeypatch, reference_name
):
    """Resolving the layout side loosens nothing on the reference side: a
    reference net is still found by stored name only, so an unnamed
    reference net (``$5``) is "not found" exactly like a typo."""
    circuits = _unnamed_hint_circuits()

    with pytest.raises(
        LvsError, match=re.escape(f"reference net '{reference_name}' not found")
    ):
        _apply_same_nets_hints(monkeypatch, circuits, [["$17", reference_name]])


def test_same_nets_hint_unnamed_net_index_is_built_once_and_only_when_needed(
    monkeypatch,
):
    """The GF180 macro supplies 1,863 pairs (issue #5322), so the unnamed-net
    index is built on the first dollar-prefixed miss and reused by every
    later pair; a request whose pairs all resolve by stored name never builds
    it."""
    real_index = lvs_same_nets._unnamed_nets_by_expanded_name
    builds = []

    def _counting(circuit):
        builds.append(circuit.name)
        return real_index(circuit)

    monkeypatch.setattr(lvs_same_nets, "_unnamed_nets_by_expanded_name", _counting)

    circuits = _unnamed_hint_circuits(cluster_ids=(17, 18))
    declared, _, _ = _apply_same_nets_hints(
        monkeypatch, circuits, [["$17", "MID"], ["$18", "MID"], ["$17", "MID"]]
    )
    assert declared == [("$17", "MID"), ("$18", "MID"), ("$17", "MID")]
    assert builds == ["CELL"]

    circuits = _unnamed_hint_circuits(literal_dollar_name=True)
    _apply_same_nets_hints(monkeypatch, circuits, [["$17", "MID"]])
    assert builds == ["CELL"]
