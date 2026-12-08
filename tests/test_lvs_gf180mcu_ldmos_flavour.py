"""gf180mcu drain-extended LDMOS (`nfet_10v0_asym`/`pfet_10v0_asym`) under
`options.compare_mos_flavour` (issue #9394).

Before #9394 `pdk_models._MOS_MODEL_FLAVOURS` listed both device classes under
both `10v0_asym_n` and `10v0_asym_p`, and `mos_flavour_for_subckt` returns the
first flavour whose table contains the name -- so the PMOS LDMOS model resolved
to the NMOS flavour and a correct `pfet_10v0_asym` reference compared as
`pfet__10v0_asym_n` against the layout's `pfet__10v0_asym_p`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.gf180mcu_ldmos import make_ldmos_layout
from klayout_tools.decks import get_extraction_deck
from klayout_tools.lvs import run_lvs
from klayout_tools.netlist_normalize import convert_reference_netlist
from klayout_tools.pdk_models import (
    build_subckt_to_class_map,
    known_mos_subckt_names,
    mos_flavour_for_subckt,
    resolve_device_bindings,
)
from test_extract import _write_gds

_NMOS = ("nfet_10v0_asym", "D G S", "D G S VSUBS")
_PMOS = ("pfet_10v0_asym", "B D G S", "D G S B")

#: Every curated deck's full ``{subckt: flavour}`` resolution: the two LDMOS
#: names are the only entries #9394 moved, so the rest of each deck is pinned.
_EXPECTED_FLAVOURS = {
    "gf180mcu": {
        "nfet_03v3": None,
        "pfet_03v3": None,
        "nfet_06v0": "06v0",
        "pfet_06v0": "06v0",
        "nfet_06v0_nvt": "06v0_nvt",
        "nfet_10v0_asym": "10v0_asym_n",
        "pfet_10v0_asym": "10v0_asym_p",
        "nfet_05v0": "06v0",
        "pfet_05v0": "06v0",
    },
    "sg13g2": {
        "sg13_lv_nmos": None,
        "sg13_lv_pmos": None,
        "sg13_hv_nmos": "hv",
        "sg13_hv_pmos": "hv",
    },
    "sg13cmos5l": {
        "sg13_lv_nmos": None,
        "sg13_lv_pmos": None,
        "sg13_hv_nmos": "hv",
        "sg13_hv_pmos": "hv",
    },
    "sky130": {
        "sky130_fd_pr__nfet_01v8": None,
        "sky130_fd_pr__pfet_01v8": None,
        "sky130_fd_pr__nfet_05v0_nvt": "nvt",
        "sky130_fd_pr__nfet_g5v0d10v5": "hvi",
        "sky130_fd_pr__pfet_g5v0d10v5": "hvi",
        "sky130_fd_pr__nfet_01v8_lvt": "lvt",
        "sky130_fd_pr__pfet_01v8_lvt": "lvt",
        "sky130_fd_pr__pfet_01v8_hvt": "hvt",
        "sky130_fd_pr__special_nfet_01v8": None,
        "sky130_fd_pr__special_pfet_01v8_hvt": "hvt",
    },
}


def _flavours(deck: str) -> dict[str, str | None]:
    return {
        name: mos_flavour_for_subckt(name) for name in build_subckt_to_class_map(deck)
    }


@pytest.mark.parametrize("deck", sorted(_EXPECTED_FLAVOURS))
def test_ldmos_names_resolve_to_their_own_flavour_only(deck):
    """`pfet_10v0_asym` -> `10v0_asym_p`, `nfet_10v0_asym` -> `10v0_asym_n`;
    no other curated name's resolution moves."""
    assert _flavours(deck) == _EXPECTED_FLAVOURS[deck]


def test_ldmos_class_maps_and_bindings_still_resolve_both_names():
    deck = get_extraction_deck("gf180mcu")
    assert build_subckt_to_class_map("gf180mcu")["pfet_10v0_asym"] == "pfet"
    assert build_subckt_to_class_map("gf180mcu")["nfet_10v0_asym"] == "nfet"
    known = known_mos_subckt_names()
    assert known["pfet_10v0_asym"] == ("gf180mcu", "pfet")
    assert known["nfet_10v0_asym"] == ("gf180mcu", "nfet")
    bindings = resolve_device_bindings("gf180mcu", "gf180mcuD", deck)
    assert bindings["nfet"].flavour_subckts == {
        "06v0": "nfet_06v0",
        "06v0_nvt": "nfet_06v0_nvt",
        "10v0_asym_n": "nfet_10v0_asym",
    }
    assert bindings["pfet"].flavour_subckts == {
        "06v0": "pfet_06v0",
        "10v0_asym_p": "pfet_10v0_asym",
    }


@pytest.mark.parametrize(
    ("model", "pins", "nodes", "device_class"),
    [
        (*_NMOS, "nfet__10v0_asym_n"),
        (*_PMOS, "pfet__10v0_asym_p"),
    ],
)
def test_ldmos_reference_conversion_names_each_own_flavour(
    model, pins, nodes, device_class
):
    text = convert_reference_netlist(
        f".subckt TOP {pins}\nX1 {nodes} {model} L=0.5u W=1u\n.ends\n",
        deck="gf180mcu",
        mos_flavour_classes=True,
    ).text
    cards = [line.split() for line in text.splitlines() if line[:1] == "M"]
    assert [card[5] for card in cards] == [device_class]


def _lvs(tmp_path: Path, kind: str, model: str, pins: str, nodes: str, options):
    gds = _write_gds(make_ldmos_layout(kind), tmp_path / f"ldmos_{kind}.gds")
    ref = tmp_path / "ref.spice"
    ref.write_text(f".subckt TOP {pins}\nXdut {nodes} {model} L=0.5u W=1u\n.ends\n")
    request = {
        "layout": {"file": gds, "deck": "gf180mcu", "top": "TOP"},
        "reference": {
            "netlist": str(ref),
            "top": "TOP",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": options,
    }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("kind", ["n", "p"])
@pytest.mark.parametrize("compare_mos_flavour", [False, True])
def test_ldmos_layout_matches_its_own_reference(tmp_path, kind, compare_mos_flavour):
    """`compare_mos_flavour: true` compares the reference's flavour class
    against the layout's own, so a correct LDMOS pair still matches."""
    model, pins, nodes = _NMOS if kind == "n" else _PMOS
    report = _lvs(
        tmp_path, kind, model, pins, nodes, {"compare_mos_flavour": compare_mos_flavour}
    )
    assert report["status"] == "match", report["mismatches"]


def test_ldmos_swapped_flavour_reference_is_still_a_mismatch(tmp_path):
    """A PMOS LDMOS layout against the NMOS LDMOS model is a mismatch with the
    option on (the guard is not weakened by the fix)."""
    model, pins, nodes = _NMOS
    report = _lvs(tmp_path, "p", model, pins, nodes, {"compare_mos_flavour": True})
    assert report["status"] == "mismatch"
    layout_classes = {
        m["device"]["class"]
        for m in report["mismatches"]
        if m["severity"] == "error"
        and m["category"] == "device.unmatched"
        and (m.get("device") or {}).get("layout") is not None
    }
    assert layout_classes == {"pfet__10v0_asym_p"}
    reference_classes = {
        m["device"]["class"]
        for m in report["mismatches"]
        if m["severity"] == "error"
        and m["category"] == "device.unmatched"
        and (m.get("device") or {}).get("reference") is not None
    }
    assert reference_classes == {"NFET__10V0_ASYM_N"}


@pytest.mark.parametrize(("kind", "regular"), [("n", "nfet_06v0"), ("p", "pfet_06v0")])
def test_ldmos_against_regular_6v_reference_only_mismatches_with_option(
    tmp_path, kind, regular
):
    """Same base class, different flavour: the regular 6 V model matches the
    LDMOS layout only while the flavour is unchecked."""
    _, pins, nodes = _NMOS if kind == "n" else _PMOS
    plain = _lvs(tmp_path, kind, regular, pins, nodes, {"compare_mos_flavour": False})
    assert plain["status"] == "match", plain["mismatches"]
    guarded = _lvs(tmp_path, kind, regular, pins, nodes, {"compare_mos_flavour": True})
    assert guarded["status"] == "mismatch"
    assert any(m["category"] == "device.unmatched" for m in guarded["mismatches"])
