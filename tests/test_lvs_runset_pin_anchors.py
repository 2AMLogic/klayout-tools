"""``options.anchor_top_level_pins`` on ``klt lvs --engine klayout-runset``
(issue #11984): the hermetic half.

The foundry runset's stock ``compare`` pairs nets by topology and never by
top-level pin name, so a layout with two interchangeable halves matches with
its pins crossed. With the option the deck runs behind klt's comparison
wrapper, which binds each top-level pin name declared on both sides with
``same_nets!`` before the foundry compare; without it the report still
discloses a crossed pairing the compare accepted.

Here: the request validation, the wrapper's text and placement, the record's
reading and disclosures, the crossed-pin disclosure read from a
cross-reference, and the rerun exclusion for a report that predates the
feature -- with the standalone ``klayout`` mocked at the ``subprocess.run``
boundary. The same deck on the real binary is
``tests/test_lvs_runset_pin_anchors_deck.py``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_runset_pin_anchors import (
    ANCHOR_OPTION,
    CATEGORY_PIN_UNBOUND,
    CATEGORY_PINS_CROSSED,
    PIN_ANCHORS_RECORD,
    PinAnchors,
    crossed_pin_findings,
    parse_anchor_top_level_pins,
    pin_anchor_rerun_excludes,
    pin_anchor_section,
    read_pin_anchors,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by name

ANCHORED = "topology.top_level_pins_anchored"
OVERLAY = "compare_overlay.lvs"

#: The wrapper's record for one anchored run of the fake: two pins bound,
#: one declared on both sides that the wrapper could not bind.
RECORD = {
    "anchored": [["TOP", "G2"], ["TOP", "G1"], ["LEAF", "A"]],
    "unbound": [["TOP", "VDD", "ambiguous_pin_name"]],
}


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _request(tmp_path, **extra) -> dict:
    request = json.loads(fx.request(tmp_path, 1, spice=fx.SPICE_PINNED))
    return {**request, **extra}


def _script(fake_klayout) -> str:
    cmd = fake_klayout["cmd"]
    return cmd[cmd.index("-r") + 1]


def _entries(report, category):
    return [m for m in report["mismatches"] if m["category"] == category]


# --- Request validation: hermetic, before the runset is launched ------------


@pytest.mark.parametrize("value", ["true", 1, None, [True]])
def test_a_non_boolean_is_an_application_error_before_the_launch(
    tmp_path, fake_klayout, value
):
    request = _request(tmp_path, options={ANCHOR_OPTION: value})
    with pytest.raises(LvsError, match=f"options.{ANCHOR_OPTION} must be a boolean"):
        run_lvs(json.dumps(request))
    assert "cmd" not in fake_klayout


@pytest.mark.parametrize(
    "options", [{}, {ANCHOR_OPTION: False}], ids=["omitted", "false"]
)
def test_without_a_true_the_deck_runs_as_installed(tmp_path, fake_klayout, options):
    """Omitted and ``false`` run the deck itself (no wrapper), echo the
    caller's value only when given, and state that anchoring did not run."""
    request = _request(tmp_path, options=options)
    report = run_lvs(json.dumps(request))
    deck = str(tmp_path / "pdk.lvs")
    assert _script(fake_klayout) == deck
    assert report["options"] == options
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert report["provenance"]["runset"]["comparison_mode"] == "foundry_runset"
    assert not _entries(report, ANCHORED) and not _entries(report, CATEGORY_PIN_UNBOUND)


def test_the_key_is_no_longer_refused_and_stays_off_the_runset_only_list():
    from klayout_tools import lvs_runset

    assert ANCHOR_OPTION in lvs_runset._ALLOWED_OPTIONS
    assert ANCHOR_OPTION in lvs_runset._ECHOED_OPTIONS
    # The ``klayout`` engine reads it too, so the other engines' refusal
    # list (``RUNSET_ONLY_OPTIONS``) must not sweep it in.
    assert ANCHOR_OPTION not in lvs_runset.RUNSET_ONLY_OPTIONS
    assert parse_anchor_top_level_pins({}) is False
    assert parse_anchor_top_level_pins({ANCHOR_OPTION: False}) is False
    assert parse_anchor_top_level_pins({ANCHOR_OPTION: True}) is True


# --- The wrapper: hermetic, through the fake runset -------------------------


def _snapshot_scripts(monkeypatch) -> list[str]:
    """Capture the text of every ``-r`` script the fake is handed, before
    the engine's work dir (which holds the overlay) is removed."""
    real_run = subprocess.run
    scripts: list[str] = []

    def snapshot(cmd, *a, **kw):
        if isinstance(cmd, list) and "-r" in cmd:
            scripts.append(Path(cmd[cmd.index("-r") + 1]).read_text())
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", snapshot)
    return scripts


def test_true_runs_the_deck_behind_the_overlay_and_reads_its_record(
    tmp_path, fake_klayout, monkeypatch
):
    """The deck is included, not copied: the ``-r`` script is klt's overlay,
    whose ``compare`` anchors the pins, records what it bound, then calls the
    foundry compare. The report echoes the option, names the mode, states how
    many pins were held and lists the disclosures -- all warnings, so the
    fake's own verdict stands."""
    plain = run_lvs(json.dumps(_request(tmp_path)))
    fake_klayout["pin_anchors"] = RECORD
    scripts = _snapshot_scripts(monkeypatch)
    report = run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: True})))
    assert Path(_script(fake_klayout)).name == OVERLAY
    assert Path(_script(fake_klayout)).parent != tmp_path
    (text,) = scripts
    deck = json.dumps(str((tmp_path / "pdk.lvs").resolve()))
    assert text.rstrip("\n").splitlines()[-1] == f"# %include {deck}"
    assert "anchored = []" in text and "same_nets!(" in text
    assert report["options"] == {ANCHOR_OPTION: True}
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": 3,
    }
    runset = report["provenance"]["runset"]
    assert runset["comparison_mode"] == "foundry_runset_plus_overlay"
    assert "abstract_cell_name_binding" not in runset
    assert runset["content_hash"] == report["provenance"]["deck"]["content_hash"]
    anchored = _entries(report, ANCHORED)
    assert [(e["circuit"]["layout"], e["details"]["pins"]) for e in anchored] == [
        ("LEAF", ["A"]),
        ("TOP", ["G1", "G2"]),
    ]
    assert all(e["severity"] == "warning" and e["side"] == "both" for e in anchored)
    assert all(e["details"]["pins_truncated"] is False for e in anchored)
    (unbound,) = _entries(report, CATEGORY_PIN_UNBOUND)
    assert unbound["severity"] == "warning"
    assert unbound["details"] == {
        "circuit": "TOP",
        "pin": "VDD",
        "reason": "ambiguous_pin_name",
    }
    assert report["error_count"] == 0 and report["status"] == plain["status"]
    assert report["mismatch_count"] == len(report["mismatches"])
    # The fake's own findings stand exactly as without the option.
    assert [
        m
        for m in report["mismatches"]
        if m["category"] not in (ANCHORED, CATEGORY_PIN_UNBOUND)
    ] == plain["mismatches"]
    assert report["category_counts"] == {
        **plain["category_counts"],
        ANCHORED: 2,
        CATEGORY_PIN_UNBOUND: 1,
    }


def test_the_wrapper_anchors_pins_and_never_patches_the_deck(tmp_path):
    section = pin_anchor_section(True)
    assert pin_anchor_section(False) == ""
    assert section.startswith("  anchored = []\n  unbound = []\n")
    assert section.rstrip("\n").endswith(
        f'File.write("{PIN_ANCHORS_RECORD}", JSON.generate('
        '{"anchored" => anchored, "unbound" => unbound}))'
    )
    assert "netlist.top_circuits.each" in section
    assert "schematic.circuit_by_name(layout_circuit.name)" in section
    assert "same_nets!(layout_circuit, net, reference_circuit, ref_net)" in section
    assert "net_for_pin(" in section
    deck = tmp_path / "pdk.lvs"
    deck.write_text("compare\n")
    before = deck.read_bytes()
    from klayout_tools.lvs_runset_name_binding import (
        OVERLAY_SCRIPT,
        name_binding_script,
    )

    script = Path(
        name_binding_script(str(tmp_path), str(deck), {}, {}, pre_compare=section)
    )
    assert script.name == OVERLAY_SCRIPT
    assert deck.read_bytes() == before
    assert script.read_text().count("def compare") == 1


def test_the_anchors_run_after_the_layout_ties(tmp_path):
    """A tie restores the rail's pin names; the anchors must read the pins
    the foundry compare sees, so the tie section comes first."""
    from helpers import lvs_layout_tie_fixtures as ties
    from klayout_tools.lvs_runset_layout_ties import layout_tie_section
    from klayout_tools.lvs_runset_name_binding import name_binding_script

    section = layout_tie_section(str(tmp_path), ties.TIE["layout_short_nets"]["nets"])
    deck = tmp_path / "pdk.lvs"
    deck.write_text("compare\n")
    text = Path(
        name_binding_script(
            str(tmp_path),
            str(deck),
            {},
            {},
            pre_compare=section + pin_anchor_section(True),
        )
    ).read_text()
    order = [
        text.index(s) for s in ("ties = JSON.parse", "anchored = []", "super(*args)")
    ]
    assert order == sorted(order)


def test_a_wrapper_that_left_no_record_is_an_error(tmp_path, fake_klayout):
    """The option was on and the deck ran behind the wrapper, yet nothing
    says which pins were bound: an option believed in force but absent is
    worse than an error."""
    with pytest.raises(LvsError, match="left no usable record of the pins"):
        run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: True})))


def test_the_option_is_echoed_and_replayed(tmp_path, fake_klayout):
    fake_klayout["pin_anchors"] = RECORD
    report = run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: True})))
    assert lvs._reconstruct_runset_request(report)["options"] == {ANCHOR_OPTION: True}
    off = run_lvs(json.dumps(_request(tmp_path, options={ANCHOR_OPTION: False})))
    assert lvs._reconstruct_runset_request(off)["options"] == {ANCHOR_OPTION: False}
    plain = run_lvs(json.dumps(_request(tmp_path)))
    assert "options" not in lvs._reconstruct_runset_request(plain)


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
