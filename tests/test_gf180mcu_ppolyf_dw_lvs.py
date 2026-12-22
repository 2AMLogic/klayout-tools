"""LVS and native-runset checks for gf180mcu DNWELL poly resistors (#8355).

The layouts come from `helpers/gf180mcu_ppolyf_dw.py`; extraction-only checks
live in `test_gf180mcu_ppolyf_dw.py`. References are `subckt-call` netlists
with no `device_map`, top-level pins anchored by name and `R` compared. The
native cross-checks run the GF180MCU-D foundry runset on the same GDS bytes
with `net_only=true` and `consider_dn_dw_features=true`, and skip without a
`klayout` binary and a gf180mcuD install.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ppolyf_dw import (
    EDGES,
    FLAVOURS,
    NATIVE_DECK,
    PITCH_UM,
    SIDE_UM,
    Cell,
    boundary_gds,
    box,
    dw_class,
    enclosed_gds,
    extract,
    pins,
    resistors,
    run_native,
)
from klayout_tools.decks import get_extraction_deck
from klayout_tools.lvs import run_lvs

NEEDS_NATIVE = pytest.mark.skipif(
    NATIVE_DECK is None, reason="needs klayout + a gf180mcuD install"
)


# --------------------------------------------------------------------------- #
# LVS
# --------------------------------------------------------------------------- #


def _lvs(
    tmp_path: Path,
    gds: str,
    cards: list[tuple[str, str, str, str]],
    poly_res: str = "1k",
    length_um: float = SIDE_UM,
    pins: tuple[str, ...] | None = None,
) -> dict:
    """`klt lvs` against a subckt-call reference of `(a, b, w, class)` cards
    with no `device_map`, top-level pins anchored by name and R compared.
    `pins` defaults to every net the cards name."""
    if pins is None:
        pins = tuple(sorted({net for card in cards for net in card[:3]}))
    lines = [
        f"XR{i} {a} {b} {w} {cls} r_width={SIDE_UM}e-6 r_length={length_um}e-6 m=1"
        for i, (a, b, w, cls) in enumerate(cards)
    ]
    ref = tmp_path / "ref.spice"
    ref.write_text(f".subckt RES {' '.join(pins)}\n" + "\n".join(lines) + "\n.ends\n")
    request = {
        "layout": {
            "file": gds,
            "deck": "gf180mcu",
            "deck_options": {"poly_res": poly_res},
        },
        "reference": {
            "netlist": str(ref),
            "top": "RES",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": {
            "anchor_top_level_pins": True,
            "compare_parameters": {cls: ["R"] for *_, cls in cards},
        },
    }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("poly_res", FLAVOURS)
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_dw_reference_matches_its_layout(
    tmp_path: Path, poly_res: str, dualgate: bool
) -> None:
    """AC4: each `_dw` name converts with no `device_map` and matches."""
    gds = enclosed_gds(tmp_path / "res.gds", (dualgate,))
    cards = [("RA", "RB", "W1", dw_class(poly_res, dualgate, True))]
    report = _lvs(tmp_path, gds, cards, poly_res)
    assert report["status"] == "match", report["mismatches"]


def test_mixed_base_and_dw_reference_matches(tmp_path: Path) -> None:
    """AC4: a base and a DNWELL resistor at the same sheet rho are different
    geometry, not one unsatisfiable family."""
    cell = Cell()
    cell.resistor(0.0, pins(0), False)
    cell.resistor(PITCH_UM, pins(1), False)
    cell.enclosing_well(PITCH_UM, "W2")
    gds = cell.write(tmp_path / "mix.gds")
    sub = get_extraction_deck("gf180mcu").substrate_net
    cards = [
        ("RA", "RB", sub, dw_class("1k", False, False)),
        ("RC", "RD", "W2", dw_class("1k", False, True)),
    ]
    report = _lvs(tmp_path, gds, cards)
    assert report["status"] == "match", report["mismatches"]
    assert "device.class_family_unsatisfiable" not in report["category_counts"]


_GOOD = ("RA", "RB", "W1")


@pytest.mark.parametrize(
    "card",
    [
        ("RA", "RB", "SUBSTRATE"),  # wrong body: W on the substrate
        ("RA", "W1", "W1"),  # head-to-well short
        ("RA", "RX", "W1"),  # open head
    ],
    ids=["wrong_body", "head_well_short", "open_head"],
)
def test_wiring_controls_are_mismatches(tmp_path: Path, card: tuple) -> None:
    """AC5: from the matching labelled layout, change one reference connection
    and LVS reports a mismatch. The reference keeps its RA/RB/W1 pins."""
    gds = enclosed_gds(tmp_path / "res.gds", (False,))
    sub = get_extraction_deck("gf180mcu").substrate_net
    nets = tuple(sub if n == "SUBSTRATE" else n for n in card)
    assert _lvs(tmp_path, gds, [(*_GOOD, "ppolyf_u_1k_dw")])["status"] == "match"
    report = _lvs(tmp_path, gds, [(*nets, "ppolyf_u_1k_dw")], pins=_GOOD)
    assert report["status"] == "mismatch"


def test_layout_head_to_well_short_is_a_mismatch(tmp_path: Path) -> None:
    """AC5: a routed Metal1 short from head RB to the well tap in the layout,
    against the correctly wired reference."""
    gds_path = tmp_path / "short.gds"
    enclosed_gds(gds_path, (False,))
    layout = kdb.Layout()
    layout.read(str(gds_path))
    top = layout.top_cell()
    top.shapes(layout.layer(34, 0)).insert(box(11.0, 1.8, 14.0, 2.2))
    layout.write(str(gds_path))
    report = _lvs(tmp_path, str(gds_path), [(*_GOOD, "ppolyf_u_1k_dw")])
    assert report["status"] == "mismatch"


@pytest.mark.parametrize(
    ("layout_dualgate", "layout_inside", "ref_dualgate", "ref_inside"),
    [
        (False, True, True, True),  # voltage swap, 3.3 V layout
        (True, True, False, True),  # voltage swap, 6 V layout
        (False, True, False, False),  # isolation swap, DNWELL layout
        (False, False, False, True),  # isolation swap, substrate layout
    ],
    ids=["3v3_as_6v0", "6v0_as_3v3", "dw_as_base", "base_as_dw"],
)
def test_class_swaps_are_mismatches(
    tmp_path: Path,
    layout_dualgate: bool,
    layout_inside: bool,
    ref_dualgate: bool,
    ref_inside: bool,
) -> None:
    """AC5: swapped voltage and inside/outside classes, both directions."""
    cell = Cell()
    cell.resistor(0.0, pins(0), layout_dualgate)
    sub = get_extraction_deck("gf180mcu").substrate_net
    w_net = sub
    if layout_inside:
        cell.enclosing_well(0.0, "W1")
        w_net = "W1"
    gds = cell.write(tmp_path / "res.gds")
    good = _lvs(
        tmp_path,
        gds,
        [("RA", "RB", w_net, dw_class("1k", layout_dualgate, layout_inside))],
    )
    assert good["status"] == "match", good["mismatches"]
    cards = [("RA", "RB", w_net, dw_class("1k", ref_dualgate, ref_inside))]
    assert _lvs(tmp_path, gds, cards)["status"] == "mismatch"


def test_reference_length_is_compared(tmp_path: Path) -> None:
    """Ingestion computes R from `r_length`/`r_width`: doubling the length
    (2,000 ohm) against the 1,000 ohm layout is a mismatch."""
    gds = enclosed_gds(tmp_path / "res.gds", (False,))
    report = _lvs(tmp_path, gds, [(*_GOOD, "ppolyf_u_1k_dw")], length_um=8.0)
    assert report["status"] == "mismatch"


@NEEDS_NATIVE
@pytest.mark.parametrize("poly_res", FLAVOURS)
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_enclosed_body_agrees_with_native_runset(
    tmp_path: Path, poly_res: str, dualgate: bool
) -> None:
    """Same GDS bytes, same `poly_res`: same class and R as the foundry."""
    gds = enclosed_gds(tmp_path / "res.gds", (dualgate,))
    compiled = extract(gds, tmp_path, poly_res)
    native = run_native(gds, poly_res)
    assert native["device_count"] == 1, native["device_counts"]
    (device,) = native["devices"]
    assert device["class"].lower() == dw_class(poly_res, dualgate, True)
    (curated,) = resistors(compiled)
    assert device["params"]["R"] == pytest.approx(curated["params"]["r_ohm"])


@NEEDS_NATIVE
@pytest.mark.parametrize("edge", list(EDGES))
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_boundary_sweep_agrees_with_native_runset(
    tmp_path: Path, edge: str, dualgate: bool
) -> None:
    """The well-edge sweep: same resistor count, class and R as the foundry."""
    gds = boundary_gds(tmp_path / "res.gds", edge, dualgate)
    native = run_native(gds)
    curated = resistors(extract(gds, tmp_path))
    assert native["device_count"] == len(curated)
    for mine, theirs in zip(curated, native["devices"], strict=True):
        assert theirs["class"].lower() == mine["class"]
        assert theirs["params"]["R"] == pytest.approx(mine["params"]["r_ohm"])


def _terminal_nets(devices: list[dict], net_key: str) -> dict[str, tuple]:
    """`{class: ({a, b}, w)}`, with an unlabelled W net reported as `None`."""
    result = {}
    for device in devices:
        nets = {k.lower(): v for k, v in device[net_key].items()}
        w = nets["w"] if nets["w"] and "$" not in nets["w"] else None
        result[device["class"].lower()] = (frozenset((nets["a"], nets["b"])), w)
    return result


@NEEDS_NATIVE
@pytest.mark.parametrize(
    ("bridge", "mask"),
    [
        (False, None),
        (True, None),
        (False, (204, 0)),
        (False, (110, 5)),
        (False, (21, 0)),
    ],
    ids=["separate", "bridged", "tap_lvpwell", "tap_res_mk", "tap_nwell"],
)
def test_well_connectivity_agrees_with_native_runset(
    tmp_path: Path, bridge: bool, mask: tuple[int, int] | None
) -> None:
    """Separate and bridged wells and the single tap masks: the foundry and
    the curated deck put A/B and W on the same labelled nets."""
    gds = enclosed_gds(tmp_path / "res.gds", (False, True), bridge=bridge, mask=mask)
    native = _terminal_nets(run_native(gds)["devices"], "nets")
    curated = _terminal_nets(resistors(extract(gds, tmp_path)), "nets")
    assert native == curated
