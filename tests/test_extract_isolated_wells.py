"""Disjoint gf180mcu LVPWELLs inside one DNWELL are separate bodies (#12617).

`substrate_isolation` (#1128) gave every NMOS in one connected DNWELL (12/0)
island the same body identity. The foundry runset binds an NMOS there to its
connected LVPWELL (204/0) instead (`'W' => lvpwell_con`, `connect(lvpwell_con,
ptap_dw)`), so a contacted P+ tap in one LVPWELL hid an open tap in another:
both bodies took the surviving tap's net and inline `klt lvs` matched.

The fixture is the issue's own: two 3.3 V NMOS at x = 0 and 20000 DBU, each
in its own LVPWELL with its own P+ tap, one DNWELL round both, the gates
contacted and labelled, and both tap landings strapped to `S0` in Metal1.

| Tap contacts removed | Bodies at D0, D1        | LVS      |
|----------------------|-------------------------|----------|
| none                 | S0, S0                  | match    |
| D1's well only       | S0, its own island net  | mismatch |
| both                 | two distinct island nets| mismatch |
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
    partition_region_by_islands,
    sorted_islands,
    split_islands_by_wells,
)
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from test_extract import _nfet_by_drain, _write_gds
from test_extract_flavour_isolated_body import _draw, _label, _nmos, _tie

X0 = (0, 20000)
LVPWELL = (204, 0)

REFERENCE = """.SUBCKT TOP D0 G0 S0 D1 G1 S1
M0 D0 G0 S0 S0 nfet W=1u L=0.4u
M1 D1 G1 S1 S0 nfet W=1u L=0.4u
.ENDS TOP
"""


def _tap_contact(x0: int) -> kdb.Box:
    """The Contact cut `_tie` draws over the P+ tap left of a unit at `x0`."""
    return kdb.Box(x0 - 680, -650, x0 - 520, -150)


def _contacted_nmos(cell: kdb.Cell, x0: int, index: int, six_volt: bool) -> None:
    _nmos(cell, x0, 0, index, six_volt=six_volt)
    # Gate contact, landing and label on the poly end above the active.
    _draw(cell, (30, 0), kdb.Box(x0 + 800, 1200, x0 + 1200, 1500))
    _draw(cell, (33, 0), kdb.Box(x0 + 900, 1250, x0 + 1100, 1450))
    _draw(cell, (34, 0), kdb.Box(x0 + 800, 1200, x0 + 1200, 1500))
    _label(cell, f"G{index}", x0 + 1000, 1350)


def _two_well_layout(
    *,
    open_taps: tuple[int, ...] = (),
    joined: bool = False,
    strap: bool = True,
    tie_labels: tuple[str | None, str | None] = (None, None),
    six_volt: tuple[bool, bool] = (False, False),
    first_well_left: int = X0[0] - 900,
    second_well_left: int = X0[1] - 900,
) -> kdb.Layout:
    """Two NMOS, each in its own LVPWELL with its own P+ tap, in one DNWELL.

    `open_taps` deletes that unit's tap Contact cut and nothing else.
    `joined` bridges the two LVPWELLs with overlapping LVPWELL geometry.
    `strap` wires both tap landings to `S0` in Metal1; without it the taps
    carry `tie_labels`.
    `first_well_left` and `second_well_left` move well edges with taps fixed.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    _draw(top, (12, 0), kdb.Box(-1500, -1500, 23500, 2500))  # one DNWELL
    for index, x0 in enumerate(X0):
        left = second_well_left if index == 1 else first_well_left
        _draw(top, LVPWELL, kdb.Box(left, -900, x0 + 2900, 1900))
        _contacted_nmos(top, x0, index, six_volt[index])
        _tie(top, x0, tie_labels[index])
    if joined:
        _draw(top, LVPWELL, kdb.Box(0, -900, 20000, -500))
    if strap:
        _draw(top, (34, 0), kdb.Box(-750, -1300, 19550, -1000))  # bus
        for x0 in X0:
            _draw(top, (34, 0), kdb.Box(x0 - 750, -1300, x0 - 450, -200))
        _draw(top, (34, 0), kdb.Box(-750, -1300, -450, 800))  # up to S0
        _draw(top, (34, 0), kdb.Box(-750, 200, 400, 800))
    contacts = top.shapes(layout.layer(33, 0))
    cuts = {_tap_contact(X0[index]) for index in open_taps}
    for shape in list(contacts.each()):
        if shape.box in cuts:
            contacts.erase(shape)
    return layout


def _extract_and_lvs(layout: kdb.Layout, tmp_path: Path) -> tuple[list[str], dict]:
    gds = _write_gds(layout, tmp_path / "wells.gds")
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "wells.spice"))
    bodies = [_nfet_by_drain(report["devices"], f"D{i}")["nets"]["b"] for i in (0, 1)]
    reference = tmp_path / "ref.spice"
    reference.write_text(REFERENCE)
    request = {
        "layout": {"file": gds, "deck": "gf180mcu"},
        "reference": {"netlist": str(reference)},
    }
    return bodies, run_lvs(json.dumps(request))


def test_intact_taps_put_both_bodies_on_the_strap_and_match(tmp_path):
    bodies, lvs = _extract_and_lvs(_two_well_layout(), tmp_path)
    assert bodies == ["S0", "S0"]
    assert lvs["status"] == "match"
    assert lvs["body_verification"]["inspected_count"] == 2


@pytest.mark.parametrize(
    ("left", "body", "status"),
    [
        (19479, "S0", "match"),
        (19499, "vsubs_iso1", "mismatch"),
        (19500, "vsubs_iso1", "mismatch"),
        (19505, "vsubs_iso1", "mismatch"),
    ],
    ids=["contact-overlap", "diffusion-only", "edge-touch", "gap"],
)
def test_contacted_tap_must_overlap_the_split_well(tmp_path, left, body, status):
    """D1's tap ends at x = 19500 and its contact at 19480. Both cuts stay on S0."""
    bodies, lvs = _extract_and_lvs(_two_well_layout(second_well_left=left), tmp_path)
    assert bodies == ["S0", body]
    assert lvs["status"] == status


def test_open_tap_in_one_well_is_not_hidden_by_the_other_wells_tap(tmp_path):
    """The defect: D1's tap contact is gone, D0's is intact. D1's body must
    not inherit `S0` from the other LVPWELL, so the compare cannot match."""
    bodies, lvs = _extract_and_lvs(_two_well_layout(open_taps=(1,)), tmp_path)
    assert bodies[0] == "S0"
    assert bodies[1].startswith("vsubs_iso")
    assert lvs["status"] == "mismatch"


def test_both_taps_open_leaves_two_distinct_bodies(tmp_path):
    bodies, lvs = _extract_and_lvs(_two_well_layout(open_taps=(0, 1)), tmp_path)
    assert bodies == ["vsubs_iso0", "vsubs_iso1"]
    assert lvs["status"] == "mismatch"


def test_independent_contacted_taps_each_name_their_own_body(tmp_path):
    """No strap, two labelled taps: each body takes its own well's label,
    where the shared island merged them into `TIE0|TIE1`."""
    layout = _two_well_layout(strap=False, tie_labels=("TIE0", "TIE1"))
    bodies, _lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == ["TIE0", "TIE1"]


def test_joined_wells_share_the_one_contacted_tap_and_match(tmp_path):
    """Overlapping LVPWELL geometry makes the two wells one body: the single
    contacted tap ties both NMOS, LVS matches, and no island is split."""
    layout = _two_well_layout(open_taps=(1,), joined=True)
    bodies, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == ["S0", "S0"]
    assert lvs["status"] == "match"


@pytest.mark.parametrize("gap", [False, True], ids=["continuous", "gap-in-B"])
def test_abstract_middle_cell_preserves_lvpwell_connectivity(tmp_path, gap):
    """Only A has a tap. B's well joins A to C unless B has a real gap."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw(top, (12, 0), kdb.Box(-1500, -1500, 11500, 2500))
    for index, name in enumerate(("A", "B", "C")):
        cell = layout.create_cell(name)
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(4000 * index, 0)))
        _contacted_nmos(cell, 0, index, False)
        if name == "B" and gap:
            _draw(cell, LVPWELL, kdb.Box(-1100, -900, 2400, 1900))
            _draw(cell, LVPWELL, kdb.Box(2600, -900, 3100, 1900))
        else:
            _draw(cell, LVPWELL, kdb.Box(-1100, -900, 3100, 1900))
    a = layout.cell("A")
    _tie(a, 0, None)
    _draw(a, (34, 0), kdb.Box(-750, -600, -450, 800))
    _draw(a, (34, 0), kdb.Box(-750, 200, 400, 800))
    # The parent names the three pins exposed by the black box.
    _label(top, "S1", 4200, 500)
    _label(top, "G1", 5000, 1350)
    _label(top, "D1", 5800, 500)
    gds = _write_gds(layout, tmp_path / "row.gds")
    report = run_extract(
        gds,
        "gf180mcu",
        output=str(tmp_path / "row.spice"),
        abstract_cell_patterns=("B",),
    )
    assert report["device_counts"] == {"nfet": 2}
    bodies = [_nfet_by_drain(report["devices"], f"D{i}")["nets"]["b"] for i in (0, 2)]
    reference = tmp_path / "row_ref.spice"
    reference.write_text(
        """.SUBCKT TOP D0 G0 S0 D1 G1 S1 D2 G2 S2
M0 D0 G0 S0 S0 nfet W=1u L=0.4u
X1 D1 G1 S1 B
M2 D2 G2 S2 S0 nfet W=1u L=0.4u
.ENDS TOP
.SUBCKT B D1 G1 S1
.ENDS B
"""
    )
    request = {
        "layout": {"file": gds, "deck": "gf180mcu", "abstract_cells": ["B"]},
        "reference": {"netlist": str(reference)},
    }
    lvs = run_lvs(json.dumps(request))
    assert bodies == ["S0", "vsubs_iso1" if gap else "S0"]
    assert lvs["status"] == ("mismatch" if gap else "match"), lvs["mismatches"]


@pytest.mark.parametrize(
    "six_volt", [(True, False), (True, True)], ids=["mixed", "all-6v"]
)
def test_flavoured_nmos_takes_its_own_wells_body(tmp_path, six_volt):
    """A `Dualgate` NMOS follows the same per-well split as the default
    class (#8337 routes it through the same island list)."""
    layout = _two_well_layout(open_taps=(1,), six_volt=six_volt)
    bodies, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == ["S0", "vsubs_iso1"]
    assert lvs["status"] == "mismatch"


@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_nmos_abutting_the_outside_of_a_split_well_keeps_global_body(
    tmp_path, six_volt
):
    layout = _two_well_layout()
    top = layout.top_cell()
    # Extend the right well to the DNWELL boundary. D2 starts exactly there.
    _draw(top, LVPWELL, kdb.Box(22000, -900, 23500, 1900))
    _contacted_nmos(top, 23500, 2, six_volt)
    gds = _write_gds(layout, tmp_path / "outside.gds")
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "outside.spice"))
    assert report["device_counts"] == {"nfet": 3}
    assert _nfet_by_drain(report["devices"], "D2")["nets"]["b"] == "vsubs"


def test_tap_outside_every_well_ties_no_well_body(tmp_path):
    """With two wells drawn, P+ in the DNWELL outside both contacts neither
    (the foundry's `ptap_dw` needs LVPWELL). It lands on the remainder
    identity, numbered after the wells, and on no NMOS body."""
    layout = _two_well_layout(open_taps=(0, 1), strap=False)
    top = layout.top_cell()
    _draw(top, (22, 0), kdb.Box(9000, 0, 9200, 600))  # Comp between the wells
    _draw(top, (31, 0), kdb.Box(8900, -100, 9300, 700))  # Pplus
    _draw(top, (33, 0), kdb.Box(9020, 50, 9180, 550))  # Contact
    _draw(top, (34, 0), kdb.Box(8950, 0, 9250, 600))  # Metal1
    _label(top, "MID", 9100, 300)
    bodies, _lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == ["vsubs_iso0", "vsubs_iso1"]


def test_gf180mcu_deck_declares_lvpwell_and_other_decks_do_not():
    assert get_extraction_deck("gf180mcu").substrate_isolation_wells == LVPWELL
    for name in ("sky130", "sg13g2"):
        assert get_extraction_deck(name).substrate_isolation_wells is None


# --- the shared island refinement -------------------------------------------


def _boxes(*boxes: tuple[int, int, int, int]) -> kdb.Region:
    region = kdb.Region()
    for box in boxes:
        region.insert(kdb.Box(*box))
    return region


def _bboxes(islands: list[kdb.Region]) -> list[tuple[int, int, int, int]]:
    return [
        (r.bbox().left, r.bbox().bottom, r.bbox().right, r.bbox().top) for r in islands
    ]


def test_no_well_layer_returns_the_islands_unchanged():
    islands = sorted_islands(_boxes((0, 0, 100, 100)))
    assert split_islands_by_wells(islands, None) is islands
    assert split_islands_by_wells(islands, kdb.Region()) is islands


def test_island_with_one_connected_well_or_none_is_kept_whole():
    islands = sorted_islands(_boxes((0, 0, 100, 100), (200, 0, 300, 100)))
    # One well in the first island (drawn as two overlapping boxes), none in
    # the second, and one outside every island.
    wells = _boxes((10, 10, 50, 50), (40, 10, 90, 50), (400, 0, 450, 50))
    refined = split_islands_by_wells(islands, wells)
    assert _bboxes(refined) == [(0, 0, 100, 100), (200, 0, 300, 100)]
    assert refined[0] is islands[0]


def test_two_wells_split_their_island_in_place_wells_first():
    islands = sorted_islands(
        _boxes((0, 0, 100, 100), (200, 0, 300, 100), (400, 0, 500, 100))
    )
    # Drawn right-to-left: the result is in bounding-box order regardless.
    wells = _boxes((260, 10, 290, 90), (210, 10, 240, 90))
    refined = split_islands_by_wells(islands, wells)
    assert _bboxes(refined) == [
        (0, 0, 100, 100),
        (210, 10, 240, 90),
        (260, 10, 290, 90),
        (200, 0, 300, 100),  # the remainder keeps the island's outline
        (400, 0, 500, 100),
    ]
    remainder = refined[3]
    assert (remainder & wells).is_empty()
    assert remainder.area() == 100 * 100 - 2 * 30 * 80


def test_wells_are_counted_after_clipping_to_the_island():
    islands = sorted_islands(_boxes((0, 0, 100, 100)))
    # One drawn well polygon, joined only outside the island: inside it the
    # two arms are disjoint, so they are two bodies with a gap between them.
    wells = _boxes((-50, 0, 45, 100), (55, 0, 150, 100), (-50, 100, 150, 140))
    assert wells.merged().count() == 1
    refined = split_islands_by_wells(islands, wells)
    assert _bboxes(refined) == [(0, 0, 45, 100), (55, 0, 100, 100), (45, 0, 55, 100)]


def test_abutting_wells_are_one_body():
    islands = sorted_islands(_boxes((0, 0, 100, 100)))
    wells = _boxes((10, 10, 50, 90), (50, 10, 90, 90))
    assert split_islands_by_wells(islands, wells) == islands


def test_only_split_wells_require_area_in_a_mixed_layout():
    islands = sorted_islands(
        _boxes((0, 0, 100, 100), (200, 0, 300, 100)),
        well_region=_boxes((10, 10, 40, 90), (60, 10, 90, 90), (210, 10, 290, 90)),
    )
    corner = _boxes((40, 90, 50, 95))  # touches the first well at one point
    edge = _boxes((190, 40, 200, 60))  # touches the unsplit DNWELL
    outside, parts = partition_region_by_islands(corner + edge, islands)
    assert outside.is_empty()
    assert parts[0].is_empty() and parts[1].is_empty()
    assert (parts[2] ^ corner).is_empty()
    assert (parts[3] ^ edge).is_empty()


def test_no_islands_with_wells_drawn_stays_empty():
    assert split_islands_by_wells([], _boxes((0, 0, 10, 10))) == []
    assert sorted_islands(kdb.Region(), None, _boxes((0, 0, 10, 10))) == []


def test_indexed_split_equals_clipping_the_whole_layer_per_island():
    """The per-island well lookup goes through a bounding-box query. It must
    give what clipping the whole well layer against each island gives, also
    where island bounding boxes overlap (an L-shaped island round another)."""
    ell = _boxes((0, 0, 300, 40), (0, 0, 40, 300))
    islands = sorted_islands(ell + _boxes((80, 80, 300, 300), (400, 0, 500, 100)))
    assert len(islands) == 3
    wells = _boxes(
        (5, 5, 35, 35),  # L corner
        (5, 200, 35, 290),  # L upright
        (200, 5, 290, 35),  # L foot
        (100, 100, 150, 150),  # inner island, one of two
        (200, 200, 250, 250),
        (30, 100, 90, 120),  # bridges the L upright and the inner island
        (410, 10, 490, 90),  # a single well: its island is not split
        (600, 0, 700, 100),  # outside every island
    )
    expected: list[kdb.Region] = []
    for island in islands:
        clipped = [kdb.Region(w) for w in (wells & island).merged().each()]
        if len(clipped) < 2:
            expected.append(island)
            continue
        expected += sorted(clipped, key=lambda r: _bboxes([r])[0])
        expected.append(island - wells)
    refined = split_islands_by_wells(islands, wells)
    # L: four wells and a remainder. Inner: three and a remainder. Right: 1.
    assert len(refined) == 5 + 4 + 1
    assert [(r ^ e).is_empty() for r, e in zip(refined, expected, strict=True)] == [
        True
    ] * len(expected)


def test_geometry_reaching_a_well_is_claimed_by_the_well_not_the_remainder():
    islands = split_islands_by_wells(
        sorted_islands(_boxes((0, 0, 300, 100))),
        _boxes((10, 10, 100, 90), (200, 10, 290, 90)),
    )
    sites = _boxes((90, 40, 120, 60), (140, 40, 160, 60), (400, 40, 420, 60))
    outside, per_island = partition_region_by_islands(sites, islands)
    assert _bboxes([outside]) == [(400, 40, 420, 60)]
    assert _bboxes(per_island[:1]) == [(90, 40, 120, 60)]  # straddles well 0
    assert per_island[1].is_empty()
    assert _bboxes(per_island[2:]) == [(140, 40, 160, 60)]  # remainder only


# --- `klt erc` numbers the same bodies --------------------------------------


def _erc_bodies(tmp_path, wells: list[tuple[float, float, float, float]]):
    """VSS (y = 0) and VSS2 (y = 5) taps in one DNWELL, with `wells` drawn
    as LVPWELL boxes in microns."""
    layout, top = _erc_two_rails()
    _box(top, layout, (12, 0), -1, -1, 21, 7)
    for well in wells:
        _box(top, layout, LVPWELL, *well)
    report = _run(tmp_path, layout, _spec([_ptie("p1", "VSS"), _ptie("p2", "VSS2")]))
    ids = {body["id"] for body in report["provenance"]["substrate_bodies"]}
    return ids, _shorts(report)


def test_erc_taps_in_separate_wells_are_separate_bodies(tmp_path):
    """Two supplies tapping two disjoint LVPWELLs in one DNWELL are not
    shorted through a shared body, and the bodies carry `klt extract`'s
    per-well numbering."""
    ids, shorts = _erc_bodies(
        tmp_path, [(-0.5, -0.5, 20.5, 1.5), (-0.5, 4.5, 20.5, 6.5)]
    )
    assert shorts == []
    assert ids == {"vsubs_iso0", "vsubs_iso1"}


def test_erc_tap_touching_a_split_well_stays_on_the_remainder(tmp_path):
    """The VSS2 tap starts at y = 5.2, right at the edge of VSS's well."""
    ids, shorts = _erc_bodies(tmp_path, [(-0.5, -0.5, 20.5, 5.2), (8, 5.4, 19, 6.5)])
    assert shorts == []
    assert ids == {"vsubs_iso0", "vsubs_iso2"}


@pytest.mark.parametrize("cut_y", [5.25, 5.6], ids=["inside", "outside"])
def test_erc_only_the_contacted_part_of_a_tap_can_tie_a_split_well(tmp_path, cut_y):
    """VSS2's tap spans y = 5.2 to 5.8 and crosses the well edge at 5.4."""
    layout, top = _erc_two_rails()
    _box(top, layout, (12, 0), -1, -1, 21, 7)
    _box(top, layout, LVPWELL, -0.5, -0.5, 20.5, 5.4)
    _box(top, layout, LVPWELL, 8, 5.5, 19, 6.5)
    for y in (0.3, cut_y):
        _box(top, layout, (2, 0), 2.1, y, 2.5, y + 0.1)
    ties = [_ptie("p1", "VSS", through="licon"), _ptie("p2", "VSS2", through="licon")]
    report = _run(tmp_path, layout, _spec(ties))
    shorts = [short["body"]["id"] for short in _shorts(report)]
    assert shorts == (["vsubs_iso0"] if cut_y < 5.4 else [])


@pytest.mark.parametrize(
    "wells",
    [[], [(-0.5, -0.5, 20.5, 6.5)]],
    ids=["no-lvpwell", "one-connected-lvpwell"],
)
def test_erc_one_body_per_dnwell_without_disjoint_wells(tmp_path, wells):
    """Preserved: a DNWELL with no LVPWELL, or one connected LVPWELL, is one
    body, so two supplies tapping it are shorted through it."""
    ids, shorts = _erc_bodies(tmp_path, wells)
    assert ids == {"vsubs_iso0"}
    assert [short["body"]["id"] for short in shorts] == ["vsubs_iso0"]
