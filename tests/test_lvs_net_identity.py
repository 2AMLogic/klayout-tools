"""Per-report stable net ids on ``klt lvs`` mismatches and correspondence.

Issue #5833: anonymous net names restart per circuit, so thousands of
*distinct* layout nets render under one display string (``\\$0``) in a
hierarchical report, and a consumer holding only the committed report
cannot tell how many distinct nets a ``net.split``/``net.unmatched`` list
actually accuses. Every ``mismatches[].net`` and ``net_correspondence[]``
entry now carries ``layout_id``/``reference_id`` -- 0-based ordinals,
unique per side within one report, assigned from the compare logger's
per-circuit ``begin_circuit`` enumeration (``lvs_net_identity``).

These tests pin the ids' own contract: distinct ids under a shared display
name, the join into ``net_correspondence``, the null-on-absent-side
convention, the unchanged surrounding fields, and run-to-run determinism.
The fixture style follows ``tests/test_lvs.py`` (read-only SPICE decks,
no KLayout GUI) without growing that ratcheted file.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_net_identity import (
    lookup,
    name_key,
    new_registry,
    pair,
    record_circuit_nets,
)
from klayout_tools.lvs_supply import supply_fragmentation_findings

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Two leaf circuits (distinct names, so the comparer visits two scopes)
#: whose internal anonymous node is spelled ``\\$0`` in each leaf -- the
#: committed-report shape from the issue: two distinct layout nets, both
#: displaying ``\\$0``, each one-sided-unmatched in its own circuit pair.
_HIERARCHICAL_LAYOUT_SPICE = """
.subckt LEAF1 A B
R0 A \\$0 1k
R1 \\$0 B 1k
.ends
.subckt LEAF2 A B
R0 A \\$0 1k
R1 \\$0 B 1k
.ends
.subckt TOP IN OUT
X1 IN N1 LEAF1
X2 N1 OUT LEAF2
.ends
"""

#: Same hierarchy, but each leaf connects straight through -- no internal
#: node at all -- so each layout ``\\$0`` has no reference counterpart.
_HIERARCHICAL_REFERENCE_SPICE = """
.subckt LEAF1 A B
R0 A B 2k
.ends
.subckt LEAF2 A B
R0 A B 2k
.ends
.subckt TOP IN OUT
X1 IN N1 LEAF1
X2 N1 OUT LEAF2
.ends
"""

#: The ambiguous-pairing negative control's block D (issue #1533's
#: fixture): an ambiguously-resolvable pairing the comparer resolves into
#: both a ``topology`` warning *and* a ``net_correspondence`` entry -- so
#: every mismatch entry's ids have a correspondence row to join to.
_JOIN_LAYOUT_SPICE = """
.subckt chip D_VDD
R1 D_VDD $1 1k
R2 D_VDD $2 1k
.ends
"""

_JOIN_REFERENCE_SPICE = """
.subckt chip D_VDD
R1 D_VDD D_P1 1k
R2 D_VDD D_P2 1k
.ends
"""


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _request(tmp_path: Path, layout: str, reference: str, **extra) -> str:
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "layout": {
                    "netlist": _write(tmp_path / "layout.spice", layout),
                    "top": _top_of(layout),
                },
                "reference": {
                    "netlist": _write(tmp_path / "ref.spice", reference),
                    "top": _top_of(reference),
                },
                **extra,
            }
        )
    )
    return str(path)


def _top_of(spice: str) -> str:
    """The last ``.subckt`` name in a deck -- the compare's top circuit."""
    return [line.split()[1] for line in spice.splitlines() if ".subckt" in line][-1]


def _net_entries(report: dict) -> list[dict]:
    return [m["net"] for m in report["mismatches"] if m["net"] is not None]


def test_distinct_ids_under_shared_display_name(tmp_path):
    """The issue's headline case: two distinct layout nets that both render
    as ``\\$0`` (one per leaf circuit) get distinct, non-null
    ``layout_id``s -- the report alone can now count the nets it accuses."""
    report = run_lvs(
        _request(tmp_path, _HIERARCHICAL_LAYOUT_SPICE, _HIERARCHICAL_REFERENCE_SPICE)
    )

    zeros = [n for n in _net_entries(report) if n["layout"] == "\\$0"]
    assert len(zeros) == 2, "the fixture must name \\$0 from both leaf scopes"
    ids = [n["layout_id"] for n in zeros]
    assert all(isinstance(n, int) for n in ids)
    assert len(set(ids)) == 2, "same display string, different nets: distinct ids"
    assert all(n["reference"] is None and n["reference_id"] is None for n in zeros)


def test_ids_unique_per_side_across_the_report(tmp_path):
    """Ids are a per-report, per-side identity: every net id a report emits
    on one side is distinct, even though the *display names* repeat across
    circuits (both leaves name their nets ``A``/``B``/``\\$0``)."""
    report = run_lvs(
        _request(tmp_path, _HIERARCHICAL_LAYOUT_SPICE, _HIERARCHICAL_REFERENCE_SPICE)
    )

    nets = _net_entries(report)
    layout_ids = [n["layout_id"] for n in nets if n["layout_id"] is not None]
    reference_ids = [n["reference_id"] for n in nets if n["reference_id"] is not None]
    assert len(set(layout_ids)) == len(layout_ids)
    assert len(set(reference_ids)) == len(reference_ids)


def test_ids_deterministic_across_runs(tmp_path):
    """Same inputs, same ids -- the same repeated-runs-diff-clean guarantee
    ``mismatches[]`` and ``net_correspondence[]`` already make."""
    request = _request(
        tmp_path, _HIERARCHICAL_LAYOUT_SPICE, _HIERARCHICAL_REFERENCE_SPICE
    )
    first = run_lvs(request)
    second = run_lvs(request)

    assert _net_entries(first) == _net_entries(second)
    assert first["net_correspondence"] == second["net_correspondence"]


def test_ids_join_to_net_correspondence(tmp_path):
    """Every ``mismatches[].net`` id joins to the matching
    ``net_correspondence[]`` entry where one exists: the ambiguous pairing
    the comparer resolved appears in *both* arrays, and the ids -- not just
    the display names -- identify it as the same net."""
    report = run_lvs(_request(tmp_path, _JOIN_LAYOUT_SPICE, _JOIN_REFERENCE_SPICE))

    correspondence = report["net_correspondence"]
    assert correspondence, "the fixture must leave matched nets to join against"
    for entry in correspondence:
        assert set(entry) == {
            "layout",
            "layout_id",
            "layout_structural_id",
            "layout_circuit",
            "layout_anchor",
            "reference",
            "reference_id",
            "reference_structural_id",
            "reference_circuit",
            "reference_anchor",
            "pin",
        }
        # Issue #9342: every klayout-engine row carries the attachment-list
        # identity per side, null only where that side's net has no terminal.
        for side in ("layout", "reference"):
            assert isinstance(entry[f"{side}_structural_id"], str), entry
    layout_ids = [e["layout_id"] for e in correspondence]
    reference_ids = [e["reference_id"] for e in correspondence]
    assert len(set(layout_ids)) == len(layout_ids) == len(correspondence)
    assert len(set(reference_ids)) == len(reference_ids) == len(correspondence)

    joined = 0
    for entry in correspondence:
        by_layout_id = [
            m["net"]
            for m in report["mismatches"]
            if m["net"] is not None
            and m["net"]["layout"] == entry["layout"]
            and m["net"]["layout_id"] == entry["layout_id"]
        ]
        if not by_layout_id:
            continue  # a cleanly matched net has no mismatch entry to join
        joined += 1
        assert all(
            (n["reference"], n["reference_id"])
            == (entry["reference"], entry["reference_id"])
            for n in by_layout_id
        ), "a paired net's mismatch entry joins the same correspondence row"
    assert joined >= 2, (
        "the fixture's ambiguously-paired nets must appear in both arrays"
    )


def test_null_id_on_absent_side_and_key_set_unchanged(tmp_path):
    """One-sided findings carry the id keys with ``null`` on the absent
    side (never omitted), and every pre-existing field is byte-unchanged:
    the entry key set stays the documented eleven, and the ``net`` object
    gains exactly the id keys around the untouched name strings."""
    report = run_lvs(
        _request(tmp_path, _HIERARCHICAL_LAYOUT_SPICE, _HIERARCHICAL_REFERENCE_SPICE)
    )

    entry_keys = {
        "category",
        "severity",
        "description",
        "side",
        "net",
        "device",
        "property",
        "details",
        "circuit",
        "instance",
        "subcircuit",
    }
    for mismatch in report["mismatches"]:
        assert set(mismatch) == entry_keys
    for net in _net_entries(report):
        assert set(net) == {
            "layout",
            "layout_id",
            "layout_structural_id",
            "layout_circuit",
            "layout_anchor",
            "reference",
            "reference_id",
            "reference_structural_id",
            "reference_circuit",
            "reference_anchor",
        }

    layout_side = next(n for n in _net_entries(report) if n["layout"] == "\\$0")
    assert isinstance(layout_side["layout_id"], int)
    assert layout_side["reference"] is None
    assert layout_side["reference_id"] is None
    assert layout_side["reference_structural_id"] is None
    # The layout net of a one-sided finding still names its own terminals.
    assert isinstance(layout_side["layout_structural_id"], str)

    reference_side = next(n for n in _net_entries(report) if n["reference"] is not None)
    assert isinstance(reference_side["reference_id"], int)
    assert reference_side["layout"] is None
    assert reference_side["layout_id"] is None
    assert reference_side["layout_structural_id"] is None


def test_supply_fragmented_names_a_group_so_ids_stay_null():
    """A ``net.supply_fragmented`` entry names a supply *group* (its
    ``details.fragment_count`` nets), not one net -- so its ``net`` object
    carries the keys with ``null`` ids, keeping the every-entry-carries-the
    -keys convention intact for consumers."""

    class _FragmentNet:
        def __init__(self, name: str) -> None:
            self.name = name
            self.cluster_id = 0

    class _Circuit:
        name = "supply_tile"

        def each_net(self):
            return iter([_FragmentNet("VDD"), _FragmentNet("VDD")])

        def each_subcircuit(self):
            return iter([])

    (finding,) = supply_fragmentation_findings(_Circuit(), ["VDD"])
    assert finding["net"] == {
        "layout": "VDD",
        "layout_id": None,
        "layout_structural_id": None,
        "layout_circuit": None,
        "layout_anchor": None,
        "reference": None,
        "reference_id": None,
        "reference_structural_id": None,
        "reference_circuit": None,
        "reference_anchor": None,
    }


# --------------------------------------------------------------------------- #
# Attachment-list identity on pair-shaped rows (issue #9342)
# --------------------------------------------------------------------------- #


class _NamedOnly:
    """A stand-in net exposing just ``expanded_name()`` -- the least any
    logger double in this module's tests implements."""

    def __init__(self, name: str) -> None:
        self._name = name

    def expanded_name(self) -> str:
        return self._name


def _sibling_netlist() -> tuple[kdb.Netlist, tuple[kdb.Net, ...]]:
    """``TOP`` holding the #9342 collision: two distinct nets both named
    ``q|y``, each the drain of its own device, plus the anonymous ``\\$1``
    gate net both devices share. Returns the netlist and ``(y0, y1, gate)``.
    """
    netlist = kdb.Netlist()
    fet = kdb.DeviceClassMOS4Transistor()
    fet.name = "FET"
    netlist.add(fet)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    circuit = netlist.circuit_by_name("TOP")
    y0, y1, gate = (circuit.create_net(name) for name in ("q|y", "q|y", "$1"))
    for index, drain in enumerate((y0, y1)):
        device = circuit.create_device(fet)
        device.name = f"${2 * index + 1}"
        device.connect_terminal(2, drain)
        device.connect_terminal(1, gate)
    return netlist, (y0, y1, gate)


def test_same_named_nets_in_one_circuit_get_distinct_structural_ids():
    """The gap #9342 closes: ``record_circuit_nets`` keys the ordinal ids on
    ``(side, scope, expanded_name)``, so two nets named ``q|y`` in one
    circuit collapse onto the first id -- while the attachment-list identity
    reads each net's own terminals and tells them apart."""
    netlist, (y0, y1, gate) = _sibling_netlist()
    registry, counters = new_registry()
    circuit = netlist.circuit_by_name("TOP")
    record_circuit_nets(registry, counters, "layout", 1, circuit)
    collapsed = (
        lookup(registry, "layout", name_key(1, y0)),
        lookup(registry, "layout", name_key(1, y1)),
    )
    assert collapsed[0] == collapsed[1], "the ordinal id cannot tell them apart"

    rows = [pair(registry, net, None, (name_key(1, net), None)) for net in (y0, y1)]
    assert [row["layout_structural_id"] for row in rows] == ["$1.d", "$3.d"]
    assert [row["layout_id"] for row in rows] == list(collapsed)
    assert all(row["reference_structural_id"] is None for row in rows)
    gate_row = pair(registry, gate, None, (name_key(1, gate), None))
    assert gate_row["layout_structural_id"] == "$1.g,$3.g"


def test_structural_ids_survive_anonymous_net_renumbering():
    """``\\$N`` names are KLayout's per-extraction numbering. Renaming one
    changes nothing about which terminals the net has, so the structural id
    is the same before and after -- unlike the name-keyed ordinal id, which
    the registry no longer finds under the new spelling."""
    netlist, (y0, y1, gate) = _sibling_netlist()
    registry, counters = new_registry()
    circuit = netlist.circuit_by_name("TOP")
    record_circuit_nets(registry, counters, "layout", 1, circuit)
    before = pair(registry, gate, None, (name_key(1, gate), None))

    gate.name = "$9"
    after = pair(registry, gate, None, (name_key(1, gate), None))

    assert before["layout_structural_id"] == after["layout_structural_id"]
    assert after["layout_id"] is None, "the ordinal was keyed on the old name"
    for net in (y0, y1):
        net.name = f"OUT{net.expanded_name()}"
    renamed = [pair(registry, net, None, (None, None)) for net in (y0, y1)]
    assert [row["layout_structural_id"] for row in renamed] == ["$1.d", "$3.d"]


def test_structural_ids_follow_the_nets_own_terminals_in_sorted_order():
    """One attachment per ``<device>.<terminal>`` pair, terminal names
    lower-cased and the list sorted -- the same derivation ``klt extract``'s
    ``nets[].structural_id`` wraps as ``\\$anon<...>`` (#5735)."""
    netlist, (y0, _, gate) = _sibling_netlist()
    circuit = netlist.circuit_by_name("TOP")
    # ``kdb`` hands out a fresh wrapper per enumeration, so the device is
    # found by name and the nets re-read off it rather than compared with
    # ``is`` -- the same reason the extract rename pass keys its targets on
    # the wrappers of its own single walk (``extract_net_renames``).
    (device,) = [d for d in circuit.each_device() if d.name == "$1"]
    y0, gate = device.net_for_terminal("D"), device.net_for_terminal("G")
    device.connect_terminal(0, y0)  # the same net on S and D of one device
    device.connect_terminal(3, gate)  # and the gate net gains a bulk terminal
    row = pair(None, y0, gate, (None, None))
    assert row["layout_structural_id"] == "$1.d,$1.s"
    assert row["reference_structural_id"] == "$1.b,$1.g,$3.g"


def test_structural_ids_are_null_without_a_net_a_terminal_or_an_each_terminal():
    """Null, never omitted, on the sides that have nothing to derive from:
    a missing net, a net with no device terminal, and a stand-in object."""
    netlist, _ = _sibling_netlist()
    floating = netlist.circuit_by_name("TOP").create_net("FLOATING")
    assert pair(None, None, floating, (None, None)) == {
        "layout": None,
        "layout_id": None,
        "layout_structural_id": None,
        "layout_circuit": None,
        "layout_anchor": None,
        "reference": "FLOATING",
        "reference_id": None,
        "reference_structural_id": None,
        "reference_circuit": None,
        "reference_anchor": None,
    }
    row = pair(None, _NamedOnly("\\$0"), None, (None, None))
    assert row["layout_structural_id"] is None
