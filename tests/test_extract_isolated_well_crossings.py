"""Diffusion crossing disjoint gf180mcu LVPWELLs of one DNWELL (#12617).

A source, drain or tap may be drawn from one well into the next. The body
follows the channel, and each well sees only the tap diffusion inside it, so
mirroring a layout cannot change the verdict. Before, the whole diffusion went
to the first well in bounding-box order.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import _box, _ptie, _run, _shorts, _spec
from helpers.erc_substrate_fixtures import _two_rails as _erc_two_rails
from klayout_tools.decks import get_extraction_deck
from klayout_tools.erc_islands import (
    partition_gates_by_islands,
    partition_substrate_taps,
    sorted_islands,
)
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from test_extract import _write_gds
from test_extract_flavour_isolated_body import GF180_DUMMY, _draw, _label
from test_extract_isolated_wells import (
    LVPWELL,
    REFERENCE,
    _bboxes,
    _boxes,
    _two_well_layout,
)
from test_lvs_native_extraction_cross_check_gf180mcu import (
    _SKIP_NO_GF180MCU_LVS_CROSS_CHECK,
    _run_native,
)

mirrored = pytest.mark.parametrize("mirror", [False, True], ids=["drawn", "mirrored"])


def _source_reaches_well_0(**kwargs) -> kdb.Layout:
    """D1's tap is open and its channel lies in well 1. Well 0 is extended
    5 DBU into D1's source (x = 20000 to 20800)."""
    layout = _two_well_layout(open_taps=(1,), second_well_left=20500, **kwargs)
    top = layout.top_cell()
    _draw(top, LVPWELL, kdb.Box(19100, -900, 21000, -50))  # D1's tap, in well 1
    _draw(top, LVPWELL, kdb.Box(2800, 500, 20005, 800))
    return layout


def _tap_reaches_well_0() -> kdb.Layout:
    """Well 0 overlaps D1's tap by 5 DBU. Its contact lies inside well 1."""
    layout = _two_well_layout(second_well_left=19310)
    _draw(layout.top_cell(), LVPWELL, kdb.Box(2600, -900, 19305, 1900))
    return layout


def _channel_in_both_wells(**kwargs) -> kdb.Layout:
    """D1's channel (x = 20800 to 21200) reaches 190 DBU into each well."""
    layout = _two_well_layout(second_well_left=21010, **kwargs)
    _draw(layout.top_cell(), LVPWELL, kdb.Box(2600, -900, 20990, 1900))
    return layout


def _separate_taps(left=-680, *, labelled=False) -> kdb.Layout:
    """Each tap spans -700..-500 and its cut -680..-520 relative to the NMOS."""
    layout = _two_well_layout(
        strap=False,
        tie_labels=("TIE0", "TIE1") if labelled else (None, None),
        first_well_left=left,
        second_well_left=20000 + left,
    )
    if not labelled:
        # Only the first landing is wired to S0.
        top = layout.top_cell()
        _draw(top, (34, 0), kdb.Box(-750, -600, -450, 800))
        _draw(top, (34, 0), kdb.Box(-750, 200, 400, 800))
    return layout


def _mirror(layout: kdb.Layout, mirror: bool) -> kdb.Layout:
    if mirror:
        layout.transform(kdb.Trans(kdb.Trans.M90, 22000, 0))
    return layout


def _extract_and_lvs(layout: kdb.Layout, tmp_path: Path) -> tuple[dict, dict, dict]:
    """Bodies by gate net (mirroring swaps source and drain)."""
    gds = _write_gds(layout, tmp_path / "wells.gds")
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "wells.spice"))
    bodies = {d["nets"]["g"]: d["nets"]["b"] for d in report["devices"]}
    reference = tmp_path / "ref.spice"
    reference.write_text(REFERENCE)
    request = {
        "layout": {"file": gds, "deck": "gf180mcu"},
        "reference": {"netlist": str(reference)},
    }
    return bodies, report, run_lvs(json.dumps(request))


@mirrored
@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_source_reaching_another_well_does_not_move_the_body(
    tmp_path, six_volt, mirror
):
    layout = _mirror(_source_reaches_well_0(six_volt=(False, six_volt)), mirror)
    bodies, _report, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "S0", "G1": "vsubs_iso0" if mirror else "vsubs_iso1"}
    assert lvs["status"] == "mismatch"


@mirrored
@pytest.mark.parametrize("left", [-681, -680, -600, -520])
def test_well_cuts_cannot_join_independent_taps_via_remainder(tmp_path, mirror, left):
    layout = _mirror(_separate_taps(left), mirror)
    bodies, _report, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "S0", "G1": "vsubs_iso0" if mirror else "vsubs_iso1"}
    assert lvs["status"] == "mismatch"


@mirrored
def test_cut_crossing_well_edge_preserves_independent_labels(tmp_path, mirror):
    layout = _mirror(_separate_taps(-600, labelled=True), mirror)
    bodies, _report, _lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "TIE0", "G1": "TIE1"}


@mirrored
def test_tap_ties_the_well_its_contact_is_in(tmp_path, mirror):
    layout = _mirror(_tap_reaches_well_0(), mirror)
    bodies, report, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "S0", "G1": "S0"}
    assert lvs["status"] == "match"
    # LVPWELL now decides MOS bodies, so it is not recognition-only.
    only = {
        (x["layer"], x["datatype"]) for x in report["device_recognition_only_layers"]
    }
    assert LVPWELL not in only
    assert LVPWELL not in get_extraction_deck("gf180mcu").device_recognition_only_layers


@mirrored
@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_channel_in_two_wells_is_reported_and_cannot_match(tmp_path, six_volt, mirror):
    """Both taps are intact, so either well would have matched silently."""
    layout = _mirror(_channel_in_both_wells(six_volt=(False, six_volt)), mirror)
    bodies, report, lvs = _extract_and_lvs(layout, tmp_path)
    # Two wells and the remainder are 0 to 2.
    assert bodies == {"G0": "S0", "G1": "vsubs_iso3"}
    assert lvs["status"] == "mismatch"
    (warning,) = [w for w in report["warnings"] if "isolated wells" in w]
    assert warning.startswith("1 NMOS channel(s)")
    assert "'vsubs_iso3'" in warning
    assert ("(800,0;1200,1000)" if mirror else "(20800,0;21200,1000)") in warning


@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_suppressed_channel_in_two_wells_does_not_warn(tmp_path, six_volt):
    layout = _channel_in_both_wells(six_volt=(False, six_volt))
    _draw(layout.top_cell(), GF180_DUMMY, kdb.Box(20000, -500, 22000, 1500))
    bodies, report, _lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "S0"}
    assert report["dummy_devices_dropped"] == 1
    assert not any("isolated wells" in w for w in report["warnings"])


@_SKIP_NO_GF180MCU_LVS_CROSS_CHECK
@mirrored
@pytest.mark.parametrize(
    ("build", "tied"),
    [
        (_source_reaches_well_0, False),
        (_tap_reaches_well_0, True),
        (_separate_taps, False),
    ],
    ids=["source", "tap", "separate-taps"],
)
def test_crossing_bodies_agree_with_the_native_runset(tmp_path, build, tied, mirror):
    gds = tmp_path / "wells.gds"
    _mirror(build(), mirror).write(str(gds))
    bodies = {d["nets"]["G"]: d["nets"]["B"] for d in _run_native(gds)["devices"]}
    assert bodies["G0"] == "S0"
    assert (bodies["G1"] == "S0") is tied


def _stack(wells: list[tuple[int, int, int, int]], six_volt: tuple[bool, bool]):
    """Two channels in series on one active, the diffusion between them
    (x = 1400 to 3600) uncontacted."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw(top, (12, 0), kdb.Box(-1500, -1500, 6500, 2500))
    _draw(top, (22, 0), kdb.Box(0, 0, 5000, 1000))
    _draw(top, (32, 0), kdb.Box(-200, -200, 5200, 1200))
    for index, x in enumerate((1000, 3600)):
        _draw(top, (30, 0), kdb.Box(x, -300, x + 400, 1500))
        _draw(top, (33, 0), kdb.Box(x + 100, 1250, x + 300, 1450))
        _draw(top, (34, 0), kdb.Box(x, 1200, x + 400, 1500))
        _label(top, f"G{index}", x + 200, 1350)
        if six_volt[index]:
            _draw(top, (55, 0), kdb.Box(x - 300, -400, x + 700, 1600))
    for name, x in (("S", 100), ("D", 4500)):
        _draw(top, (33, 0), kdb.Box(x + 50, 300, x + 250, 500))
        _draw(top, (34, 0), kdb.Box(x, 200, x + 300, 600))
        _label(top, name, x + 150, 400)
    for well in wells:
        _draw(top, LVPWELL, kdb.Box(*well))
    return layout


@pytest.mark.parametrize(
    "six_volt",
    [(False, False), (False, True), (True, True)],
    ids=["default", "mixed", "dualgate"],
)
@pytest.mark.parametrize("split", [False, True], ids=["one-well", "two-wells"])
def test_diffusion_shared_across_wells_stays_one_net(tmp_path, split, six_volt):
    """The channels are extracted in separate passes. Their shared diffusion
    is one net, and its area and perimeter are divided between them once."""
    wells = [(-900, -900, 5900, 1900)]
    if split:
        wells = [(-900, -900, 2400, 1900), (2600, -900, 5900, 1900)]
    gds = _write_gds(_stack(wells, six_volt), tmp_path / "stack.gds")
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "stack.spice"))
    lower, upper = sorted(report["devices"], key=lambda d: d["nets"]["g"])
    assert (lower["nets"]["s"], upper["nets"]["d"]) == ("S", "D")
    assert lower["nets"]["d"] == upper["nets"]["s"]
    assert lower["nets"]["b"] == "vsubs_iso0"
    assert upper["nets"]["b"] == ("vsubs_iso1" if split else "vsubs_iso0")
    # 2.2 um x 1 um shared: half each of 2.2 um^2 and 6.4 um.
    shared = (lower["params"]["ad_um2"], lower["params"]["pd_um"])
    assert shared == pytest.approx((1.1, 3.2))
    assert (upper["params"]["as_um2"], upper["params"]["ps_um"]) == pytest.approx(
        shared
    )


@mirrored
@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_shorting_source_to_drain_only_apportions_the_shared_side(
    tmp_path, mirror, six_volt
):
    wells = [(-900, -900, 2400, 1900), (2600, -900, 5900, 1900)]
    layout = _stack(wells, (six_volt, six_volt))
    top = layout.top_cell()
    _draw(top, (33, 0), kdb.Box(2100, 300, 2300, 500))
    _draw(top, (34, 0), kdb.Box(200, 200, 2400, 600))
    gds = _write_gds(_mirror(layout, mirror), tmp_path / "stack.gds")
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "stack.spice"))
    g0, g1 = sorted(report["devices"], key=lambda d: d["nets"]["g"])
    assert g0["nets"]["s"] == g0["nets"]["d"] == "S"
    # The 2.2 x 1 middle diffusion is divided once, the 1 x 1 ends never.
    for device, shared in ((g0, mirror), (g1, not mirror)):
        params = device["params"]
        source = params["as_um2"], params["ps_um"]
        drain = params["ad_um2"], params["pd_um"]
        assert source == pytest.approx((1.1, 3.2) if shared else (1, 4))
        assert drain == pytest.approx((1, 4) if shared else (1.1, 3.2))


def test_metal_resistor_over_shared_diffusion_gate_keeps_its_value(tmp_path):
    """The resistor and G0 have the same centre. Only G0 owns a junction."""
    layout = _stack(
        [(-900, -900, 2400, 1900), (2600, -900, 5900, 1900)], (False, False)
    )
    top = layout.top_cell()
    _draw(top, (36, 0), kdb.Box(100, 300, 2300, 700))  # Metal2
    _draw(top, (110, 12), kdb.Box(400, 300, 2000, 700))  # four squares
    gds = _write_gds(layout, tmp_path / "stack.gds")
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "stack.spice"))
    assert report["device_counts"] == {"nfet": 2, "rm2": 1}
    resistor = next(d for d in report["devices"] if d["class"] == "rm2")
    assert resistor["params"]["r_ohm"] == pytest.approx(4 * 0.09)
    g0 = next(d for d in report["devices"] if d["nets"].get("g") == "G0")
    assert g0["params"]["ad_um2"] == pytest.approx(1.1)


# --- the shared partition helpers -------------------------------------------


def _split_and_whole_islands() -> list[kdb.Region]:
    """Island 0-200 with wells at 10-90 and 110-190, then a whole island."""
    return sorted_islands(
        _boxes((0, 0, 200, 100), (300, 0, 400, 100)),
        well_region=_boxes((10, 10, 90, 90), (110, 10, 190, 90)),
    )


@pytest.mark.parametrize(
    ("channel", "active", "owner"),
    [
        ((60, 70), (20, 130), 0),
        ((130, 140), (60, 160), 1),
        ((95, 105), (50, 150), 2),  # the remainder, though both ends reach a well
        ((85, 95), (50, 120), 0),  # partly in one well only: that well
        ((210, 220), (150, 240), None),  # outside the DNWELL
        ((310, 320), (305, 330), 3),
        ((280, 290), (250, 300), 3),  # a whole island claims active touching it
    ],
)
def test_channel_location_picks_the_piece(channel, active, owner):
    gate = (channel[0], 40, channel[1], 60)
    outside, parts = partition_gates_by_islands(
        _boxes(gate),
        _boxes((active[0], 40, active[1], 60)),
        _split_and_whole_islands(),
    )
    found = [i for i, part in enumerate(parts) if not part.is_empty()]
    assert found == ([] if owner is None else [owner])
    assert _bboxes([outside if owner is None else parts[owner]]) == [gate]


def test_each_slice_of_a_crossing_tap_needs_its_own_contact():
    islands = _split_and_whole_islands()
    taps = _boxes((60, 40, 220, 60), (290, 40, 310, 60))
    outside, parts = partition_substrate_taps(taps, islands)[:2]
    assert _bboxes([outside, parts[0], parts[1], parts[3]]) == [
        (200, 40, 220, 60),
        (60, 40, 90, 60),
        (110, 40, 190, 60),
        (290, 40, 310, 60),
    ]
    assert parts[2].area() == (20 + 10) * 20  # 90-110 and 190-200

    cuts = _boxes((120, 45, 130, 55))
    outside, parts = partition_substrate_taps(taps, islands, joins=cuts)[:2]
    assert outside.is_empty() and parts[0].is_empty() and parts[2].is_empty()
    assert _bboxes([parts[1]]) == [(110, 40, 190, 60)]


def test_one_cut_can_reach_both_wells_without_tying_the_remainder():
    taps = _boxes((60, 40, 140, 60))
    cuts = _boxes((80, 45, 120, 55))
    islands = _split_and_whole_islands()
    parts = partition_substrate_taps(taps, islands, joins=cuts).per_island
    assert _bboxes(parts[:2]) == [(60, 40, 90, 60), (110, 40, 140, 60)]
    assert parts[2].is_empty()


def test_a_separate_cut_can_still_tie_the_remainder_of_a_crossing_tap():
    taps = _boxes((60, 40, 140, 60))
    cuts = _boxes((80, 45, 91, 55), (95, 45, 105, 55))
    islands = _split_and_whole_islands()
    parts = partition_substrate_taps(taps, islands, joins=cuts).per_island
    assert _bboxes([parts[0], parts[2]]) == [(60, 40, 90, 60), (90, 40, 110, 60)]
    assert parts[1].is_empty()


# --- `klt erc` uses the same tap slices -------------------------------------


def test_erc_direct_rail_keeps_separate_tap_wholly_outside_wells(tmp_path):
    layout, top = _erc_two_rails()
    _box(top, layout, (12, 0), -1, -1, 21, 7)
    for y in (0, 5):
        _box(top, layout, LVPWELL, 2.3, y - 0.5, 20.5, y + 1.5)
    # The VSS rail also has a second tap wholly on the remainder.
    _box(top, layout, (21, 0), 1, 0.2, 1.6, 0.8)
    _box(top, layout, (22, 0), 0.8, 0, 1.8, 1)
    report = _run(tmp_path, layout, _spec([_ptie("p1", "VSS"), _ptie("p2", "VSS2")]))
    bodies = {b["id"]: b["ties"] for b in report["provenance"]["substrate_bodies"]}
    assert bodies == {"vsubs_iso0": ["p1"], "vsubs_iso1": ["p2"], "vsubs_iso2": ["p1"]}
    assert _shorts(report) == []


@pytest.mark.parametrize("left", [2.099, 2.1, 2.3, 2.501, 2.6])
def test_erc_only_cuts_missing_both_wells_join_the_remainder(tmp_path, left):
    layout, top = _erc_two_rails()
    _box(top, layout, (12, 0), -1, -1, 21, 7)
    for y in (0, 5):
        _box(top, layout, LVPWELL, left, y - 0.5, 20.5, y + 1.5)
        _box(top, layout, (2, 0), 2.1, y + 0.3, 2.5, y + 0.4)
    ties = [_ptie("p1", "VSS", through="licon"), _ptie("p2", "VSS2", through="licon")]
    report = _run(tmp_path, layout, _spec(ties))
    bodies = {b["id"]: b["ties"] for b in report["provenance"]["substrate_bodies"]}
    if left <= 2.5:
        assert bodies == {"vsubs_iso0": ["p1"], "vsubs_iso1": ["p2"]}
        assert _shorts(report) == []
    else:
        assert bodies == {"vsubs_iso2": ["p1", "p2"]}
        assert [s["body"]["id"] for s in _shorts(report)] == ["vsubs_iso2"]


@mirrored
@pytest.mark.parametrize("reach", [2.0, 2.005], ids=["touching", "crossing"])
def test_erc_sees_a_short_through_the_second_well_of_a_crossing_tap(
    tmp_path, reach, mirror
):
    """Both cuts are in the large well. The small well, first in order when
    drawn, overlaps VSS2's tap (x from 2.0) by 5 nm in the crossing case."""
    layout, top = _erc_two_rails()
    _box(top, layout, (12, 0), -1, -1, 21, 7)
    _box(top, layout, LVPWELL, -0.5, 5, reach, 6)
    _box(top, layout, LVPWELL, 2.01, -0.5, 20.5, 6.5)
    for y in (0.3, 5.3):
        _box(top, layout, (2, 0), 2.1, y, 2.5, y + 0.1)
    if mirror:
        layout.transform(kdb.Trans(kdb.Trans.M90, 20000, 0))
    ties = [_ptie("p1", "VSS", through="licon"), _ptie("p2", "VSS2", through="licon")]
    report = _run(tmp_path, layout, _spec(ties))
    (short,) = _shorts(report)
    large_well = "vsubs_iso0" if mirror else "vsubs_iso1"
    assert short["body"]["id"] == large_well
    bodies = report["provenance"]["substrate_bodies"]
    assert [(b["id"], b["ties"]) for b in bodies] == [(large_well, ["p1", "p2"])]
