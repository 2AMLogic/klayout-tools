"""Issue #10071: ``klt lvs`` with the centre-tapped ``inductor3`` -- inline
against a four-terminal reference, and on a pre-extracted ``layout.netlist``
whose ``X`` card names the class.

The class declares ``A``/``B`` equivalent (the winding is symmetric) and the
tap ``C`` distinct, so a reference that swaps the outer ends still matches
while one that puts the tap on an outer net does not. The layout fixtures come
from ``test_extract_sg13g2_inductor3.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import lvs_resistor_offset_support as fx
import lvs_tmp_repo
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.netlist_capacitor_recovery import (
    make_capacitor_class_recovery_reader,
)
from klayout_tools.netlist_inductor_recovery import (
    bare_inductor_x_cards,
    inductor_classes_for_deck,
)
from test_extract_sg13g2_inductor import _gds
from test_extract_sg13g2_inductor3 import (
    _IHP_INDUCTOR3_GDS,
    TOPMETAL1_TEXT,
    _tapped,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")
tmp_path = lvs_tmp_repo.tmp_path

_REFERENCE = ".SUBCKT top a b tap vsubs\nXD_L1 a b tap vsubs inductor3\n.ENDS top\n"
_DECKLESS = {"layout_deck": None, "reference_deck": None}


# --------------------------------------------------------------------------- #
# Inline LVS against a four-terminal reference
# --------------------------------------------------------------------------- #


def _lvs(tmp_path: Path, gds: str, reference: str, *, anchor: bool = False) -> dict:
    reference_path = tmp_path / "reference.spice"
    reference_path.write_text(reference)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "sg13g2"},
                "reference": {
                    "netlist": str(reference_path),
                    "top": "top",
                    "deck": "sg13g2",
                },
                "options": {"anchor_top_level_pins": anchor},
            }
        )
    )
    return run_lvs(str(request))


def test_inline_lvs_matches_the_four_terminal_reference(tmp_path):
    report = _lvs(tmp_path, _gds(tmp_path, _tapped), _REFERENCE)

    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert not [m for m in report["mismatches"] if m["severity"] == "error"]


def test_partially_overlapping_tap_pin_reaches_its_lead(tmp_path):
    # TopMetal2 covers only the upper half of LC. The via is inside that
    # half, and TopMetal1 connects the pin to the labelled external lead.
    gds = _gds(tmp_path, lambda top: _tapped(top, partial_tap_overlap=True))
    report = _lvs(tmp_path, gds, _REFERENCE, anchor=True)

    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}


def test_reference_with_the_outer_ends_swapped_still_matches(tmp_path):
    """``A`` and ``B`` are equivalent (the winding is symmetric): the swap
    matches with the pins anchored or not."""
    swapped = _REFERENCE.replace("XD_L1 a b tap", "XD_L1 b a tap")
    gds = _gds(tmp_path, _tapped)

    for anchor in (False, True):
        report = _lvs(tmp_path, gds, swapped, anchor=anchor)

        assert report["status"] == "match"
        assert report["counts"]["devices"]["matched"] == 1


@pytest.mark.parametrize(
    "card",
    [
        "XD_L1 a b a vsubs inductor3",
        "XD_L1 tap b a vsubs inductor3",
        "XD_L1 a tap b vsubs inductor3",
    ],
    ids=["tap-shorted-to-A", "tap-swapped-with-A", "tap-swapped-with-B"],
)
def test_reference_with_the_tap_on_an_outer_net_is_a_mismatch(tmp_path, card):
    """``C`` is distinct: with the boundary pins anchored, no equivalence
    lets the tap land on an outer net."""
    reference = _REFERENCE.replace("XD_L1 a b tap vsubs inductor3", card)

    report = _lvs(tmp_path, _gds(tmp_path, _tapped), reference, anchor=True)

    assert report["status"] == "mismatch"
    assert report["counts"]["devices"]["matched"] == 0


def test_a_lone_devices_tap_swap_is_invisible_without_pin_anchoring(tmp_path):
    """The known one-device-cell limit (issue #4513): a single four-terminal
    device with every net a boundary pin has a pin-relabelling automorphism,
    so an unanchored compare cannot tell the tap's net from an outer end's.
    Anchoring the pins is what makes the tap distinct in a compare."""
    swapped = _REFERENCE.replace("XD_L1 a b tap", "XD_L1 tap b a")
    gds = _gds(tmp_path, _tapped)

    assert _lvs(tmp_path, gds, swapped, anchor=False)["status"] == "match"

    anchored = _lvs(tmp_path, gds, swapped, anchor=True)

    assert anchored["status"] == "mismatch"
    rejected = [m for m in anchored["mismatches"] if m["category"] == "hints.rejected"]
    assert rejected
    assert all(m["details"]["anchored_top_level_pin"] for m in rejected)


def test_four_net_card_naming_the_two_terminal_class_is_refused(tmp_path):
    """Four nets do not fit the three-terminal class: the reader refuses the
    card instead of misconnecting a terminal, so the reference cannot be
    read -- the same contract a bare two-terminal card has."""
    reference = _REFERENCE.replace("inductor3", "inductor")

    with pytest.raises(LvsError, match="could not parse reference netlist"):
        _lvs(tmp_path, _gds(tmp_path, _tapped), reference)


# --------------------------------------------------------------------------- #
# Pre-extracted X cards and reference-side recovery
# --------------------------------------------------------------------------- #


def _preextracted(tmp_path: Path, layout_text: str, *, layout_deck=None) -> str:
    layout_path = tmp_path / "layout.spice"
    layout_path.write_text(layout_text)
    ref_path = tmp_path / "ref.spice"
    ref_path.write_text(_REFERENCE)
    layout = {"netlist": str(layout_path), "top": "top"}
    if layout_deck:
        layout["deck"] = layout_deck
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": layout,
                "reference": {
                    "netlist": str(ref_path),
                    "top": "top",
                    "deck": "sg13g2",
                },
            }
        )
    )
    return str(request)


def test_bare_inductor3_cards_name_instances_and_deck(tmp_path):
    text = (
        ".subckt top a b tap vsubs\nXD_1 a b tap vsubs InDuCtOr3 PARAMS:\n.ends top\n"
    )

    with pytest.raises(LvsError, match=r"XD_1 .*inductor3.*layout\.deck.*sg13g2"):
        run_lvs(_preextracted(tmp_path, text))


def test_preextracted_inductor3_with_layout_deck_matches(tmp_path):
    text = _REFERENCE.replace("inductor3\n", "InDuCtOr3 PARAMS:\n")

    report = run_lvs(_preextracted(tmp_path, text, layout_deck="sg13g2"))

    assert report["status"] == "match"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}


def test_preextracted_four_net_card_on_the_two_terminal_class_is_refused(tmp_path):
    text = ".subckt top a b tap vsubs\nXD_1 a b tap vsubs inductor PARAMS:\n.ends top\n"

    with pytest.raises(LvsError, match="could not parse layout netlist"):
        run_lvs(_preextracted(tmp_path, text, layout_deck="sg13g2"))


@pytest.mark.parametrize(
    ("card", "found"),
    [
        ("XD_1 a b tap vsubs inductor3 PARAMS:", ["XD_1 (inductor3)"]),
        ("XD_1 a b vsubs inductor PARAMS:", ["XD_1 (inductor)"]),
        ("XL2 a b tap vsubs INDUCTOR3", ["XL2 (inductor3)"]),
        ("XD_1 a b vsubs inductor3", []),
        ("XD_1 a b tap vsubs inductor PARAMS:", []),
    ],
    ids=[
        "four-net-inductor3",
        "three-net-inductor",
        "case-folded-model",
        "three-net-inductor3",
        "four-net-inductor",
    ],
)
def test_bare_card_guard_sizes_a_card_by_its_own_class(card, found):
    classes = inductor_classes_for_deck(get_extraction_deck("sg13g2"))

    assert bare_inductor_x_cards([card], "", "layout.spice", classes) == found


def _read(tmp_path: Path, card: str, classes) -> list[dict]:
    """Read ``card`` through the recovery reader and return each device as
    plain data -- the ``Netlist`` must outlive every object read off it."""
    path = tmp_path / "card.spice"
    path.write_text(f".SUBCKT top a b c s\n{card}\n.ENDS\n")
    netlist = kdb.Netlist()
    reader = make_capacitor_class_recovery_reader({}, inductor_classes=classes)
    netlist.read(str(path), reader)
    devices = []
    for device in netlist.circuit_by_name("TOP").each_device():
        definitions = device.device_class().terminal_definitions()
        devices.append(
            {
                "class": device.device_class().name,
                "terminals": [t.name for t in definitions],
                "nets": [device.net_for_terminal(t.id()).name for t in definitions],
            }
        )
    return devices


def test_reference_card_recovers_as_a_four_terminal_device_only_with_the_table(
    tmp_path,
):
    table = inductor_classes_for_deck(get_extraction_deck("sg13g2"))
    assert set(table) == {"INDUCTOR", "INDUCTOR3"}
    assert [entry.name for entry in table.values()] == ["inductor", "inductor3"]

    assert _read(tmp_path, "XD1 a b c s inductor3", table) == [
        {
            "class": "inductor3",
            "terminals": ["A", "B", "C", "SUB"],
            "nets": ["A", "B", "C", "S"],
        }
    ]
    assert _read(tmp_path, "XD2 a b s inductor", table) == [
        {
            "class": "inductor",
            "terminals": ["A", "B", "SUB"],
            "nets": ["A", "B", "S"],
        }
    ]
    # No deck table: the card stays an abstract circuit, not a device.
    assert _read(tmp_path, "XD1 a b c s inductor3", {}) == []
    # Three nets on the four-terminal class are refused, never misconnected.
    with pytest.raises(RuntimeError, match="Not a known element type"):
        _read(tmp_path, "XD1 a b s inductor3", table)


def test_class_table_is_empty_for_a_deck_without_inductors():
    deck = get_extraction_deck("sky130")

    assert deck.inductors == ()
    assert inductor_classes_for_deck(deck) == {}
    assert inductor_classes_for_deck(None) == {}


# --------------------------------------------------------------------------- #
# `device.deck_missing` on a pre-extracted layout netlist
# --------------------------------------------------------------------------- #


def test_deck_missing_warning_names_a_four_net_inductor3_card(tmp_path):
    layout = ".SUBCKT TOP A B TAP vsubs\nX1 A B TAP vsubs inductor3\n.ENDS TOP\n"

    report = fx.run_fixture(tmp_path, "inductor3", layout, layout, {}, **_DECKLESS)
    (entry,) = fx.entries(report, "device.deck_missing")
    assert entry["details"]["cards"] == ["X1"]
    assert entry["details"]["classes"] == ["inductor3"]
    assert "sg13g2" in entry["details"]["decks"]

    recovered = fx.run_fixture(
        tmp_path,
        "inductor3_deck",
        layout,
        layout,
        {},
        layout_deck="sg13g2",
        reference_deck="sg13g2",
    )
    assert not fx.entries(recovered, "device.deck_missing")
    assert recovered["counts"]["devices"]["matched"] == 1


@pytest.mark.parametrize(
    "card",
    ["X1 A B vsubs inductor3", "X1 A B TAP vsubs inductor"],
    ids=["three-net-inductor3", "four-net-inductor"],
)
def test_card_fitting_no_inductor_class_is_not_a_deck_missing_card(tmp_path, card):
    layout = f".SUBCKT TOP A B TAP vsubs\n{card}\n.ENDS TOP\n"

    report = fx.run_fixture(tmp_path, "shape", layout, layout, {}, **_DECKLESS)

    assert not fx.entries(report, "device.deck_missing")


# --------------------------------------------------------------------------- #
# The real IHP reproduction (needs the fetched PDK; skipped otherwise)
# --------------------------------------------------------------------------- #


def _labelled_ihp_layout(tmp_path: Path) -> tuple[str, list[dict]]:
    """IHP's ``inductor3`` unit-test layout with ``a``/``b``/``tap`` labels on
    the smallest instance's three pins (its marker sits at the origin), plus
    the report of extracting it."""
    layout = kdb.Layout()
    layout.read(str(_IHP_INDUCTOR3_GDS))
    labels = layout.top_cell().shapes(layout.layer(*TOPMETAL1_TEXT))
    for name, x in (("a", -4100), ("b", 4100), ("tap", 0)):
        labels.insert(kdb.Text(name, kdb.Trans(x, 1000)))
    labelled = tmp_path / "labelled.gds"
    layout.write(str(labelled))
    report = run_extract(
        str(labelled), "sg13g2", output=str(tmp_path / "labelled.spice")
    )
    return str(labelled), report["devices"]


def _ihp_reference(
    tmp_path: Path, devices: list[dict], swap: tuple[int, int] = ()
) -> str:
    """A four-terminal ``X``-card reference for every extracted device, each
    on nets of its own except the labelled one on ``a``/``b``/``tap``;
    ``swap`` exchanges two of that one's nets (``A``/``B``/``C`` order)."""
    lines = [".SUBCKT TOP a b tap"]
    for index, device in enumerate(devices):
        labelled = device["nets"]["a"] == "a"
        nets = (
            ["a", "b", "tap"] if labelled else [f"n{3 * index + k}" for k in range(3)]
        )
        if labelled and swap:
            nets[swap[0]], nets[swap[1]] = nets[swap[1]], nets[swap[0]]
        lines.append(f"XD_{index} {' '.join(nets)} vsubs INDUCTOR3")
    path = tmp_path / f"reference_{swap or 'plain'}.spice"
    path.write_text("\n".join([*lines, ".ENDS"]) + "\n")
    return str(path)


@pytest.mark.skipif(
    not _IHP_INDUCTOR3_GDS.is_file(), reason="IHP-Open-PDK v0.3.0 not fetched"
)
def test_ihp_reference_layout_matches_with_equivalent_ends_and_a_distinct_tap(tmp_path):
    """Nine ``inductor3`` instances: the reference matches as extracted and
    with the labelled one's outer ends exchanged, and fails with its tap
    moved onto an outer end. The pins are anchored: a one-device-per-island
    layout otherwise has nothing to tie the tap's net to."""
    gds, devices = _labelled_ihp_layout(tmp_path)
    assert len(devices) == 9
    (labelled,) = [d for d in devices if d["nets"]["a"] == "a"]
    assert labelled["nets"] == {"a": "a", "b": "b", "c": "tap", "sub": "vsubs"}

    for swap, matched in (((), 9), ((0, 1), 9), ((0, 2), 8)):
        request = tmp_path / f"request_{swap}.json"
        request.write_text(
            json.dumps(
                {
                    "layout": {"file": gds, "deck": "sg13g2", "top": "inductor3"},
                    "reference": {
                        "netlist": _ihp_reference(tmp_path, devices, swap),
                        "top": "TOP",
                        "deck": "sg13g2",
                    },
                    "options": {"anchor_top_level_pins": True},
                }
            )
        )

        report = run_lvs(str(request))

        assert report["status"] == ("match" if matched == 9 else "mismatch"), swap
        assert report["counts"]["devices"]["matched"] == matched
