"""Drawn PMOS source/drain masks and independent curated-deck coverage."""

import math

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc
from klayout_tools.gen import GenError, generate


def _generate_layout(tmp_path, generator, params, database_microns=1000):
    root = tmp_path / "pdk"
    (root / "ihp-sg13g2" / "libs.tech").mkdir(parents=True)
    techlef = root / "ihp-sg13g2" / "libs.ref" / "probe" / "techlef"
    techlef.mkdir(parents=True)
    (techlef / "probe__nom.tlef").write_text(
        f"UNITS\n  DATABASE MICRONS {database_microns} ;\nEND UNITS\n", encoding="utf-8"
    )
    path = tmp_path / "mos.gds"
    report = generate(
        {
            "generator": generator,
            "pdk": {"variant": "ihp-sg13g2", "root": str(root)},
            "params": params,
            "options": {"output": str(path)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(path))
    return path, layout, report


def _region(layout, layer):
    return kdb.Region(
        layout.top_cell().begin_shapes_rec(layout.layer(layer, 0))
    ).merged()


@pytest.mark.parametrize(
    ("generator", "params", "gate_count"),
    [
        ("mos_array", {}, 8),
        # The second row lies on a half-dbu boundary. Independently rounding
        # a nominal 0.30 µm implant here can leave only 0.299 µm at the gate.
        ("mos_array", {"pitch_y_um": 2.0015}, 8),
        ("mos_array", {"rows": 1, "cols": 1, "dummy": 0, "gate_contact": True}, 1),
        ("mos_array", {"w_um": 1.6, "l_um": 0.4, "dummy": 0}, 4),
        ("mos_array", {"voltage_flavor": "hv", "rows": 2, "cols": 2, "dummy": 1}, 8),
        (
            "mos_array",
            {
                "rows": 2,
                "cols": 3,
                "w_um": 1.6,
                "l_um": 0.4,
                "ring_padding_um": 0,
                "add_guard_ring": True,
            },
            10,
        ),
        (
            "mos_array",
            {"voltage_flavor": "hv", "add_guard_ring": True, "fingers": 2},
            16,
        ),
        ("diff_pair", {}, 4),
        ("diff_pair", {"voltage_flavor": "hv"}, 4),
        (
            "diff_pair",
            {"voltage_flavor": "hv", "w_um": 1.6, "l_um": 0.4, "add_guard_ring": False},
            4,
        ),
        ("diff_pair", {"ring_padding_um": 0.25, "dummy": 1, "gate_contact": True}, 8),
        (
            "diff_pair",
            {
                "ring_padding_um": 0.35,
                "voltage_flavor": "hv",
                "splits": 3,
                "mirror": True,
            },
            6,
        ),
    ],
)
def test_pfet_device_and_dummy_active_have_psd_and_well(
    tmp_path, generator, params, gate_count
):
    path, layout, report = _generate_layout(
        tmp_path, generator, {"flavor": "pfet", **params}
    )
    assert report["drc_hints"]["sd_implant_present"]
    active, poly, psd, well = (_region(layout, n) for n in (1, 5, 14, 31))
    gates = active & poly
    assert gates.count() == gate_count
    hv = params.get("voltage_flavor") == "hv"
    if hv:
        assert (gates - _region(layout, 44)).is_empty()
    enclosure = math.ceil((0.40 if hv else 0.30) / layout.dbu)
    assert (gates.sized(enclosure) - psd).is_empty()

    device = active.overlapping(poly)
    assert (device.sized(round(0.18 / layout.dbu)) - psd).is_empty()
    assert (device.sized(round((0.62 if hv else 0.31) / layout.dbu)) - well).is_empty()
    assert psd.space_check(round(0.31 / layout.dbu)).is_empty()
    tap = active - device
    if params.get("add_guard_ring", generator == "diff_pair"):
        assert not tap.is_empty()
        assert (tap - well).is_empty()
        assert (tap.sized(round(0.03 / layout.dbu)) & psd).is_empty()
        _check_reported_tap_centers(report, tap.bbox(), layout.dbu)
    else:
        assert tap.is_empty()
    drc = run_drc(str(path), "sg13g2")
    assert drc["violation_count"] == 0, drc["violations"]
    assert "implant_warnings" not in drc["coverage"]


def _check_reported_tap_centers(report, bbox, dbu):
    ports = {p["name"]: p for p in report["ports"] if p["name"].startswith("TAP_")}
    for side, edge, axis, sign in (
        ("W", bbox.left, "x_um", 1),
        ("E", bbox.right, "x_um", -1),
        ("S", bbox.bottom, "y_um", 1),
        ("N", bbox.top, "y_um", -1),
    ):
        port = ports[f"TAP_{side}"]
        assert port[axis] == pytest.approx(
            edge * dbu + sign * port["width_um"] / 2, abs=dbu
        )


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
@pytest.mark.parametrize("ring", [False, True])
def test_nfet_psd_only_covers_the_substrate_tap(tmp_path, generator, ring):
    _, layout, report = _generate_layout(
        tmp_path,
        generator,
        {"flavor": "nfet", "add_guard_ring": ring, "voltage_flavor": "hv"},
    )
    assert not report["drc_hints"]["sd_implant_present"]
    active, poly, psd = (_region(layout, n) for n in (1, 5, 14))
    device = active.overlapping(poly)
    assert not device.is_empty()
    assert (device & psd).is_empty()
    tap = active - device
    assert tap.is_empty() is (not ring)
    assert (tap.sized(round(0.18 / layout.dbu)) ^ psd).is_empty()


@pytest.mark.parametrize(
    ("mask", "gate", "warns"),
    [
        (None, True, True),
        ("partial", True, True),
        ("psd", True, False),
        ("nsd", True, False),
        (None, False, False),
    ],
)
@pytest.mark.parametrize("deck", ["sg13g2", "sg13cmos5l"])
def test_missing_implant_on_independent_hierarchical_stream(
    tmp_path, deck, mask, gate, warns
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    child = layout.create_cell("DEVICE")
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(500, 700)))
    active = kdb.Box(0, 0, 1200, 800)
    child.shapes(layout.layer(1, 0)).insert(active)
    child.shapes(layout.layer(31, 0)).insert(active.enlarged(500))
    if gate:
        child.shapes(layout.layer(5, 0)).insert(kdb.Box(500, -200, 700, 1000))
    if mask:
        implant = kdb.Box(0, 0, 500, 800) if mask == "partial" else active.enlarged(180)
        child.shapes(layout.layer(7 if mask == "nsd" else 14, 0)).insert(implant)
    path = tmp_path / "control.gds"
    layout.write(str(path))
    for tile in (None, (3, 3)):
        coverage = run_drc(str(path), deck, top="TOP", tile=tile)["coverage"]
        warnings = coverage.get("implant_warnings", [])
        assert [w["cell"] for w in warnings] == (["TOP"] if warns else [])
        if warns:
            assert "pSD (14/0)" in warnings[0]["description"]


@pytest.mark.parametrize(
    ("generator", "padding_um", "gap_um", "north_contacts"),
    [
        ("mos_array", 0, 1.82, 2),
        ("mos_array", 0, 1.83, 0),
        ("diff_pair", 0.25, 0.81, 2),
        ("diff_pair", 0.25, 0.82, 0),
    ],
)
def test_ring_keeps_contacts_at_exact_cnt_c_enclosure(
    tmp_path, generator, padding_um, gap_um, north_contacts
):
    # Widening the centered cut by 10 nm takes both faces from 70 to 65 nm
    # of Activ enclosure after placement and snapping to the 5 nm grid.
    _, layout, report = _generate_layout(
        tmp_path,
        generator,
        {
            "flavor": "pfet",
            "add_guard_ring": True,
            "ring_padding_um": padding_um,
            "ring_gap_side": "N",
            "ring_gap_um": gap_um,
        },
    )
    active = _region(layout, 1)
    bbox = active.bbox()
    width = next(p["width_um"] for p in report["ports"] if p["name"] == "TAP_E")
    north = kdb.Box(
        bbox.left, bbox.top - round(width / layout.dbu), bbox.right, bbox.top
    )
    contacts = _region(layout, 6).inside(kdb.Region(north))
    assert contacts.count() == north_contacts
    assert (contacts.sized(round(0.07 / layout.dbu)) - active).is_empty()


# Judged in the ring's own frame, this opening starts past the north tap
# port. Placed and snapped onto the 5 nm grid, it covers the port.
_PORT_EDGE_GAP = {
    "l_um": 0.3,
    "pitch_x_um": 2.105,
    "ring_gap_um": 0.505,
    "ring_gap_offset_um": 0.2545,
}


@pytest.mark.parametrize(
    ("generator", "params", "open_port"),
    [
        ("mos_array", {"ring_padding_um": 0, "ring_gap_um": 1.90}, True),
        ("diff_pair", {"ring_padding_um": 0.25, "ring_gap_um": 0.85}, True),
        ("mos_array", {"ring_padding_um": 0.0015, **_PORT_EDGE_GAP}, True),
        ("diff_pair", {"ring_padding_um": 0.25, **_PORT_EDGE_GAP}, True),
        # An opening well clear of the midpoint keeps the north port.
        ("diff_pair", {"ring_gap_um": 0.5, "ring_gap_offset_um": 0.6}, False),
    ],
)
def test_ring_contacts_and_ports_follow_the_drawn_opening(
    tmp_path, generator, params, open_port
):
    path, layout, report = _generate_layout(
        tmp_path,
        generator,
        {"flavor": "pfet", "add_guard_ring": True, "ring_gap_side": "N", **params},
    )
    drc = run_drc(str(path), "sg13g2")
    assert drc["violation_count"] == 0, drc["violations"]

    metal = _region(layout, 8)
    ports = {p["name"]: p for p in report["ports"] if p["name"].startswith("TAP_")}
    sides = "SEW" if open_port else "NSEW"
    assert set(ports) == {f"TAP_{side}" for side in sides}
    for port in ports.values():
        point = kdb.DPoint(port["x_um"], port["y_um"])
        assert any(poly.to_dtype(layout.dbu).inside(point) for poly in metal), port


@pytest.mark.parametrize(
    ("generator", "padding"), [("mos_array", 0.0025), ("diff_pair", 0.2515)]
)
@pytest.mark.parametrize(("units", "right_um"), [(1000, 1.625), (100, 1.630)])
def test_north_port_follows_streamed_metal(
    tmp_path, generator, padding, units, right_um
):
    _, layout, report = _generate_layout(
        tmp_path,
        generator,
        {
            "flavor": "pfet",
            "add_guard_ring": True,
            "l_um": 0.31,
            "pitch_x_um": 2.105,
            "ring_gap_side": "N",
            "ring_gap_um": 0.505,
            "ring_gap_offset_um": -0.2593,
            "ring_padding_um": padding,
        },
        units,
    )
    assert layout.dbu == pytest.approx(1 / units)
    metal = _region(layout, 8)
    y = round((3.19 if generator == "mos_array" else 2.83) / layout.dbu)
    strip = kdb.Region(kdb.Box(0, y, metal.bbox().right, y + 1))
    gap = (strip - metal).interacting(
        kdb.Region(kdb.Box(round(1.4 / layout.dbu), y, round(1.5 / layout.dbu), y + 1))
    )
    assert gap.bbox().right * layout.dbu == pytest.approx(right_um)
    north = [p["x_um"] for p in report["ports"] if p["name"] == "TAP_N"]
    if right_um < 1.6275:
        assert north == pytest.approx([1.6275])
    else:
        assert not north


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
def test_hv_enclosure_on_coarse_grid(tmp_path, generator):
    params = {"flavor": "pfet", "voltage_flavor": "hv", "w_um": 1.015}
    with pytest.raises(GenError, match="pSD.*0.4"):
        _generate_layout(tmp_path, generator, params, 128)
    assert not (tmp_path / "mos.gds").exists()


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
def test_hv_enclosure_survives_compatible_coarse_grid(tmp_path, generator):
    _, layout, _ = _generate_layout(
        tmp_path,
        generator,
        {"flavor": "pfet", "voltage_flavor": "hv", "w_um": 1.015},
        100,
    )
    assert layout.dbu == pytest.approx(0.01)
    gates = _region(layout, 1) & _region(layout, 5)
    assert gates.count() == (8 if generator == "mos_array" else 4)
    assert (gates.sized(math.ceil(0.40 / layout.dbu)) - _region(layout, 14)).is_empty()
