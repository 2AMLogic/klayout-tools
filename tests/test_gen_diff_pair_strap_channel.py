"""Tests for `diff_pair`'s narrow-device strap channel (issue #8610).

Split out of `test_gen_diff_pair_strap.py` (file-size ratchet). Below
`STRAP_MIN_W_UM` (2.35 um) the four S/D strap tracks cannot sit inside the
S/D pads, so they ride a channel under each row's pads and every S/D pad
reaches its rail through an li1 stub. These tests pin the wide (centred)
placement on the database grid, check the channel geometry's physical
landings and clearances, and run the public generator through the curated
sky130 DRC deck and extraction at the reporter's widths, the measured
0.5 um case, the 0.42 um floor and the 2.35 um boundary.
"""

import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from test_gen_diff_pair_strap import (
    _DEVICE_PORTS,
    _assert_drc_clean_and_extracts_two_legs,
    _assert_extracts_two_legs,
    _device_ports,
    _make_install,
    _strap_request,
)


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root)
    return root


#: sky130 met1 minimum spacing (m1.2), the clearance every pair of strap
#: rails from different nets must keep.
_MET1_SPACING_NM = 140

#: The S/D pad half-width (li1, `CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM`).
_PAD_HALF_NM = 210


def _sky130_strap_layout(w_um, splits=2):
    """The sky130-resolved strapped layout (the per-family clearances
    `_diff_pair_describe` threads and the sky130 grid)."""
    from klayout_tools.gen_diff_pair import _diff_pair_layout

    return _diff_pair_layout(
        w_um,
        0.5,
        splits,
        True,
        gate_contact=True,
        gate_pad_clearance_um=0.15,
        bottom_endcap_um=0.15,
        top_endcap_um=0.15,
        strap_splits=True,
        strap_grid_um=0.005,
    )


def _nm(value):
    return round(value * 1000)


def _nm_boxes(boxes):
    return [tuple(_nm(v) for v in b) for b in boxes]


def _inside(inner, outer):
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and inner[2] <= outer[2]
        and inner[3] <= outer[3]
    )


def test_centred_placement_is_pinned_on_the_database_grid():
    """Regression control for "keep the existing placement": at 3.0 um the
    cells, pitch, core, met1 rails/trunks, mcons and port anchors are the
    pre-#8610 geometry (captured from main on the 1 nm database grid), and
    at the 2.35 um boundary the S/D block is still centred inside the pads
    with no channel and no stub."""
    from klayout_tools.gen_diff_pair_strap import STRAP_MIN_W_UM

    wide = _sky130_strap_layout(3.0)
    assert wide["strap_sd_channel_um"] == 0.0
    assert wide["strap"]["stub_boxes_um"] == []
    assert [
        (c["row"], c["col"], c["label"], _nm(c["x0_um"]), _nm(c["y0_um"]))
        for c in wide["cells"]
    ] == [
        (0, 0, "A", 1165, 0),
        (0, 1, "B", 2905, 0),
        (1, 0, "B", 1165, 5190),
        (1, 1, "A", 2905, 5190),
    ]
    assert (
        _nm(wide["row_pitch_um"]),
        _nm(wide["core_w_um"]),
        _nm(wide["core_h_um"]),
    ) == (5190, 6765, 9980)
    assert _nm_boxes(wide["strap"]["metal_boxes_um"]) == [
        (1260, 440, 6765, 670),
        (3000, 7520, 6765, 7750),
        (6535, 440, 6765, 7750),
        (2180, 1070, 6135, 1300),
        (3920, 6890, 6135, 7120),
        (5905, 1070, 6135, 7120),
        (0, 3330, 1950, 3560),
        (0, 9150, 3690, 9380),
        (0, 3330, 230, 9380),
        (3000, 1700, 5505, 1930),
        (1260, 6260, 5505, 6490),
        (5275, 1700, 5505, 6490),
        (3920, 2330, 4875, 2560),
        (2180, 5630, 4875, 5860),
        (4645, 2330, 4875, 5860),
        (630, 3960, 3690, 4190),
        (630, 8520, 1950, 8750),
        (630, 3960, 860, 8750),
    ]
    assert _nm_boxes(wide["strap"]["via_boxes_um"]) == [
        (1290, 470, 1460, 640),
        (3030, 7550, 3200, 7720),
        (2210, 1100, 2380, 1270),
        (3950, 6920, 4120, 7090),
        (1750, 3360, 1920, 3530),
        (3490, 9180, 3660, 9350),
        (3030, 1730, 3200, 1900),
        (1290, 6290, 1460, 6460),
        (3950, 2360, 4120, 2530),
        (2210, 5660, 2380, 5830),
        (3490, 3990, 3660, 4160),
        (1750, 8550, 1920, 8720),
    ]
    assert [
        (p["device"], p["terminal"], _nm(p["x_um"]), _nm(p["y_um"]))
        for p in wide["strap"]["ports"]
    ] == [
        (1, "S", 6650, 555),
        (1, "D", 6020, 1185),
        (1, "G", 115, 3445),
        (2, "S", 5390, 1815),
        (2, "D", 4760, 2445),
        (2, "G", 745, 4075),
    ]

    boundary = _sky130_strap_layout(STRAP_MIN_W_UM)
    assert boundary["strap_sd_channel_um"] == 0.0
    assert boundary["strap"]["stub_boxes_um"] == []
    w_nm = _nm(STRAP_MIN_W_UM)
    sd_rails = [b for b in _nm_boxes(boundary["strap"]["metal_boxes_um"]) if b[0] > 0]
    for cell in boundary["cells"]:
        y0 = _nm(cell["y0_um"])
        in_row = [b for b in sd_rails if y0 <= b[1] < y0 + w_nm and b[3] - b[1] == 230]
        assert all(b[3] <= y0 + w_nm for b in in_row)


def _sd_rails_nm(layout):
    """The horizontal S/D rails: rail-height met1 boxes starting at a pad
    column (gate rails start in the left trunk margin)."""
    first_x = min(_nm(c["x0_um"]) for c in layout["cells"])
    return [
        b
        for b in _nm_boxes(layout["strap"]["metal_boxes_um"])
        if b[3] - b[1] == 230 and b[2] - b[0] > 230 and b[0] >= first_x
    ]


def _gate_rails_nm(layout):
    first_x = min(_nm(c["x0_um"]) for c in layout["cells"])
    return [
        b
        for b in _nm_boxes(layout["strap"]["metal_boxes_um"])
        if b[3] - b[1] == 230 and b[2] - b[0] > 230 and b[0] < first_x
    ]


@pytest.mark.parametrize("splits", [2, 3])
@pytest.mark.parametrize("w_um", [2.345, 2.0, 1.0, 0.5, 0.42])
def test_narrow_width_moves_the_sd_block_into_a_channel(w_um, splits):
    """Below `STRAP_MIN_W_UM` each row's four S/D rails sit in a channel
    under that row's pads (none overlaps the pads' own height); every S/D
    pad grows one li1 stub at its own x extent from its bottom edge down to
    exactly one rail, whose mcon lies inside both. The row pitch grows by
    the channel, and the actual rails of row 1's channel clear row 0's
    gate rails by at least the met1 spacing. The x plan and the port
    anchors' x are the centred placement's."""
    from klayout_tools.gen import (
        GUARD_RING_DEFAULT_PADDING_UM,
        MIN_SAME_LAYER_SPACING_UM,
    )
    from klayout_tools.gen_diff_pair_strap import _STRAP_SD_BLOCK_UM

    layout = _sky130_strap_layout(w_um, splits)
    wide = _sky130_strap_layout(3.0, splits)
    channel_nm = _nm(layout["strap_sd_channel_um"])
    assert channel_nm == _nm(_STRAP_SD_BLOCK_UM) == 2120
    assert (
        _nm(layout["row_pitch_um"])
        == _nm(layout["unit"]["bbox_height_um"] + MIN_SAME_LAYER_SPACING_UM)
        + channel_nm
    )
    assert [p["x_um"] for p in layout["strap"]["ports"]] == [
        p["x_um"] for p in wide["strap"]["ports"]
    ]
    assert [c["x0_um"] for c in layout["cells"]] == [c["x0_um"] for c in wide["cells"]]

    w_nm = _nm(w_um)
    row_y0 = {c["row"]: _nm(c["y0_um"]) for c in layout["cells"]}
    assert row_y0 == {0: channel_nm, 1: channel_nm + _nm(layout["row_pitch_um"])}
    sd_rails = _sd_rails_nm(layout)
    assert len(sd_rails) == 8
    for row, y0 in row_y0.items():
        in_channel = [b for b in sd_rails if y0 - channel_nm <= b[1] and b[3] <= y0]
        assert len(in_channel) == 4, (row, sd_rails)
        # Four distinct tracks at legal met1 spacing.
        ys = sorted(b[1] for b in in_channel)
        gaps = [hi - lo for lo, hi in zip(ys, ys[1:], strict=False)]
        assert all(gap >= 230 + _MET1_SPACING_NM for gap in gaps), gaps
    for b in sd_rails:
        assert not any(y0 < b[3] and b[1] < y0 + w_nm for y0 in row_y0.values())

    # Row 1's lowest S/D rail clears row 0's highest gate rail.
    row0_gate_top = max(b[3] for b in _gate_rails_nm(layout) if b[3] <= row_y0[1])
    row1_sd_bottom = min(b[1] for b in sd_rails if b[1] >= row_y0[1] - channel_nm)
    assert row1_sd_bottom - row0_gate_top >= _MET1_SPACING_NM

    unit = layout["unit"]
    stubs = _nm_boxes(layout["strap"]["stub_boxes_um"])
    vias = _nm_boxes(layout["strap"]["via_boxes_um"])
    pads = [
        (_nm(c["x0_um"] + unit[k][0]), _nm(c["y0_um"]))
        for c in layout["cells"]
        for k in ("s_xy", "d_xy")
    ]
    assert len(stubs) == len(pads) == 4 * splits
    assert sorted((s[0], s[2], s[3]) for s in stubs) == sorted(
        (x - _PAD_HALF_NM, x + _PAD_HALF_NM, y) for x, y in pads
    )
    for stub in stubs:
        landed = [v for v in vias if _inside(v, stub)]
        assert len(landed) == 1, stub
        rails = [r for r in sd_rails if _inside(landed[0], r)]
        assert len(rails) == 1 and rails[0][1] == stub[1], (stub, rails)

    # The core spans both channels, and the auto-sized ring encloses it.
    assert _nm(layout["core_h_um"]) == 2 * _nm(layout["row_pitch_um"]) - _nm(
        MIN_SAME_LAYER_SPACING_UM
    )
    inner = layout["ring"]["inner_box_um"]
    offset_x, offset_y = layout["ring_offset_um"]
    padding = _nm(GUARD_RING_DEFAULT_PADDING_UM)
    assert (_nm(inner[0] + offset_x), _nm(inner[1] + offset_y)) == (-padding, -padding)
    assert (_nm(inner[2] + offset_x), _nm(inner[3] + offset_y)) == (
        _nm(layout["core_w_um"]) + padding,
        _nm(layout["core_h_um"]) + padding,
    )


#: The reporter's 1.0 and 2.0 um cases, the measured 0.5 um case, the
#: 0.42 um floor and the 2.35 um centred boundary.
_WIDTHS = [0.42, 0.5, 1.0, 2.0, 2.35]


@pytest.mark.parametrize("ring", [False, True])
@pytest.mark.parametrize("w_um", _WIDTHS)
def test_narrow_hvi_widths_are_clean_partial_and_extract_two_legs(
    tmp_path, pdk_root, w_um, ring
):
    """The reporter's request (issue #8610: sky130 HVI NFET, `l_um=0.5`,
    `splits=2`, gate contacts) passes the transcribed rules and extracts
    two legs on six distinct nets with and without the guard ring. Only the
    HVI family is skipped. The channel note appears exactly below 2.35 um."""
    name = f"dp_narrow_{w_um}_{int(ring)}"
    report = generate(
        _strap_request(
            tmp_path,
            pdk_root,
            {
                "strap_splits": True,
                "w_um": w_um,
                "add_guard_ring": ring,
                "voltage_flavor": "hvi",
            },
            name,
        )
    )
    assert _device_ports(report) == _DEVICE_PORTS
    channel_notes = [n for n in report["drc_hints"]["notes"] if "channel" in n]
    assert bool(channel_notes) == (w_um < 2.35), channel_notes
    drc = run_drc(str(tmp_path / f"{name}.gds"), "sky130")
    assert_transcribed_rules_pass(drc)
    assert drc["status"] == "clean_partial"
    assert [record["id"] for record in drc["coverage"]["skipped"]] == [
        'drc.unmodeled_family:["hvi"]'
    ]
    _assert_extracts_two_legs(tmp_path, name, 2)


@pytest.mark.parametrize(
    ("w_um", "splits", "flavor"),
    [(1.0, 3, "nfet"), (0.42, 3, "pfet"), (1.0, 2, "pfet")],
)
def test_narrow_width_odd_splits_and_pfet_are_drc_clean(
    tmp_path, pdk_root, w_um, splits, flavor
):
    """Odd `splits` and the pfet flavour (with the guard ring, whose well
    box follows the channels) through the channel placement."""
    name = f"dp_narrow_{flavor}_{w_um}_{splits}"
    generate(
        _strap_request(
            tmp_path,
            pdk_root,
            {
                "strap_splits": True,
                "w_um": w_um,
                "splits": splits,
                "flavor": flavor,
                "add_guard_ring": True,
            },
            name,
        )
    )
    _assert_drc_clean_and_extracts_two_legs(tmp_path, name, splits)
