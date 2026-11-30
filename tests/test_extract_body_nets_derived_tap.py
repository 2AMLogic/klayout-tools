"""Derived well-/substrate-tap body-net resolution: gf180mcu (issue #1084),
sg13g2 (issue #1273) and sg13cmos5l (issue #1414) all draw no distinct `tap`
layer at all, so `tap_nplus`/`tap_pplus` let each deck derive an equivalent
well-/substrate-tie region from its own already-declared n-/p-implant layers
(`Nplus`/`Pplus` over `Comp`; `nSD`/`pSD` over `Activ`) -- mirroring the
sky130 `tap.drawing` tests in `tests/test_extract_body_nets_sky130.py`
(issue #490), one per acceptance-criterion case: well-tie resolution,
substrate-tie resolution, no-tie fallback (additive-only guarantee), and a
straddling tie extracting without error.

The three decks' fixtures are shape-for-shape identical once their layer
numbers are mapped (`tests/helpers/extract_inverter_fixtures.py`), and their
assertions are identical full stop, so the four cases run once per deck from
one parameterized table instead of three copy-pasted modules. Each id is the
`run_extract` deck name and doubles as the `-k <id>` selector.

Split out of `tests/test_extract.py` (issue #5596) as three per-deck mirror
modules. Per-island substrate scoping on gf180mcu (issue #1128) is in
`tests/test_extract_body_nets_isolated_region.py`; the two sg13g2 parasitics
tests that reuse the same fixture live in
`tests/test_extract_sg13g2_parasitics.py`.
"""

from __future__ import annotations

import pytest

from helpers.extract_inverter_fixtures import (
    _make_gf180mcu_inverter_layout,
    _make_sg13cmos5l_inverter_layout,
    _make_sg13g2_inverter_layout,
)
from klayout_tools.extract import run_extract
from test_extract import _write_gds

#: One `(deck name, fixture builder)` per derived-tap deck; each builder
#: lives in `tests/helpers/extract_inverter_fixtures.py`. The id is the
#: `run_extract` deck name and doubles as the `-k <id>` selector.
_DERIVED_TAP_DECKS = (
    # `Nplus`/`Pplus` over `Comp` (issue #1084)
    pytest.param("gf180mcu", _make_gf180mcu_inverter_layout, id="gf180mcu"),
    # `nSD`/`pSD` over `Activ` (issue #1273), and cmos5l's sibling (issue #1414)
    pytest.param("sg13g2", _make_sg13g2_inverter_layout, id="sg13g2"),
    pytest.param("sg13cmos5l", _make_sg13cmos5l_inverter_layout, id="sg13cmos5l"),
)


@pytest.mark.parametrize(("process", "make_inverter"), _DERIVED_TAP_DECKS)
def test_pmos_body_resolves_to_drawn_well_tap_net(tmp_path, process, make_inverter):
    """An n-implant-over-active well tie drawn inside the n-well and
    contacted up to a labelled net is the PMOS body terminal's real net --
    not an anonymous `$n` net (the derived counterpart of sky130's
    `tap.drawing` mechanism from issue #490). The NMOS body is unaffected
    (no substrate tie drawn in this fixture), and the floating-PMOS-body
    warning (`unbiased_pmos_body_nets[]`) no longer fires."""
    path = _write_gds(
        make_inverter(well_tap_label="WTIE"),
        tmp_path / "inv.gds",
    )
    report = run_extract(path, process, output=str(tmp_path / "inv.spice"))

    devices = report["devices"]
    nfet = next(d for d in devices if d["class"] == "nfet")
    pfet = next(d for d in devices if d["class"] == "pfet")
    assert pfet["nets"]["b"] == "WTIE"
    assert nfet["nets"]["b"] == "vsubs"

    assert report["unbiased_pmos_body_nets"] == []
    assert not any("no DC bias path" in warning for warning in report["warnings"])


@pytest.mark.parametrize(("process", "make_inverter"), _DERIVED_TAP_DECKS)
def test_nmos_body_resolves_to_drawn_substrate_tap_net(
    tmp_path, process, make_inverter
):
    """A p-implant-over-active substrate tie drawn outside every n-well and
    contacted up to a labelled net is the NMOS body terminal's real net --
    not the deck's synthesized `vsubs` global. The PMOS body is unaffected
    (no well tie drawn in this fixture) -- still an anonymous, floating net,
    exactly as it was before the derived-tap fix."""
    path = _write_gds(
        make_inverter(substrate_tap_label="STIE"),
        tmp_path / "inv.gds",
    )
    report = run_extract(path, process, output=str(tmp_path / "inv.spice"))

    devices = report["devices"]
    nfet = next(d for d in devices if d["class"] == "nfet")
    pfet = next(d for d in devices if d["class"] == "pfet")
    assert nfet["nets"]["b"] == "STIE"
    assert pfet["nets"]["b"].startswith("\\$")

    # The synthesized global name never shows up: the tie's own real net
    # fully absorbs the (otherwise-empty) global net.
    net_names = {n["name"] for n in report["nets"]}
    assert "STIE" in net_names
    assert "vsubs" not in net_names


@pytest.mark.parametrize(("process", "make_inverter"), _DERIVED_TAP_DECKS)
def test_nmos_body_falls_back_to_substrate_global_without_tap(
    tmp_path, process, make_inverter
):
    """No drawn tie at all: both bodies fall back to exactly the pre-fix
    behaviour -- the NMOS body terminal ties to the deck's synthesized
    `vsubs` global, and the PMOS body terminal is a floating, anonymous net
    that still fires the `unbiased_pmos_body_nets[]`/`warnings[]` signal --
    the additive-capability guarantee each deck's acceptance criteria
    require for a layout that draws no tie."""
    path = _write_gds(make_inverter(), tmp_path / "inv.gds")
    report = run_extract(path, process, output=str(tmp_path / "inv.spice"))

    devices = report["devices"]
    nfet = next(d for d in devices if d["class"] == "nfet")
    pfet = next(d for d in devices if d["class"] == "pfet")
    assert nfet["nets"]["b"] == "vsubs"
    assert pfet["nets"]["b"].startswith("\\$")

    assert report["unbiased_pmos_body_nets"] == [
        {"device": pfet["name"], "net": pfet["nets"]["b"]}
    ]
    assert any("no DC bias path" in warning for warning in report["warnings"])


@pytest.mark.parametrize(("process", "make_inverter"), _DERIVED_TAP_DECKS)
def test_tap_straddling_nwell_boundary_extracts_without_error(
    tmp_path, process, make_inverter
):
    """A single drawn tie shape straddling the n-well boundary -- half
    covered by the n-implant *inside* the well (a well tie), half covered by
    the p-implant *outside* it (a substrate tie), physically one connected
    active conductor -- is a real electrical short in silicon. Confirms the
    well/substrate derivation handles this without raising and without
    silently dropping or double-counting the geometry: because the two
    halves are genuinely one connected shape, both device bodies land on the
    *same* net (the tie's own label), correctly reflecting the short a real
    straddling tie would draw in silicon -- mirroring
    `test_sky130_tap_straddling_nwell_boundary_extracts_without_error`."""
    layout = make_inverter(straddle_tap_label="STRADDLE")

    path = _write_gds(layout, tmp_path / "straddle.gds")
    report = run_extract(path, process, output=str(tmp_path / "straddle.spice"))

    devices = report["devices"]
    nfet = next(d for d in devices if d["class"] == "nfet")
    pfet = next(d for d in devices if d["class"] == "pfet")
    assert nfet["nets"]["b"] is not None
    assert pfet["nets"]["b"] is not None
    assert nfet["nets"]["b"] == pfet["nets"]["b"] == "STRADDLE"
