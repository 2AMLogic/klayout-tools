"""Layouts ``--on-resistance-*`` must not mismodel (issue #12011): third-net
branches, routing through open devices, idle classes, boundary contacts and
numerical failures."""

from __future__ import annotations

import json

import pytest

from _on_resistance_support import (
    CHANNEL,
    DIFF,
    LI1,
    LICON,
    LVTN,
    NSDM,
    NWELL,
    PAD_PORTS,
    POLY,
    PSDM,
    _by,
    _codes,
    _Draw,
    _measure,
    _one_finger,
    _pads,
    _refused,
    switch_array,
)
from helpers.parasitics_file_fixtures import curated_document, write_file


def _branch(tap_y):
    """One finger from S to D, then one per ``tap_y`` from the S rail to a
    third net X, each on its own diffusion."""
    draw = _Draw()
    draw.finger()
    top = max(tap_y) + 900
    draw.rect(LI1, 100, 100, 400, top)
    draw.rect(LI1, 1200, 100, 1500, 900)
    for y in tap_y:
        draw.finger(y=y)
    draw.rect(LI1, 1200, min(tap_y) + 100, 1500, top)
    draw.label(67, "S", 250, 200)
    draw.label(67, "D", 1350, 200)
    draw.label(67, "X", 1350, min(tap_y) + 200)
    return draw


def test_a_third_net_branch_along_one_port_rail_is_refused(tmp_path):
    """Two channels tap the S rail far apart and meet on X: with them on,
    current can bypass the rail through X."""
    block = _measure(tmp_path, _branch((2000, 21000)).layout)
    _refused(block, "series_channels_unsupported")

    one = _measure(tmp_path, _branch((2000,)).layout)
    assert one["status"] == "ok"
    assert one["open_channels"] == {"unselected": 0, "dead_end": 1}


def _gated_diffusion():
    """Two fingers in series on one diffusion, contacted at both ends and, for
    the middle region, once."""
    draw = _Draw()
    draw.rect(DIFF, 0, 2000, 2600, 3000)
    draw.rect(NSDM, -150, 1850, 2750, 3150)
    for x in (700, 1700):
        draw.rect(POLY, x, 1800, x + 200, 3200)
    for x in (250, 1300, 2350):
        draw.cut(LICON, x, 2500)
    return draw


def test_third_net_channels_on_one_stripe_are_dead_ends(tmp_path):
    """Both channels to X leave the same S stripe, so X carries no current."""
    draw = _gated_diffusion()
    draw.finger()
    draw.rect(LI1, 100, 100, 400, 900)
    draw.rect(LI1, 1200, 100, 1500, 2700)  # S, down to the middle region
    draw.rect(LI1, 100, 2300, 400, 3500)
    draw.rect(LI1, 2200, 2300, 2500, 3500)
    draw.rect(LI1, 100, 3300, 2500, 3500)
    draw.label(67, "D", 250, 200)
    draw.label(67, "S", 1350, 200)
    draw.label(67, "X", 1300, 3400)
    ports = (
        "name=A,net=S,layer=metal0,box=1.2:0.1:1.5:0.9",
        "name=B,net=D,layer=metal0,box=0.1:0.1:0.4:0.9",
    )

    block = _measure(tmp_path, draw.layout, ports=ports)

    assert block["status"] == "ok", block["diagnostics"]
    assert block["open_channels"] == {"unselected": 0, "dead_end": 2}


def _two_pads_on_open_diffusion(implant, marker, far_cut=LICON):
    """A selected nfet from S to D, and a second device off the selection whose
    source diffusion alone joins S's pad to a second li1 pad."""
    draw = _Draw()
    draw.finger()
    draw.rect(DIFF, 0, 2000, 1600, 3000)
    draw.rect(implant, -150, 1850, 1750, 3150)
    draw.rect(marker, -200, 1800, 1800, 3200)
    draw.rect(POLY, 700, 1800, 900, 3200)
    draw.cut(LICON, 250, 2200)
    draw.cut(far_cut, 250, 2800)
    draw.rect(LI1, 100, 100, 400, 2350)
    draw.rect(LI1, 100, 2650, 400, 2900)
    draw.rect(LI1, 1200, 100, 1500, 900)
    draw.label(67, "S", 250, 200)
    draw.label(67, "D", 1350, 200)
    return draw


FAR_PAD = "name=A,net=S,layer=metal0,box=0.1:2.65:0.4:2.9"


def test_diffusion_beside_an_open_channel_is_still_routing(tmp_path):
    layout = _two_pads_on_open_diffusion(NSDM, LVTN).layout

    far = _measure(tmp_path, layout, ports=(FAR_PAD, PAD_PORTS[1]))

    assert far["status"] == "ok", far["diagnostics"]
    (channel,) = far["channels"]
    assert channel["count"] == 1
    assert far["open_channels"] == {"unselected": 1, "dead_end": 0}
    # Both source contacts of the open device, then both of the selected one.
    assert far["contributions_ohm"]["cuts"] == pytest.approx(400.0)
    assert "passive_diffusion_omitted" not in _codes(far)


def test_passive_diffusion_without_contact_data_is_named(tmp_path):
    """The pfet is not selected and sky130 does not price its contacts."""
    layout = _two_pads_on_open_diffusion(PSDM, NWELL).layout

    near = _measure(tmp_path, layout)
    far = _measure(tmp_path, layout, ports=(FAR_PAD, PAD_PORTS[1]))

    assert near["status"] == "ok", near["diagnostics"]
    assert near["resistance_ohm"] == pytest.approx(1200.0)
    _refused(far, "ports_disconnected")
    for block in (near, far):
        (omitted,) = [
            d for d in block["diagnostics"] if d["code"] == "passive_diffusion_omitted"
        ]
        assert omitted["detail"] == {"net": "S", "role": "pfet_sd", "count": 1}


def test_idle_class_prices_its_passive_diffusion(tmp_path):
    layout = _two_pads_on_open_diffusion(PSDM, NWELL).layout
    block = _measure(
        tmp_path,
        layout,
        ports=(FAR_PAD, PAD_PORTS[1]),
        channels=(CHANNEL, "class=pfet,ohm_um=9000,contact_ohm=250"),
    )
    assert block["status"] == "ok", block["diagnostics"]
    idle = _by(block["channels"], "class")["pfet"]
    assert (idle["count"], idle["contact_ohm_per_cut"], idle["contact_source"]) == (
        0,
        250,
        "caller",
    )
    cut = _by(block["cuts"], "lower")["pfet_sd"]
    assert cut["count"] == 2
    assert cut["resistance_ohm"] == pytest.approx(500.0)
    assert "passive_diffusion_omitted" not in _codes(block)


def test_idle_and_participating_classes_must_agree_on_contact_price(tmp_path):
    layout = _two_pads_on_open_diffusion(NSDM, LVTN).layout
    block = _measure(
        tmp_path,
        layout,
        channels=(CHANNEL, "class=nfet_lvt,ohm_um=3000,contact_ohm=50"),
    )
    _refused(block, "conflicting_contact_resistance")


def test_a_requested_class_with_no_finger_between_the_ports(tmp_path):
    draw = _one_finger()
    draw.finger(y=2000)
    draw.rect(LVTN, -200, 1800, 1800, 3200)
    draw.rect(LI1, 100, 2100, 400, 2900)
    draw.rect(LI1, 1200, 2100, 1500, 2900)
    draw.label(67, "X", 250, 2200)
    draw.label(67, "Y", 1350, 2200)
    lvt = "class=nfet_lvt,ohm_um=3000,contact_ohm=100"

    block = _measure(tmp_path, draw.layout, channels=(CHANNEL, lvt))

    assert block["status"] == "ok", block["diagnostics"]
    assert block["resistance_ohm"] == pytest.approx(1200.0)
    idle = _by(block["channels"], "class")["nfet_lvt"]
    assert (idle["count"], idle["total_width_um"], idle["resistance_ohm"]) == (0, 0, 0)
    assert idle["peak_current_a"] is None
    assert idle["peak_current_density_a_per_um"] is None
    assert idle["peak_at_um"] is None


def test_contacts_flush_with_the_outline_are_contacts(tmp_path):
    draw = _Draw()
    draw.rect(DIFF, 0, 0, 1600, 1000)
    draw.rect(NSDM, -150, -150, 1750, 1150)
    draw.rect(POLY, 700, -200, 900, 1200)
    for x in (85, 1515):
        draw.cut(LICON, x, 500)
    draw.rect(LI1, 0, 100, 300, 900)
    draw.rect(LI1, 1300, 100, 1600, 900)
    draw.label(67, "S", 150, 200)
    draw.label(67, "D", 1450, 200)
    ports = (
        "name=A,net=S,layer=metal0,box=0:0.1:0.3:0.9",
        "name=B,net=D,layer=metal0,box=1.3:0.1:1.6:0.9",
    )

    block = _measure(tmp_path, draw.layout, ports=ports)

    assert block["resistance_ohm"] == pytest.approx(1200.0)
    assert "uncontacted_diffusion" not in _codes(block)


def _six_fingers():
    return switch_array.switch_array(6), switch_array.ports(6)


def _finger_of_width(width):
    draw = _Draw()
    draw.finger(width=width)
    _pads(draw)
    return draw.layout, PAD_PORTS


@pytest.mark.parametrize(
    ("build", "extra", "code"),
    [
        # 1200 ohm at this current is past the largest float.
        (lambda: _finger_of_width(1000), {"current_a": 1e308}, "non_finite_result"),
        (
            _six_fingers,
            {"channels": ["class=nfet,ohm_um=1e30,contact_ohm=100"]},
            "dissipation_balance_failed",
        ),
        # The channel resistance of a 2 um finger underflows to zero.
        (
            lambda: _finger_of_width(2000),
            {"channels": ["class=nfet,ohm_um=5e-324,contact_ohm=0"]},
            "non_finite_result",
        ),
        (
            lambda: _finger_of_width(2000),
            {"channels": ["class=nfet,ohm_um=5e-324,contact_ohm=100"]},
            "non_finite_result",
        ),
        # Both 100 ohm contacts carry the injected current, but the drop
        # across the series channel is below voltage resolution.
        (
            lambda: _finger_of_width(2000),
            {"channels": ["class=nfet,ohm_um=1e-20,contact_ohm=100"]},
            "current_balance_failed",
        ),
    ],
    ids=[
        "overflow",
        "unbalanced",
        "zero",
        "zero-with-contacts",
        "lost-channel-current",
    ],
)
def test_numerical_failures_keep_the_unsupported_shape(tmp_path, build, extra, code):
    layout, ports = build()

    block = _measure(tmp_path, layout, ports=ports, **extra)

    json.dumps(block, allow_nan=False)
    assert block["status"] == "unsupported"
    assert code in _codes(block), block["diagnostics"]
    for key in ("resistance_ohm", "voltage_v", "contributions_ohm", "balance"):
        assert block[key] is None
    assert block["network"] is None and block["open_channels"] is None
    assert block["channels"] == block["conductors"] == block["cuts"] == []


def test_positive_contact_collapsed_by_the_mesh_has_an_unresolved_peak(tmp_path):
    block = _measure(
        tmp_path,
        _one_finger().layout,
        channels=["class=nfet,ohm_um=1000,contact_ohm=1e-10"],
    )
    assert block["status"] == "ok", block["diagnostics"]
    (cut,) = block["cuts"]
    assert cut["ohm_per_cut"] == 1e-10 and cut["count"] == 2
    assert cut["peak_current_a"] is None and cut["peak_at_um"] is None
    reason = _by(block["unresolved_loads"], "element")[cut["cut"]]["reason"]
    assert "mesh" in reason and "ideal" in reason


def _poly_strap(*, active, cut):
    """Two li1 pads connected by a poly strap and a much longer li1 detour."""
    draw = _one_finger()
    for y in (500, 5500):
        draw.rect(LI1, -40500, y - 100, -2900, y + 100)
        draw.rect(LI1, -3350, y - 150, -2850, y + 150)
        draw.cut(LICON, -3100, y)
    draw.rect(LI1, -40500, 400, -40300, 5600)
    draw.rect(LI1, -3200, 350, 300, 650)  # near pad to the selected source
    draw.rect(POLY, -3250, 300, -2950, 4000 if cut else 5700)
    if cut:
        draw.rect(POLY, -3250, 4200, -2950, 5700)
    if active:
        draw.rect(DIFF, -3900, 2200, -2100, 3200)
        draw.rect(NSDM, -4000, 2100, -2000, 3300)
        draw.rect(LVTN, -4100, 2000, -1900, 3400)
    return draw.layout


def test_poly_strap_conducts_across_an_open_mos_gate(tmp_path):
    ports = ("name=A,net=S,layer=metal0,box=-3.35:5.35:-2.85:5.65", PAD_PORTS[1])
    intact, no_gate, severed = [
        _measure(tmp_path, _poly_strap(active=active, cut=cut), ports=ports)
        for active, cut in [(True, False), (False, False), (True, True)]
    ]
    for block in (intact, no_gate, severed):
        assert block["status"] == "ok", block["diagnostics"]
    assert intact["resistance_ohm"] == pytest.approx(no_gate["resistance_ohm"])
    assert intact["resistance_ohm"] < severed["resistance_ohm"] / 2
    assert intact["model"]["gate_poly"] == "poly_sheet"
    assert _by(intact["conductors"], "layer")["poly"]["resistance_ohm"] > 0


def _sub_metal_deck(tmp_path, role):
    level = {
        "name": role,
        "layer": "950/0",
        "sheet_res_ohm_sq": 10.0,
        "cap_area_ff_um2": 0.1,
        "cap_perim_ff_um": 0.05,
        "cuts": [{"name": "down", "layer": "951/0", "joins": "diffusion"}],
    }
    return str(write_file(tmp_path, curated_document("sky130", sub_metals=[level])))


@pytest.mark.parametrize("role", ["local", "metal_local"])
def test_priced_sub_metal_serves_as_port_and_report_layer(tmp_path, role):
    draw = _one_finger()
    draw.rect((950, 0), -2200, 350, 420, 650)
    draw.cut((951, 0), 250, 500)
    deck = _sub_metal_deck(tmp_path, role)
    ordinary = _measure(tmp_path, draw.layout, parasitics_file=deck)
    assert ordinary["resistance_ohm"] == pytest.approx(1200.0)
    ports = (f"name=A,net=S,layer={role},edge=left", PAD_PORTS[1])
    block = _measure(
        tmp_path,
        draw.layout,
        ports=ports,
        parasitics_file=deck,
    )
    assert block["status"] == "ok", block["diagnostics"]
    assert block["ports"][0]["edge_um"] == pytest.approx(-2.2)
    assert _by(block["conductors"], "layer")[role]["resistance_ohm"] > 0
    assert _by(block["cuts"], "upper")[role]["peak_current_a"] == pytest.approx(0.01)


def test_sub_metal_contact_and_metal0_contact_join_through_passive_diffusion(tmp_path):
    draw = _two_pads_on_open_diffusion(PSDM, NWELL, far_cut=(951, 0))
    draw.rect((950, 0), 100, 2650, 400, 2900)
    ports = (FAR_PAD.replace("metal0", "local"), PAD_PORTS[1])
    block = _measure(
        tmp_path,
        draw.layout,
        ports=ports,
        channels=(CHANNEL, "class=pfet,ohm_um=9000,contact_ohm=250"),
        parasitics_file=_sub_metal_deck(tmp_path, "local"),
    )
    assert block["status"] == "ok", block["diagnostics"]
    cuts = {c["upper"]: c for c in block["cuts"] if c["lower"] == "pfet_sd"}
    assert set(cuts) == {"local", "metal0"}
    for cut in cuts.values():
        assert cut["resistance_ohm"] == pytest.approx(250.0)
