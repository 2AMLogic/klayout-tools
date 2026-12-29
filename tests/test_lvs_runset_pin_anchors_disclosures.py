"""What ``options.anchor_top_level_pins`` on ``klt lvs --engine klayout-runset``
(issue #11984) reports: the wrapper record's reading and disclosures, the
crossed-pin disclosure read from a cross-reference, and the rerun exclusion
for a report that predates the feature.

The request validation and the wrapper itself are
``tests/test_lvs_runset_pin_anchors.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_pin_anchor_fixtures import RECORD
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_runset_pin_anchors import (
    CATEGORY_PIN_UNBOUND,
    CATEGORY_PINS_CROSSED,
    PIN_ANCHORS_RECORD,
    PinAnchors,
    crossed_pin_findings,
    pin_anchor_rerun_excludes,
    read_pin_anchors,
    runset_rerun_excludes,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by name


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _request(tmp_path) -> dict:
    return json.loads(fx.request(tmp_path, 1, spice=fx.SPICE_PINNED))


def _entries(report, category):
    return [m for m in report["mismatches"] if m["category"] == category]


# --- The record and its disclosures: hermetic -------------------------------


def test_read_pin_anchors_sorts_the_record_and_reads_nothing_when_off(tmp_path):
    assert read_pin_anchors(str(tmp_path), False) == PinAnchors(False, [], [])
    (tmp_path / PIN_ANCHORS_RECORD).write_text(json.dumps(RECORD))
    record = read_pin_anchors(str(tmp_path), True)
    assert record == PinAnchors(
        True,
        [
            {"circuit": "LEAF", "pin": "A"},
            {"circuit": "TOP", "pin": "G1"},
            {"circuit": "TOP", "pin": "G2"},
        ],
        [{"circuit": "TOP", "pin": "VDD", "reason": "ambiguous_pin_name"}],
    )
    (tmp_path / PIN_ANCHORS_RECORD).write_text(json.dumps({"anchored": [["TOP"]]}))
    with pytest.raises(LvsError, match="no usable record"):
        read_pin_anchors(str(tmp_path), True)
    (tmp_path / PIN_ANCHORS_RECORD).write_text("{not json")
    with pytest.raises(LvsError, match="no usable record"):
        read_pin_anchors(str(tmp_path), True)


def test_the_anchored_entry_is_one_per_circuit_and_truncates_at_twenty():
    pins = [f"P{i:02d}" for i in range(25)]
    record = PinAnchors(
        True,
        [{"circuit": "TOP", "pin": p} for p in reversed(pins)]
        + [{"circuit": "LEAF", "pin": "A"}],
        [],
    )
    entries = record.findings()
    assert [(e["circuit"]["layout"], e["details"]["pin_count"]) for e in entries] == [
        ("LEAF", 1),
        ("TOP", 25),
    ]
    assert entries[0]["details"] == {
        "pins": ["A"],
        "pin_count": 1,
        "pins_truncated": False,
    }
    top = entries[1]["details"]
    assert top["pins"] == pins[:20] and top["pins_truncated"] is True
    assert all(e["severity"] == "warning" for e in entries)
    assert record.block() == {"enabled": True, "anchored_pin_count": 26}
    assert PinAnchors(False, [], []).findings() == []
    assert PinAnchors(False, [], []).block() == {
        "enabled": False,
        "anchored_pin_count": 0,
    }


@pytest.mark.parametrize(
    ("reason", "fragment"),
    [
        ("ambiguous_pin_name", "two pins of one circuit carry this name"),
        ("repeated_label_family", "repeated-label family"),
        ("layout_pin_netless", "layout pin resolves to no net"),
        ("reference_pin_netless", "reference pin resolves to no net"),
        ("something_new", "something_new"),
    ],
)
def test_every_unbound_pin_is_reported_with_its_reason(reason, fragment):
    (entry,) = PinAnchors(
        True, [], [{"circuit": "TOP", "pin": "PAD", "reason": reason}]
    ).findings()
    assert entry["category"] == CATEGORY_PIN_UNBOUND
    assert entry["severity"] == "warning"
    assert "'PAD'" in entry["description"] and fragment in entry["description"]
    assert entry["details"] == {"circuit": "TOP", "pin": "PAD", "reason": reason}


# --- The crossed-pin disclosure: a real cross-reference, no runset -----------


class _HeldXref:
    """A cross-reference with its two netlists kept alive: KLayout's binding
    holds them unowned, and the ``each_*`` walks raise once they are gone
    (the quirk ``lvs_runset_ports._read_xref`` notes)."""

    def __init__(self, xref, layout, reference):
        self.xref, self._layout, self._reference = xref, layout, reference


def _two_resistor_xref(*, swapped: bool, reference_pins=("A", "B", "COM")):
    """Two identical resistors from ``X`` and ``Y`` to ``COM``: a circuit
    with an interchangeable pair. The layout pins ``A``/``B`` land on ``X``/
    ``Y``; ``swapped`` exchanges them on the reference, which the comparer
    matches with the two pins crossed."""
    cls = kdb.DeviceClassResistor()
    cls.name = "R"

    def netlist(pins_on):
        netlist = kdb.Netlist()
        circuit = kdb.Circuit()
        circuit.name = "TOP"
        netlist.add(circuit)
        nets = {name: circuit.create_net(name) for name in ("X", "Y", "COM")}
        for index, source in enumerate(("X", "Y")):
            device = circuit.create_device(cls, f"R{index + 1}")
            device.connect_terminal(0, nets[source])
            device.connect_terminal(1, nets["COM"])
        for name, net in pins_on.items():
            circuit.connect_pin(circuit.create_pin(name), nets[net])
        return netlist

    layout = netlist({"A": "X", "B": "Y", "COM": "COM"})
    reference = netlist(
        dict(
            zip(
                reference_pins,
                ("Y" if swapped else "X", "X" if swapped else "Y", "COM"),
                strict=True,
            )
        )
    )
    xref = kdb.NetlistCrossReference()
    kdb.NetlistComparer().compare(layout, reference, xref)
    return _HeldXref(xref, layout, reference)


def _crossed(held):
    return crossed_pin_findings(held.xref)


def test_a_crossed_top_level_pin_pair_is_disclosed_and_an_intact_one_is_not():
    assert _crossed(_two_resistor_xref(swapped=False)) == []
    crossed = _crossed(_two_resistor_xref(swapped=True))
    assert [(e["net"], e["severity"]) for e in crossed] == [
        ({"layout": "A", "reference": "B"}, "warning"),
        ({"layout": "B", "reference": "A"}, "warning"),
    ]
    assert all(e["category"] == CATEGORY_PINS_CROSSED for e in crossed)
    assert crossed[0]["circuit"] == {"layout": "TOP", "reference": "TOP"}
    assert "options.anchor_top_level_pins: true" in crossed[0]["description"]


def test_a_differently_spelled_pin_is_not_a_crossing():
    """A reference that simply names a port otherwise (``C`` for ``B``)
    pairs across names too, but with neither name on both sides it is a
    spelling difference, not an exchanged pair: nothing to disclose."""
    held = _two_resistor_xref(swapped=False, reference_pins=("A", "C", "COM"))
    pairs = {
        (pair.first().name(), pair.second().name())
        for cp in held.xref.each_circuit_pair()
        for pair in held.xref.each_pin_pair(cp)
    }
    assert ("B", "C") in pairs
    assert _crossed(held) == []


def _crossed_pair(layout, reference):
    """``fake_klayout["netlist_options"]["configure_netlists"]``: reshape
    the fake's two netlists into the interchangeable pair behind
    :func:`_two_resistor_xref` -- two identical MOS devices, each with two
    terminals on its own net and two on ``COM``, and the top pins ``A``/
    ``B`` crossed on the reference."""
    for netlist, (a, b) in ((layout, ("X", "Y")), (reference, ("Y", "X"))):
        cls = netlist.device_class_by_name("NMOS")
        top = netlist.top_circuit()
        name = top.name
        top.clear()  # clears the name too
        top.name = name
        nets = {name: top.create_net(name) for name in ("X", "Y", "COM")}
        for index, source in enumerate(("X", "Y")):
            device = top.create_device(cls, f"M{index + 1}")
            for terminal in range(4):
                device.connect_terminal(
                    terminal, nets[source] if terminal < 2 else nets["COM"]
                )
        for name, net in (("A", nets[a]), ("B", nets[b]), ("COM", nets["COM"])):
            top.connect_pin(top.create_pin(name), net)


def test_the_disclosure_reaches_the_report_and_the_verdict_stands(
    tmp_path, fake_klayout
):
    """Through the engine: the fake's cross-reference carries the crossed
    pair, the report lists it as warnings beside a ``top_level_pin_anchoring``
    block that says anchoring did not run, and ``status`` is still the
    compare's own ``match``."""
    fake_klayout["netlist_options"] = {"configure_netlists": _crossed_pair}
    report = run_lvs(json.dumps(_request(tmp_path)))
    crossed = _entries(report, CATEGORY_PINS_CROSSED)
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0 and report["mismatch_count"] == 2
    assert [(e["net"], e["severity"]) for e in crossed] == [
        ({"layout": "A", "reference": "B"}, "warning"),
        ({"layout": "B", "reference": "A"}, "warning"),
    ]
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert report["category_counts"] == {CATEGORY_PINS_CROSSED: 2}


# --- The rerun exclusion ------------------------------------------------------


def _report(**extra):
    crossed = {
        "category": CATEGORY_PINS_CROSSED,
        "severity": "warning",
        "description": "crossed",
    }
    return {
        "engine": "klayout-runset",
        "mismatches": [],
        "mismatch_count": 0,
        "category_counts": {},
        **extra,
    }, {
        "engine": "klayout-runset",
        "mismatches": [crossed, crossed],
        "mismatch_count": 2,
        "category_counts": {CATEGORY_PINS_CROSSED: 2},
        "top_level_pin_anchoring": {"enabled": False, "anchored_pin_count": 0},
    }


def test_a_report_predating_the_disclosure_does_not_drift_on_it():
    committed, fresh = _report()
    assert pin_anchor_rerun_excludes(committed, fresh) == {
        ("mismatches",),
        ("mismatch_count",),
        ("category_counts",),
    }


def test_the_exclusion_is_narrow():
    committed, fresh = _report()
    predating = {**committed, "top_level_pin_anchoring": {"enabled": False}}
    assert pin_anchor_rerun_excludes(predating, fresh) == set()
    assert pin_anchor_rerun_excludes({**committed, "engine": "klayout"}, fresh) == set()
    # Any other difference in the list is compared as before.
    other = {
        **fresh,
        "mismatches": [fresh["mismatches"][0], {"category": "device.unmatched"}],
    }
    assert pin_anchor_rerun_excludes(committed, other) == set()
    assert (
        pin_anchor_rerun_excludes(
            committed,
            {
                **fresh,
                "category_counts": {"device.unmatched": 1, CATEGORY_PINS_CROSSED: 2},
            },
        )
        == set()
    )


def test_an_omitted_mismatches_report_predating_the_feature_is_skipped_too():
    committed, fresh = _report(mismatches_omitted=True)
    committed["mismatches"] = fresh["mismatches"] = []
    assert pin_anchor_rerun_excludes(committed, fresh) == {
        ("mismatches",),
        ("mismatch_count",),
        ("category_counts",),
    }


def test_the_rerun_takes_both_age_exclusions_of_a_runset_report():
    """``rerun_lvs_report`` calls one helper: it must carry the pre-name-
    binding ``comparison_mode`` skip as well as the pre-disclosure one."""
    committed, fresh = _report(provenance={"runset": {}})
    fresh["provenance"] = {"runset": {"comparison_mode": "foundry_runset"}}
    assert runset_rerun_excludes(committed, fresh) == {
        ("provenance", "runset", "comparison_mode"),
        ("mismatches",),
        ("mismatch_count",),
        ("category_counts",),
    }
