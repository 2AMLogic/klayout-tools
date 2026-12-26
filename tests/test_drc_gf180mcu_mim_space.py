"""Regression coverage for gf180mcu MiM bottom-plate spacing (MIMTM.1)."""

import klayout.db as kdb
import pytest

from helpers.gf180mcu_mim_join_fixtures import plate_layout_report
from klayout_tools.drc import run_drc


def test_run_drc_gf180mcu_mim_space_violation(tmp_path):
    """A genuine MiM bottom plate (Metal4 under a FuseTop top plate) spaced
    closer than the 1200 dbu (1.2 um) `mim.space.1` threshold from a nearby,
    unrelated Metal4 shape trips exactly one violation."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))
    # Bottom plate: Metal4 fully under a FuseTop top plate (well inside the
    # 1060 dbu oversized window, so the whole bar becomes the derived region).
    top.shapes(metal4).insert(kdb.Box(0, 0, 2000, 4000))
    top.shapes(fusetop).insert(kdb.Box(200, 200, 1800, 3800))
    # Unrelated Metal4, 300 dbu away (< 1200) and nowhere near any FuseTop.
    top.shapes(metal4).insert(kdb.Box(2300, 0, 4000, 4000))
    path = tmp_path / "mim_space_violation.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert report["rule_counts"]["mim.space.1"] == 1
    (violation,) = [v for v in report["violations"] if v["rule"] == "mim.space.1"]
    assert violation["check"] == "separation"
    assert violation["layer"] == "Metal4"


def test_run_drc_gf180mcu_mim_space_clean(tmp_path):
    """The same genuine MiM bottom plate, with the nearby Metal4 shape spaced
    exactly at the 1200 dbu threshold, passes."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))
    top.shapes(metal4).insert(kdb.Box(0, 0, 2000, 4000))
    top.shapes(fusetop).insert(kdb.Box(200, 200, 1800, 3800))
    top.shapes(metal4).insert(kdb.Box(3200, 0, 5000, 4000))  # 1200 dbu gap == threshold
    path = tmp_path / "mim_space_clean.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert report["rule_counts"].get("mim.space.1", 0) == 0


def test_run_drc_gf180mcu_mim_space_ordinary_routing_no_mim_devices_clean(tmp_path):
    """Regression for issue #1033: a Metal4-only layout with tight,
    PDN-style spacing (well under the 1200 dbu `mim.space.1` threshold) and
    **no** `FuseTop`/`CAP_MK`/`MIM_L_MK` anywhere -- i.e. zero recognised MiM
    capacitor devices, mirroring the real gf180mcu OpenROAD-routed digital
    block this issue reports (a Metal4 PDN grid at 0.56um stripe spacing plus
    Metal4 vertical I/O pin routing) -- must report **zero** `mim.space.1`
    violations. Before #1033 this exact shape of layout tripped `mim.space.1`
    188 times on the real corpus, none attributable to a MiM capacitor.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))

    # PDN-style power/ground stripes at 560 dbu pitch (tighter than the
    # deck's generic Metal4 spacing minimum), plus a vertical I/O pin trace --
    # ordinary place-and-route geometry, no FuseTop/CAP_MK/MIM_L_MK anywhere.
    for i in range(6):
        x0 = i * 560
        top.shapes(metal4).insert(kdb.Box(x0, 0, x0 + 200, 20000))
    top.shapes(metal4).insert(kdb.Box(10000, -5000, 10200, 25000))  # vertical I/O pin

    path = tmp_path / "mim_space_pdn_no_mim.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    # `FuseTop` (the derived region's `base` layer) is entirely absent from
    # this stream -- the same "no MiM devices at all" shape as the real
    # corpus this issue reports -- so `mim.space.1` is skipped outright
    # (no violations possible), the same as any other rule whose layer is
    # missing from the input. Either way, the observable contract this issue
    # cares about holds: zero `mim.space.1` violations.
    assert report["rule_counts"].get("mim.space.1", 0) == 0
    assert "mim.space.1" in report["coverage"]["rules_skipped"]


def test_run_drc_gf180mcu_mim_space_ordinary_routing_clean(tmp_path):
    """Negative control mirroring `mim.enclosing.via4.1`'s own
    `..._ordinary_routing_clean` test (issue #345): a genuine, cleanly-spaced
    MiM cap coexists with ordinary Metal4 routing *elsewhere* on the same
    layout, spaced well under the 1200 dbu `mim.space.1` threshold from each
    other but with no FuseTop anywhere near the routing. Because the derived
    virtual bottom plate is scoped to Metal4 that already overlaps a FuseTop
    shape, the routing traces never become part of the derived region (or
    get excluded from "other" for a plate they aren't near), so this must
    **not** report `mim.space.1` for them -- confirming the fix does not
    reintroduce the "flags all Metal4 routing/PDN geometry" false-positive
    risk this issue reports.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))

    # Genuine MiM cap, spaced >= 1200 dbu from anything else nearby.
    top.shapes(metal4).insert(kdb.Box(0, 0, 5000, 5000))
    top.shapes(fusetop).insert(kdb.Box(500, 500, 4500, 4500))

    # Ordinary PDN-style routing far away, at tight (< 1200 dbu) pitch, no
    # FuseTop anywhere nearby -- no MiM structure involved at all.
    for i in range(6):
        x0 = 100000 + i * 560
        top.shapes(metal4).insert(kdb.Box(x0, 0, x0 + 200, 20000))

    path = tmp_path / "mim_space_ordinary_routing.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    assert report["rule_counts"].get("mim.space.1", 0) == 0


def test_run_drc_gf180mcu_mim_space_adjacent_mim_violation(tmp_path):
    """`MIMTM.1` is spacing to the bottom plate metal "whether adjacent MiM
    **or** routing metal" -- both halves must survive #1033's scoping fix.
    Two *separate* MiM capacitors whose bottom plates sit 800 dbu apart
    (< 1200) violate the adjacent-MiM half, which the `"separation"` check
    alone cannot see (both plates are scoped into the checked region and
    excluded from "other"), so `run_drc` measures it as a peer-to-peer
    `isolated_check` among the plate-bearing polygons and reports it under
    the same rule id."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))

    top.shapes(metal4).insert(kdb.Box(0, 0, 2000, 4000))
    top.shapes(fusetop).insert(kdb.Box(700, 700, 1300, 3300))
    top.shapes(metal4).insert(kdb.Box(2800, 0, 4800, 4000))  # 800 dbu gap
    top.shapes(fusetop).insert(kdb.Box(3500, 700, 4100, 3300))

    path = tmp_path / "mim_space_adjacent_mim.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert report["rule_counts"]["mim.space.1"] == 1
    (violation,) = [v for v in report["violations"] if v["rule"] == "mim.space.1"]
    assert violation["check"] == "separation"
    assert violation["layer"] == "Metal4"


def test_run_drc_gf180mcu_mim_space_slotted_bottom_plate_matches_native(tmp_path):
    """A 1000 dbu slot cut into one MiM's own wide bottom plate, open at the
    plate's top edge with its near wall on the virtual bottom plate's edge, is
    reported -- exactly as the PDK's own deck reports this layout (`MIMTM.1`
    x2, running its `main.drc` on KLayout 0.30.12): once for the slot's far
    wall against the near wall, 1.0um apart across the slot, and once for that
    far wall against the virtual bottom plate's edge at the sizing cutoff.

    Issue #1033 kept this layout clean on the assumption that a slot is a
    routine density feature and not "spacing to another bottom plate". That
    does not hold against the PDK's own deck, and a slot and a lead that runs
    back beside its plate (issue #10759) are the same shape -- a notch in one
    polygon -- so no geometry reports the second without the first. The deck
    follows the PDK deck here (#10759).

    Neither finding comes from the slot splitting the plate in two: the
    adjacent-MiM half still measures between *different* polygons only (see
    `..._slot_clear_of_virtual_plate_clean` below), and both findings carry
    the separation check's identity.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))

    # One bottom plate polygon with a 1000 dbu slot open at its top edge.
    slotted = kdb.Region(kdb.Box(0, 0, 8000, 6000)) - kdb.Region(
        kdb.Box(3500, 2000, 4500, 6001)
    )
    for polygon in slotted.each():
        top.shapes(metal4).insert(polygon)
    top.shapes(fusetop).insert(kdb.Box(700, 700, 3000, 5300))

    path = tmp_path / "mim_space_slotted_plate.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    violations = [v for v in report["violations"] if v["rule"] == "mim.space.1"]
    assert len(violations) == 2
    assert {v["check"] for v in violations} == {"separation"}
    assert {v["layer"] for v in violations} == {"Metal4"}
    assert sorted(tuple(v["bbox"].values()) for v in violations) == [
        (3500, 2000, 4500, 6000),  # slot far wall against its near wall
        (4060, 884, 4500, 3116),  # far wall against the sizing cutoff
    ]


def test_run_drc_gf180mcu_mim_space_slot_clear_of_virtual_plate_clean(tmp_path):
    """The adjacent-MiM half of `mim.space.1` measures between *different*
    polygons only, so a slot never reads as "spacing to another bottom plate":
    a 1000 dbu slot in one wide bottom plate, here more than 1.2um clear of
    the virtual bottom plate, is not reported and does not split the plate
    into two peers. `isolated_check`, not `space_check`, which would also
    measure the slot's own 1.0um width as an intra-polygon notch."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))

    slotted = kdb.Region(kdb.Box(0, 0, 12000, 6000)) - kdb.Region(
        kdb.Box(8000, 2000, 9000, 6001)
    )
    for polygon in slotted.each():
        top.shapes(metal4).insert(polygon)
    top.shapes(fusetop).insert(kdb.Box(700, 700, 3000, 5300))

    path = tmp_path / "mim_space_slot_clear.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    assert report["rule_counts"].get("mim.space.1", 0) == 0


def test_run_drc_gf180mcu_mim_space_shared_plate_two_top_plates_clean(tmp_path):
    """The adjacent-MiM half measures the *whole* plate-bearing Metal4
    polygons, not the sizing-clipped virtual plates, precisely so a single
    shared bottom plate carrying two top plates further apart than
    `2 * 1.06 um` does not read as two plates with a gap between them: the
    metal between them is continuous, so there is no spacing to measure.
    Top plates here are 2600 dbu apart -- inside the (2120, 3320) dbu window
    where clipped virtual plates would be disjoint *and* closer than the
    1200 dbu threshold."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))

    top.shapes(metal4).insert(kdb.Box(0, 0, 8000, 4000))
    top.shapes(fusetop).insert(kdb.Box(700, 700, 2000, 3300))
    top.shapes(fusetop).insert(kdb.Box(4600, 700, 6000, 3300))

    path = tmp_path / "mim_space_shared_plate.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    assert report["rule_counts"].get("mim.space.1", 0) == 0


def _mim_space_lane_reproducer(path, *, gap_um, joined):
    """Write issue #10759's reproducer and return its ``run_drc`` report.

    One MiM capacitor -- ``FuseTop`` over a ``Metal4`` bottom plate drawn
    exactly to the virtual bottom plate (``FuseTop`` oversized by 1.06um) --
    with a ``Metal4`` lane ``gap_um`` to the right of the plate. ``joined``
    connects the lane to the plate at one end, which makes plate and lane a
    single merged ``Metal4`` polygon.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4 = layout.layer(46, 0)
    layout.set_info(metal4, kdb.LayerInfo(46, 0, "Metal4"))
    fusetop = layout.layer(75, 0)
    layout.set_info(fusetop, kdb.LayerInfo(75, 0, "FuseTop"))
    top.shapes(fusetop).insert(kdb.Box(0, 0, 10000, 10000))
    top.shapes(metal4).insert(kdb.Box(-1060, -1060, 11060, 11060))
    lane_left = 11060 + round(gap_um * 1000)
    top.shapes(metal4).insert(kdb.Box(lane_left, -6000, lane_left + 600, 8000))
    if joined:
        top.shapes(metal4).insert(kdb.Box(11000, 7400, lane_left + 600, 8000))
    layout.write(str(path))
    return run_drc(str(path), "gf180mcu")


@pytest.mark.parametrize(
    "joined, gap_um, expected",
    [
        pytest.param(False, 0.8, 1, id="disconnected-0.8"),
        pytest.param(True, 0.8, 1, id="connected-0.8"),
        pytest.param(True, 1.3, 0, id="connected-1.3"),
    ],
)
def test_run_drc_gf180mcu_mim_space_lane_beside_own_plate(
    tmp_path, joined, gap_um, expected
):
    """Regression for issue #10759: `MIMTM.1` is spacing to bottom-plate metal
    "whether adjacent MiM or routing metal", and a lead that leaves the bottom
    plate and runs back beside it closer than 1.2um is such metal even though
    it is part of the plate's own polygon.

    Before #10759 the "other" side dropped every `Metal4` polygon overlapping a
    `FuseTop`, so the connected 0.8um lane -- merged into the plate's polygon
    -- was never measured and the layout passed, where the PDK's own deck
    reports `MIMTM.1` x1. The lane is now measured against the part of its own
    polygon that is the virtual bottom plate, and the finding sits at the real
    gap: from the plate's right edge to the lane's left edge.
    """
    path = tmp_path / f"mim_space_lane_{joined}_{gap_um}.gds"

    report = _mim_space_lane_reproducer(path, gap_um=gap_um, joined=joined)

    assert report["rule_counts"].get("mim.space.1", 0) == expected
    if not expected:
        return
    (violation,) = [v for v in report["violations"] if v["rule"] == "mim.space.1"]
    assert violation["check"] == "separation"
    assert violation["layer"] == "Metal4"
    # One finding only -- the join where the lane meets the plate is not a
    # spacing gap -- and it spans exactly the gap between plate and lane.
    assert violation["bbox"]["left"] == 11060
    assert violation["bbox"]["right"] == 11060 + round(gap_um * 1000)


def test_run_drc_gf180mcu_mim_space_lead_join_wedge_reported(tmp_path):
    """A lead that leaves its plate at an angle opens a wedge beside the
    plate, and the wedge is reported although the pair's edges touch at the
    join. A 45 degree lead shares a corner with the plate edge it leaves
    from, and the separation check pairs its angled edge with the plate edge
    above that corner: the gap opens from 0 at the join to 1.2um, where the
    pair ends. The pair's distance is the minimum, 0, and #10759 dropped it
    on that alone; the PDK's own deck reports `MIMTM.1` here (x1, running
    its `main.drc` on KLayout 0.30.12).

    Nothing else is reported: the lead's lower edge leaves the plate's right
    edge below the join at 135 degrees, away from the plate, so the two
    never face each other across a gap.
    """
    lead = kdb.Polygon(
        [
            kdb.Point(6560, 2000),
            kdb.Point(7500, 2850),
            kdb.Point(12000, 7350),
            kdb.Point(11060, 8290),
            kdb.Point(6560, 3940),
        ]
    )

    report = plate_layout_report(
        tmp_path / "mim_space_lead_join.gds",
        [kdb.Box(0, 0, 6560, 6560), lead],
        fusetop=kdb.Box(500, 500, 5500, 5500),
    )

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    (violation,) = [v for v in report["violations"] if v["rule"] == "mim.space.1"]
    assert violation["check"] == "separation"
    assert violation["layer"] == "Metal4"
    # The plate's right edge from the join up to where the wedge is 1.2um
    # wide, across to the lead's angled edge.
    assert violation["bbox"] == {
        "left": 6560,
        "bottom": 3940,
        "right": 7760,
        "top": 5609,
    }


def _lead(x0, y0, x1, y1):
    return [
        kdb.Box(round(x0 * 1000), round(y0 * 1000), round(x1 * 1000), round(y1 * 1000))
    ]


@pytest.mark.parametrize("rotation", [0, 30, 45, 17, 49, 73])
@pytest.mark.parametrize(
    "lead",
    [
        pytest.param(_lead(6.56, 2.85, 14, 3.15), id="straight-from-side"),
        pytest.param(_lead(6.56, 6.26, 14, 6.56), id="straight-from-corner"),
        pytest.param(_lead(2.85, 6.56, 3.15, 14), id="straight-from-top"),
        pytest.param(_lead(6.56, 0, 12, 6.56), id="as-wide-as-the-side"),
        pytest.param(
            _lead(6.56, 2.85, 9, 3.15) + _lead(8.7, 2.85, 9.0, 14),
            id="exits-then-turns-away",
        ),
    ],
)
def test_run_drc_gf180mcu_mim_space_ordinary_lead_not_reported(
    tmp_path, lead, rotation
):
    """A lead that simply leaves the bottom plate is not reported, whatever
    side or corner it leaves from and however wide it is: none of its edges
    faces the virtual bottom plate back. Measuring the plate's own polygon
    must cost these layouts nothing (the PDK deck reports `MIMTM.1` zero
    times on each). The plate is drawn exactly to the virtual bottom plate,
    so its edge is the edge the lead is measured against.

    Each layout is also checked turned off the axes (issue #10796). Snapping
    a right angle to the database grid moves it up to a fraction of a degree
    off 90 degrees, and the join must still read as the right angle it is,
    not as a lead that turns back beside the plate. 30 and 45 degrees are
    plain placements; 17, 49 and 73 degrees are the angles at which the
    snapped corners of these layouts do draw a pair for the join test to
    reject."""
    report = plate_layout_report(
        tmp_path / "mim_space_ordinary_lead.gds",
        [kdb.Box(0, 0, 6560, 6560)] + lead,
        fusetop=kdb.Box(500, 500, 5500, 5500),
        rotation=rotation,
    )

    assert "mim.space.1" not in report["coverage"]["rules_skipped"]
    assert report["rule_counts"].get("mim.space.1", 0) == 0
