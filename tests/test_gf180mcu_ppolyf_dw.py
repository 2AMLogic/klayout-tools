"""gf180mcu high-sheet-rho poly resistors inside DNWELL (issue #8355).

With `consider_dn_dw_features=true` the foundry runset derives
`ppolyf_u[_6p0]_dw_h = poly2.and(res_mk).and(dnwell).and(resistor)...` (no
SAB) and extracts it as `ppolyf_u_<n>k[_6p0]_dw` with `'W' => dnwell`, the
well that `ntap_dw = ncomp.not(lvpwell).and(dnwell).not(res_mk)` contacts.
The outside-well bodies are `.not(dnwell)`. A body crossing the well edge
leaves two one-head fragments, and the runset extracts neither.

Before #8355 the curated deck subtracted DNWELL from the outside entries
only. A fully enclosed body extracted nothing, and a crossing body extracted
as a shortened substrate resistor (750 or 500 ohm instead of 1,000 ohm).
These tests pin the class, R, count and A/B/W connectivity of each case,
the separate/bridged-well and tap-mask controls, LVS, and the converter and
writer inventories. Nets are compared through the terminals they connect,
so anonymous net numbering can change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.gf180mcu_ppolyf_dw import (
    FLAVOURS,
    RHO,
    Cell,
    boundary_gds,
    dw_class,
    enclosed_gds,
    extract,
    pins,
    resistors,
)
from klayout_tools.decks import get_extraction_deck
from klayout_tools.pdk_models import known_device_subckt_names, resolve_device_bindings

# --------------------------------------------------------------------------- #
# Extraction: class, R and terminals of an enclosed body
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("poly_res", FLAVOURS)
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_enclosed_body_extracts_dw_class_with_w_on_the_well(
    tmp_path: Path, poly_res: str, dualgate: bool
) -> None:
    """AC1: one `_dw`/`_6p0_dw` resistor at the selected sheet rho, A/B on the
    contacted heads and W on the tapped DNWELL net, not the substrate."""
    gds = enclosed_gds(tmp_path / "res.gds", (dualgate,))
    report = extract(gds, tmp_path, poly_res)

    assert report["device_counts"] == {dw_class(poly_res, dualgate, True): 1}
    (device,) = resistors(report)
    assert device["params"]["r_ohm"] == pytest.approx(RHO[poly_res])
    assert {device["nets"]["a"], device["nets"]["b"]} == {"RA", "RB"}
    assert device["nets"]["w"] == "W1"
    substrate = get_extraction_deck("gf180mcu").substrate_net
    assert device["nets"]["w"] != substrate


@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_enclosed_body_needs_no_sab(tmp_path: Path, dualgate: bool) -> None:
    """The `_dw` derivation has no `.and(sab)`: removing SAB keeps the device."""
    gds = enclosed_gds(tmp_path / "res.gds", (dualgate,), sab=False)
    report = extract(gds, tmp_path)
    assert report["device_counts"] == {dw_class("1k", dualgate, True): 1}


def test_untapped_well_is_still_the_w_net_not_the_substrate(tmp_path: Path) -> None:
    """Without a tap the well is an anonymous net of its own."""
    cell = Cell()
    cell.resistor(0.0, pins(0), False)
    cell.enclosing_well(0.0, None)
    report = extract(cell.write(tmp_path / "res.gds"), tmp_path)
    (device,) = resistors(report)
    substrate = get_extraction_deck("gf180mcu").substrate_net
    assert device["nets"]["w"] not in {substrate, "RA", "RB"}


# --------------------------------------------------------------------------- #
# Extraction: DNWELL boundary sweep at 1k
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("edge", ["outside", "touching"])
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_well_outside_or_touching_keeps_the_substrate_resistor(
    tmp_path: Path, edge: str, dualgate: bool
) -> None:
    """AC2: a well beside the body, or touching its edge, leaves the existing
    1,000 ohm substrate resistor and its device record unchanged."""
    report = extract(boundary_gds(tmp_path / "res.gds", edge, dualgate), tmp_path)
    plain = Cell()
    plain.resistor(0.0, pins(0), dualgate)
    baseline = extract(plain.write(tmp_path / "plain.gds"), tmp_path)

    assert report["device_counts"] == {dw_class("1k", dualgate, False): 1}
    (device,) = resistors(report)
    (expected,) = resistors(baseline)
    assert device["params"] == expected["params"]
    assert device["nets"] == expected["nets"]


@pytest.mark.parametrize("edge", ["in_1um", "in_2um"])
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_well_edge_crossing_the_body_extracts_no_resistor(
    tmp_path: Path, edge: str, dualgate: bool
) -> None:
    """AC2: an edge 1 um or 2 um into the body suppresses both the outside and
    the inside class, as the runset's one-head fragments do; the shortened
    750/500 ohm substrate resistor is gone and the marker warning names it."""
    report = extract(boundary_gds(tmp_path / "res.gds", edge, dualgate), tmp_path)
    assert resistors(report) == []
    assert any("110/5" in w and "claimed by no" in w for w in report["warnings"])


# --------------------------------------------------------------------------- #
# Extraction: separate vs bridged wells, tap masks
# --------------------------------------------------------------------------- #


def _nets_by_class(report: dict) -> dict[str, dict[str, str]]:
    return {d["class"]: d["nets"] for d in resistors(report)}


def test_separate_wells_give_two_w_nets(tmp_path: Path) -> None:
    """AC3: a 3.3 V and a Dualgate body in separate wells: both classes, four
    distinct signal nets and two distinct W nets, each on its own tap."""
    report = extract(enclosed_gds(tmp_path / "sep.gds", (False, True)), tmp_path)
    nets = _nets_by_class(report)
    low, high = nets[dw_class("1k", False, True)], nets[dw_class("1k", True, True)]
    signals = {low["a"], low["b"], high["a"], high["b"]}
    assert signals == {"RA", "RB", "RC", "RD"}
    assert (low["w"], high["w"]) == ("W1", "W2")


def test_bridged_wells_share_one_w_net(tmp_path: Path) -> None:
    """AC3: adding only a DNWELL bridge puts both W terminals on one net and
    keeps the four signal nets distinct."""
    gds = enclosed_gds(tmp_path / "bridge.gds", (False, True), bridge=True)
    nets = _nets_by_class(extract(gds, tmp_path))
    low, high = nets[dw_class("1k", False, True)], nets[dw_class("1k", True, True)]
    assert len({low["a"], low["b"], high["a"], high["b"]}) == 4
    assert low["w"] == high["w"]
    assert set(low["w"].split("|")) == {"W1", "W2"}  # one net, both taps


@pytest.mark.parametrize(
    ("mask", "tapped"),
    [
        (None, True),
        ((204, 0), False),  # LVPWELL: not an ntap_dw
        ((110, 5), False),  # RES_MK: not an ntap_dw
        ((21, 0), True),  # Nwell: still an ntap_dw
    ],
    ids=["none", "lvpwell", "res_mk", "nwell"],
)
def test_tap_mask_controls_follow_the_runset(
    tmp_path: Path, mask: tuple[int, int] | None, tapped: bool
) -> None:
    """The maintainer's single-mask controls: only the foundry's
    `ncomp.not(lvpwell).and(dnwell).not(res_mk)` tap names the well."""
    gds = enclosed_gds(tmp_path / "tap.gds", (False,), mask=mask)
    (device,) = resistors(extract(gds, tmp_path))
    assert (device["nets"]["w"] == "W1") is tapped


# --------------------------------------------------------------------------- #
# Deck, converter and writer inventories
# --------------------------------------------------------------------------- #


_DW_NAMES = tuple(
    dw_class(v, dualgate, True) for v in FLAVOURS for dualgate in (False, True)
)


def test_deck_declares_four_poly_res_families() -> None:
    names = {
        r.name: [f.name for f in r.flavours]
        for r in get_extraction_deck("gf180mcu").resistors
        if r.flavour_option == "poly_res"
    }
    assert names == {
        dw_class("1k", dg, inside): [dw_class(v, dg, inside) for v in FLAVOURS]
        for dg in (False, True)
        for inside in (False, True)
    }


def test_converter_ingests_every_dw_name_with_geometry() -> None:
    known = known_device_subckt_names()
    for name in _DW_NAMES:
        deck_name, lookup = known[name]
        assert deck_name == "gf180mcu"
        assert lookup.kind == "resistor"
        assert lookup.device_class == name
        assert (lookup.length_param, lookup.width_param) == ("r_length", "r_width")


@pytest.mark.parametrize("poly_res", FLAVOURS)
def test_writer_binds_no_dw_model(poly_res: str) -> None:
    """`sm141064.ngspice` declares none of the six names, so the simulation
    writer must not bind them; the outside-well classes stay bound."""
    deck = get_extraction_deck("gf180mcu", {"poly_res": poly_res})
    bound = set(resolve_device_bindings("gf180mcu", "gf180mcu", deck))
    assert bound.isdisjoint(_DW_NAMES)
    assert dw_class(poly_res, False, False) in bound
