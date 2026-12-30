"""GF180MCU ring openings and well-island geometry."""

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.gen import GenError, generate
from test_gen_guard_ring_gap import _gap_port, _write_tech_lef
from test_gen_guard_ring_gap import both_pdk_root as both_pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize("generator", ["guard_ring", "well_island"])
@pytest.mark.parametrize("width_um", [0.39, 0.4, 0.719])
def test_gf180_tap_ring_rejects_gap_below_implant_minimum(
    tmp_path, both_pdk_root, width_um, generator
):
    output = tmp_path / "narrow_guard_ring.gds"
    with pytest.raises(
        GenError, match=rf"{generator}.*ring_gap_um.*GF180MCU.*0\.72.*implant spacing"
    ):
        generate(
            {
                "generator": generator,
                "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
                "params": {"ring_gap_side": "S", "ring_gap_um": width_um},
                "options": {"output": str(output)},
            }
        )
    assert not output.exists()


@pytest.mark.parametrize("generator", ["guard_ring", "well_island"])
def test_gf180_tap_ring_rejects_gap_that_rounds_below_minimum(
    tmp_path, both_pdk_root, generator
):
    # At 128 DBU/µm the 0.72 µm request would draw a 92-DBU (0.71875 µm) cut.
    _write_tech_lef(both_pdk_root, 128)
    output = tmp_path / "rounded_gap.gds"
    with pytest.raises(GenError, match=r"0\.72.*after grid snapping"):
        generate(
            {
                "generator": generator,
                "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
                "params": {"ring_gap_side": "S", "ring_gap_um": 0.72},
                "options": {"output": str(output)},
            }
        )
    assert not output.exists()


@pytest.mark.parametrize("generator", ["guard_ring", "well_island"])
def test_sky130_tap_ring_accepts_0_40_um_gap(tmp_path, both_pdk_root, generator):
    output = tmp_path / "sky130_guard_ring.gds"
    report = generate(
        {
            "generator": generator,
            "pdk": {"variant": "sky130A", "root": str(both_pdk_root)},
            "params": {
                "contacts_per_side": 2,
                "ring_gap_side": "S",
                "ring_gap_um": 0.4,
            },
            "options": {"output": str(output)},
        }
    )
    assert _gap_port(report)["width_um"] == 0.4
    assert run_drc(str(output), "sky130")["violations"] == []


@pytest.mark.parametrize("offset_um", [0.0, 0.005, 0.0013, 0.041])
def test_sky130_well_island_snaps_off_grid_opening_onto_deck_grid(
    tmp_path, both_pdk_root, offset_um
):
    # An off-grid opening offset used to leave cut and li1/tap vertices off
    # the 5 nm grid (4 tap.ongrid.1 + 4 li1.ongrid.1) while guard_ring, which
    # always snapped, was clean on the identical request (#8138).
    import klayout.db as kdb

    output = tmp_path / "island.gds"
    report = generate(
        {
            "generator": "well_island",
            "pdk": {"variant": "sky130A", "root": str(both_pdk_root)},
            "params": {
                "contacts_per_side": 2,
                "ring_gap_side": "S",
                "ring_gap_um": 0.6,
                "ring_gap_offset_um": offset_um,
            },
            "options": {"output": str(output)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(output))
    contacts = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(66, 44)))
    assert contacts.count() == report["device_count"] == 8
    assert run_drc(str(output), "sky130")["violations"] == []


def test_sky130_well_island_off_grid_inner_dimension_is_drc_clean(
    tmp_path, both_pdk_root
):
    # Positive control for the clearance test below: the same 3.008 µm inner
    # height without a neighbour snaps the well outward onto the 5 nm grid
    # instead of emitting 50 ongrid findings, and the drawn well is exactly
    # the rectangle the response reports (#8138).
    import klayout.db as kdb

    output = tmp_path / "island.gds"
    report = generate(
        {
            "generator": "well_island",
            "pdk": {"variant": "sky130A", "root": str(both_pdk_root)},
            "params": {"inner_height_um": 3.008, "ring_width_um": 0.6},
            "options": {"output": str(output)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(output))
    well = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(64, 20)))
    assert well.count() == 1
    assert [
        well.bbox().left,
        well.bbox().bottom,
        well.bbox().right,
        well.bbox().top,
    ] == [
        round(report["drc_hints"]["well_box_um"][edge] / layout.dbu)
        for edge in ("x0", "y0", "x1", "y1")
    ]
    assert run_drc(str(output), "sky130")["violations"] == []


def test_sky130_well_island_checks_clearance_after_well_snapping(
    tmp_path, both_pdk_root
):
    # The unsnapped well ends at 4.358 µm and clears the other well by exactly
    # the 1.270 µm nwell.2 floor. Its snapped edge at 4.360 µm leaves 1.268 µm,
    # so the request is rejected rather than drawing a merged well (#8138).
    output = tmp_path / "island.gds"
    with pytest.raises(GenError, match=r"only 1\.268um, but 1\.27um is required"):
        generate(
            {
                "generator": "well_island",
                "pdk": {"variant": "sky130A", "root": str(both_pdk_root)},
                "params": {
                    "inner_height_um": 3.008,
                    "ring_width_um": 0.6,
                    "isolate_from": [[0.0, 5.628, 3.0, 8.0, "OTHER"]],
                },
                "options": {"output": str(output)},
            }
        )
    assert not output.exists()


@pytest.mark.parametrize(
    ("side", "width", "offset", "height", "cuts"),
    [
        ("", 0, 0, 3.0, 8),
        ("S", 0.72, 0, 3.0, 6),
        ("S", 0.75, 0, 3.0, 6),
        ("S", 0.80, 0, 3.0, 6),
        ("E", 0.72, 0.0395, 3.008, 6),
        ("W", 0.72, 0.041, 3.0, 7),
    ],
)
def test_gf180_well_island_draws_and_reports_drc_clean_opening(
    tmp_path, both_pdk_root, side, width, offset, height, cuts
):
    import klayout.db as kdb

    _write_tech_lef(both_pdk_root, 2000)
    output = tmp_path / "island.gds"
    report = generate(
        {
            "generator": "well_island",
            "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
            "params": {
                "contacts_per_side": 2,
                "net": "VDD",
                "inner_height_um": height,
                "ring_gap_side": side,
                "ring_gap_um": width,
                "ring_gap_offset_um": offset,
            },
            "options": {"output": str(output)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(output))
    cell = layout.top_cell()
    contacts = kdb.Region(cell.begin_shapes_rec(layout.layer(33, 0)))
    assert contacts.count() == report["device_count"] == cuts
    assert run_drc(str(output), "gf180mcu")["violations"] == []
    assert {p["net"] for p in report["ports"] if p["name"].startswith("TAP_")} == {
        "VDD"
    }
    labels = list(kdb.Texts(cell.begin_shapes_rec(layout.layer(34, 10))).each())
    assert [label.string for label in labels] == ["VDD"]
    anchor = kdb.Point(labels[0].x, labels[0].y)
    metal = kdb.Region(cell.begin_shapes_rec(layout.layer(34, 0)))
    assert any(polygon.inside(anchor) for polygon in metal.each())
    well = kdb.Region(cell.begin_shapes_rec(layout.layer(21, 0))).bbox()
    assert [well.left, well.bottom, well.right, well.top] == [
        round(report["drc_hints"]["well_box_um"][edge] / layout.dbu)
        for edge in ("x0", "y0", "x1", "y1")
    ]


def test_gf180_well_island_checks_clearance_after_well_snapping(
    tmp_path, both_pdk_root
):
    # The unsnapped well ends at 4.358 µm. Its drawn edge at 4.360 µm
    # leaves just 1.398 µm to the other well, below the 1.400 µm floor.
    output = tmp_path / "island.gds"
    with pytest.raises(GenError, match=r"only 1\.398um, but 1\.4um is required"):
        generate(
            {
                "generator": "well_island",
                "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
                "params": {
                    "inner_height_um": 3.008,
                    "ring_width_um": 0.6,
                    "isolate_from": [[0.0, 5.758, 3.0, 8.0, "OTHER"]],
                },
                "options": {"output": str(output)},
            }
        )
    assert not output.exists()


@pytest.mark.parametrize(
    ("generator", "params", "east_contact_count"),
    [
        ("esd_device", {"ring_gap_um": 1.10}, 0),
        ("diff_pair", {"ring_gap_um": 1.21}, 0),
        (
            "mos_array",
            {
                "rows": 1,
                "cols": 2,
                "dummy": 0,
                "ring_padding_um": 0.35,
                "ring_gap_um": 0.80,
                "ring_gap_offset_um": 0.10,
            },
            0,
        ),
        # At 0.553 um padding the translated contact snaps to y = 0.930.
        # Moving the cut by 1 DBU changes its drawn face from 0.995 to 1.000.
        # CO.4 drops the cut at 0.065 um and keeps it at exactly 0.070 um.
        (
            "esd_device",
            {
                "ring_padding_um": 0.553,
                "ring_gap_um": 1.10,
                "ring_gap_offset_um": 0.039,
            },
            0,
        ),
        (
            "esd_device",
            {
                "ring_padding_um": 0.553,
                "ring_gap_um": 1.10,
                "ring_gap_offset_um": 0.040,
            },
            1,
        ),
    ],
)
def test_gf180_composed_ring_contacts_clear_opening(
    tmp_path, both_pdk_root, generator, params, east_contact_count
):
    import klayout.db as kdb

    output = tmp_path / "opened_ring.gds"
    generate(
        {
            "generator": generator,
            "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
            "params": {
                "l_um": 0.70,
                "voltage_flavor": "medium_voltage",
                "add_guard_ring": True,
                "ring_gap_side": "E",
                **params,
            },
            "options": {"output": str(output)},
        }
    )
    assert run_drc(str(output), "gf180mcu")["violations"] == []

    layout = kdb.Layout()
    layout.read(str(output))
    top = layout.top_cell()
    comp_bounds = kdb.Region(top.begin_shapes_rec(layout.layer(22, 0))).bbox()
    contacts = kdb.Region(top.begin_shapes_rec(layout.layer(33, 0)))
    band_width = round(0.42 / layout.dbu)
    east_band = kdb.Box(
        comp_bounds.right - band_width,
        comp_bounds.bottom,
        comp_bounds.right,
        comp_bounds.top,
    )
    assert contacts.inside(kdb.Region(east_band)).count() == east_contact_count
