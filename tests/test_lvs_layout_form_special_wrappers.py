"""sky130's "special" standard-cell device wrappers as curated read-side MOS
aliases (issue #9070).

Split out of ``test_lvs_layout_form.py`` so that module stays below the
500-line per-file ceiling; the helpers and the tiny Magic-style inverter it
shares with these tests live there.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.lvs import run_lvs
from test_lvs_layout_form import MAGIC_LAYOUT, REF_CELLS, _request, _write


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    # A `.git` marker makes tmp_path its own repo root (as test_lvs_layout_form).
    (tmp_path / ".git").mkdir()
    return tmp_path


# The sky130 standard-cell library's own device wrappers (issue #9070): the
# PDK defines each as a one-device wrapper around the regular model on the same
# `d g s b` pins (`sky130_fd_pr__nfet_01v8__tt.pm3.spice`, "special" standard
# cell nFET ... is defined as a regular nFET), and `sky130_fd_sc_hd.spice`
# instantiates both alongside those regular models.
SPECIAL_WRAPPER_LAYOUT = MAGIC_LAYOUT.replace(
    "sky130_fd_pr__nfet_01v8", "sky130_fd_pr__special_nfet_01v8"
).replace("sky130_fd_pr__pfet_01v8_hvt", "sky130_fd_pr__special_pfet_01v8_hvt")


def _mos_cards(text: str) -> list[list[str]]:
    return [line.split() for line in text.splitlines() if line[:1] in ("M", "m")]


def test_special_standard_cell_wrappers_are_curated_models():
    from klayout_tools.pdk_models import (
        build_subckt_to_class_map,
        known_mos_subckt_names,
        mos_flavour_for_subckt,
    )

    class_map = build_subckt_to_class_map("sky130")
    assert class_map["sky130_fd_pr__special_nfet_01v8"] == "nfet"
    assert class_map["sky130_fd_pr__special_pfet_01v8_hvt"] == "pfet"
    known = known_mos_subckt_names()
    assert known["sky130_fd_pr__special_nfet_01v8"] == ("sky130", "nfet")
    assert known["sky130_fd_pr__special_pfet_01v8_hvt"] == ("sky130", "pfet")
    assert mos_flavour_for_subckt("sky130_fd_pr__special_pfet_01v8_hvt") == "hvt"
    assert mos_flavour_for_subckt("sky130_fd_pr__special_nfet_01v8") is None
    # Input spellings for sky130 only: no other deck gains them.
    for other_deck in ("gf180mcu", "sg13g2", "sg13cmos5l"):
        other_map = build_subckt_to_class_map(other_deck)
        assert "sky130_fd_pr__special_nfet_01v8" not in other_map
        assert "sky130_fd_pr__special_pfet_01v8_hvt" not in other_map


def test_special_standard_cell_wrappers_convert_without_device_map():
    from klayout_tools.netlist_normalize import convert_reference_netlist

    converted = convert_reference_netlist(SPECIAL_WRAPPER_LAYOUT, deck="sky130").text
    # The same plain-element cards the regular models' own calls convert to.
    assert converted == convert_reference_netlist(MAGIC_LAYOUT, deck="sky130").text
    assert [card[5] for card in _mos_cards(converted)] == ["nfet", "pfet"]
    assert [card[6:] for card in _mos_cards(converted)] == [
        ["L=0.15U", "W=0.65U"],
        ["L=0.15U", "W=1U"],
    ]
    # `options.compare_mos_flavour` tells the HVT wrapper from a regular pFET
    # exactly as it does `sky130_fd_pr__pfet_01v8_hvt`.
    flavoured = convert_reference_netlist(
        SPECIAL_WRAPPER_LAYOUT, deck="sky130", mos_flavour_classes=True
    ).text
    assert [card[5] for card in _mos_cards(flavoured)] == ["nfet", "pfet__hvt"]


def test_special_standard_cell_wrapper_explicit_device_map_wins():
    from klayout_tools.netlist_normalize import convert_reference_netlist

    # An explicit entry for a curated wrapper name still wins over the table.
    converted = convert_reference_netlist(
        SPECIAL_WRAPPER_LAYOUT,
        deck="sky130",
        device_map={"sky130_fd_pr__special_nfet_01v8": "my_custom_nfet"},
    ).text
    assert [card[5] for card in _mos_cards(converted)] == [
        "my_custom_nfet",
        "pfet",
    ]


def test_subckt_call_reference_with_special_wrappers_matches(tmp_path):
    # Only the reference side is in subckt-call form, so the wrappers' X cards
    # are the sole thing the conversion has to resolve -- with no device_map.
    request = _request(tmp_path, REF_CELLS)
    request["reference"] = {
        "netlist": _write(tmp_path / "ref.spice", SPECIAL_WRAPPER_LAYOUT),
        "top": "inv",
        "form": "subckt-call",
        "deck": "sky130",
    }
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    assert report["reference_conversion"] == {
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": None,
    }
