"""``min_area_repair`` on a PDK whose DRC deck is a KLayout script (issue #9447).

ASAP7 has no curated ``DrcRule`` table: ``get_deck("asap7")`` raises and
``klt drc`` judges the family with ``decks/asap7.drc`` alone. The repair
pass read its floors through ``get_deck`` only, so it answered ``status:
"skipped"`` for every ASAP7 block -- with a reason that read as "this PDK
has no deck" -- although the script states ``M1.A.1``-``M3.A.1`` (504 nm^2,
Table 3.12.1) and ``M8.A.1`` / ``M9.A.1`` (7520 nm^2, Table 3.18.2). It now
reads those five metals' area, width and spacing from
``decks/asap7_plain_limits`` (``tests/test_asap7_plain_limits.py`` holds
that table to the script).

M4-M7 are routed metals too, but the script states no ``*.A.1`` rule for
them (Tables 3.14.1-3.14.2 / 3.16.1-3.16.2 are width, spacing and grid
rules only), so they have no floor and the pass leaves them alone.

Two tiers, mirroring ``tests/test_place_and_route_m4_grid.py``:

- unit checks on generated geometry (no binary): both area classes are
  repaired to the deck's floor at the deck's own 0.25 nm dbu and at coarser
  layout dbus, a patch never grows toward a neighbour an unsafe one would
  violate, a violation boxed in by such neighbours is reported rather than
  patched, and each skip reason for a script deck names the script instead
  of claiming there is no deck;
- a **differential oracle** gated on the ``klayout`` binary: the packaged
  deck flags exactly the five ``*.A.1`` categories before the pass and
  nothing -- no ``*.A.1``, ``*.W.*`` or ``*.S.*`` -- after it.
"""

from __future__ import annotations

import shutil
from collections import Counter

import pytest

from klayout_tools.decks.asap7_plain_limits import PLAIN_LIMITS
from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_min_area import repair_min_area
from klayout_tools.place_and_route_min_area_limits import (
    no_area_rule_reason,
    plain_layer_limits,
    unresolved_reason,
)

kdb = pytest.importorskip("klayout.db")

#: The deck's own dbu (``asap7.lyt``): 0.25 nm. The DRM's 1x drawing scale,
#: so every coordinate below is nanometres.
DBU = 0.00025

M1 = (19, 0)
M2 = (20, 0)
M3 = (30, 0)
M4 = (40, 0)
M5 = (50, 0)
M6 = (60, 0)
M7 = (70, 0)
M8 = (80, 0)
M9 = (90, 0)
#: The nine metals a resolved ASAP7 LEF/DEF layer map names as routed.
ROUTED = {M1, M2, M3, M4, M5, M6, M7, M8, M9}

#: ``{layer: (rule, floor_nm2, width_nm, victim_nm)}``: one sub-floor victim
#: per metal the deck states an ``*.A.1`` rule for, sized legal in width so
#: the only defect each carries is its area.
FLOORS = {
    M1: ("M1.A.1", 504, 18, 20),
    M2: ("M2.A.1", 504, 18, 20),
    M3: ("M3.A.1", 504, 18, 20),
    M8: ("M8.A.1", 7520, 40, 40),
    M9: ("M9.A.1", 7520, 40, 40),
}
#: M1 neighbours 32 nm off the victim on every side: clear of it under every
#: ``M1.S.*`` class, close enough that no minimum-width patch fits between.
_BOXED_IN = [
    (52, -200, 220, 200),
    (-220, -200, -32, 200),
    (-200, 52, 200, 220),
    (-200, -220, 200, -32),
]

_needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None,
    reason="klayout binary is not installed on this machine",
)


def _nm(value: float, dbu: float = DBU) -> int:
    """Nanometres at the DRM's 1x drawing scale -> database units."""
    return int(round(value / 1000.0 / dbu))


def _nm2(value: float, dbu: float = DBU) -> int:
    return int(round(value / 1000.0 / 1000.0 / dbu / dbu))


def _layout(dbu: float, boxes: dict[tuple[int, int], list[tuple[float, ...]]]):
    """A one-cell layout at ``dbu`` um with ``boxes`` (nm) drawn per layer."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("top")
    for layer, rects in boxes.items():
        index = layout.layer(*layer)
        for x0, y0, x1, y1 in rects:
            top.shapes(index).insert(
                kdb.Box(_nm(x0, dbu), _nm(y0, dbu), _nm(x1, dbu), _nm(y1, dbu))
            )
    return layout, top


def _victims() -> dict[tuple[int, int], list[tuple[float, ...]]]:
    """One victim per table metal at the origin, plus on M1 a long neighbour
    35 nm to the victim's right: clear of the victim (no ``M1.S.*`` class
    needs more than 31 nm), but 17 nm from where a patch grown right would
    end, so the pass has to grow the M1 victim another way."""
    boxes = {layer: [(0, 0, size, size)] for layer, (_, _, _, size) in FLOORS.items()}
    boxes[M1].append((55, -100, 150, 300))
    return boxes


def _bbox(box) -> tuple:
    return box.left, box.bottom, box.right, box.top


def _merged(layout, top, layer) -> kdb.Region:
    return kdb.Region(top.begin_shapes_rec(layout.find_layer(*layer))).merged()


def _victim(layout, top, layer) -> kdb.Region:
    """The merged polygon the victim at the origin became."""
    return _merged(layout, top, layer).interacting(kdb.Region(kdb.Box(0, 0, 1, 1)))


def _polygons(region) -> list:
    return sorted(
        (int(polygon.area()), *_bbox(polygon.bbox())) for polygon in region.each()
    )


def _repair(layout, top, variant="asap7", routing_layers=ROUTED):
    return repair_min_area(
        kdb,
        layout=layout,
        top_cell=top,
        variant=variant,
        routing_layers=routing_layers,
    )


# --------------------------------------------------------------------------- #
# Unit: generated geometry, no binary.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dbu", [DBU, 0.0005, 0.001], ids=["0.25nm", "0.5nm", "1nm"])
def test_every_table_metal_is_repaired_to_the_deck_floor(dbu):
    """Issue #9447's acceptance criterion: with a resolved layer map the
    pass no longer skips. Each sub-floor victim on M1-M3 and M8-M9 is
    repaired to its layer's floor, under the deck's own rule id and at the
    deck's own thresholds, whatever dbu the layout is drawn in."""
    layout, top = _layout(dbu, _victims())

    report = _repair(layout, top)

    assert report["status"] == "clean"
    assert report["reason"] is None
    assert report["unrepaired"] == []
    assert (report["patches"], report["repaired"], report["remaining"]) == (5, 5, 0)
    assert [
        (
            entry["rule"],
            entry["layer"],
            entry["violations_before"],
            entry["violations_after"],
        )
        for entry in report["rules"]
    ] == [(rule, list(layer), 1, 0) for layer, (rule, _, _, _) in FLOORS.items()]
    assert [entry["threshold_um2"] for entry in report["rules"]] == [
        pytest.approx(floor * 1.0e-6) for _, (_, floor, _, _) in FLOORS.items()
    ]
    for layer, (_rule, floor_nm2, width_nm, _) in FLOORS.items():
        region = _merged(layout, top, layer)
        assert region.with_area(_nm2(floor_nm2, dbu), None, True).is_empty()
        assert _victim(layout, top, layer).area() >= _nm2(floor_nm2, dbu)
        assert region.width_check(_nm(width_nm, dbu), False).count() == 0


def test_a_patch_grows_away_from_a_neighbour_an_unsafe_one_would_violate():
    """The M1 victim's first candidate, grown right, would end 17 nm from its
    neighbour -- an ``M1.S.2`` violation against the neighbour's long edge
    (25 nm), which the layer's 31 nm spacing floor refuses. The pass takes
    the next direction instead: the merged polygon's right edge stays where
    the victim's was and it grows left into one 38 x 20 nm polygon (760 nm^2
    against the 504 nm^2 floor), 35 nm from the neighbour throughout."""
    layout, top = _layout(DBU, _victims())

    report = _repair(layout, top)

    assert report["rules"][0]["patches"] == 1
    merged = _victim(layout, top, M1)
    assert merged.count() == 1
    assert _bbox(merged.bbox()) == (_nm(-18), 0, _nm(20), _nm(20))
    neighbour = _merged(layout, top, M1) - merged
    assert neighbour.bbox().left - merged.bbox().right == _nm(35)


def test_a_violation_boxed_in_inside_the_spacing_floor_is_reported_not_patched():
    """An M1 victim with a neighbour 32 nm away on every side has no
    direction to grow in: a minimum-width patch would end 14 nm from a
    neighbour. The pass must leave the geometry exactly as it found it and
    report the violation, never trade it for a spacing one."""
    layout, top = _layout(DBU, {M1: [(0, 0, 20, 20), *_BOXED_IN]})
    before = _polygons(_merged(layout, top, M1))

    report = _repair(layout, top)

    assert report["status"] == "violations"
    assert (report["patches"], report["repaired"], report["remaining"]) == (0, 0, 1)
    assert report["unrepaired"] == [
        {
            "rule": "M1.A.1",
            "layer": [19, 0],
            "area_um2": pytest.approx(400 * 1.0e-6),
            "threshold_um2": pytest.approx(504 * 1.0e-6),
            "bbox_um": pytest.approx([0.0, 0.0, 0.020, 0.020]),
        }
    ]
    assert _polygons(_merged(layout, top, M1)) == before


def test_m4_to_m7_have_no_floor_and_are_left_alone():
    """M4-M7 are routed metals the script states no ``*.A.1`` rule for, so a
    20 x 20 nm shape on each is not this pass's to judge: nothing is drawn,
    and the report is clean because nothing was checked."""
    boxes = {layer: [(0, 0, 20, 20)] for layer in (M4, M5, M6, M7)}
    layout, top = _layout(DBU, boxes)

    report = _repair(layout, top)

    assert report == {
        "status": "clean",
        "reason": None,
        "patches": 0,
        "repaired": 0,
        "remaining": 0,
        "rules": [],
        "unrepaired": [],
    }
    for layer in boxes:
        assert _merged(layout, top, layer).area() == _nm2(400)


def test_the_script_deck_is_resolved_through_its_transcribed_limits():
    limits, nominal_dbu_um = plain_layer_limits("asap7A")
    assert nominal_dbu_um == DBU
    assert limits == {
        entry.layer: {
            "area": (entry.area_dbu2, entry.area_rule),
            "width": entry.width_dbu,
            "space": entry.space_dbu,
        }
        for entry in PLAIN_LIMITS
    }


# --------------------------------------------------------------------------- #
# Skip reasons name what was actually looked at.
# --------------------------------------------------------------------------- #


def test_a_script_deck_without_a_transcription_is_skipped_naming_the_script(
    monkeypatch,
):
    """A family whose deck is a KLayout script but has nothing transcribed
    is still a named skip -- but the reason says the deck is a script this
    pass cannot read, never that the PDK "resolves to no curated deck"."""
    layout, top = _layout(DBU, {M1: [(0, 0, 20, 20)]})
    monkeypatch.setattr(
        "klayout_tools.place_and_route_min_area_limits.script_deck_limits",
        lambda family: None,
    )

    report = _repair(layout, top)

    assert report["status"] == "skipped"
    assert report["patches"] == 0
    assert report["reason"] == unresolved_reason("asap7")
    assert "deck 'asap7' is a KLayout script" in report["reason"]
    assert "no curated deck" not in report["reason"]


def test_a_script_deck_with_no_floored_routed_layer_is_skipped_naming_the_script():
    """M4-M7 are routed but carry no ``*.A.1`` rule, so a layer map naming
    only them leaves nothing to floor: the reason names the transcribed
    limits and the script deck, not a curated deck the family does not
    have."""
    layout, top = _layout(DBU, {M4: [(0, 0, 20, 20)]})

    report = _repair(layout, top, routing_layers={M4, M5, M6, M7})

    assert report["status"] == "skipped"
    assert report["patches"] == 0
    assert report["reason"] == no_area_rule_reason("asap7")
    assert "KLayout script" in report["reason"]
    assert "curated deck" not in report["reason"]


def test_curated_and_unknown_families_keep_their_reasons():
    """The rewording is scoped to script decks: sky130's no-rule skip and an
    unknown family's skip read exactly as before #9447."""
    assert no_area_rule_reason("sky130A") == (
        "the curated deck for PDK variant 'sky130A' carries no plain "
        "minimum-area rule on any routed-net layer"
    )
    assert unresolved_reason("not-a-real-pdk") == (
        "PDK variant 'not-a-real-pdk' resolves to no curated deck, so no "
        "minimum-area rule is available to floor routed metal against"
    )
    assert plain_layer_limits("sky130A") is not None
    assert plain_layer_limits("not-a-real-pdk") is None


# --------------------------------------------------------------------------- #
# Differential oracle: the real deck, before and after.
# --------------------------------------------------------------------------- #


def _deck_counts(path) -> Counter:
    """Violations per rule the packaged ASAP7 deck reports on a GDS."""
    return Counter(
        violation["rule"]
        for violation in run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]
    )


@_needs_klayout
def test_the_deck_flags_exactly_the_area_rules_before_and_nothing_after(tmp_path):
    """Issue #9447's second acceptance criterion, measured by the authority
    rather than by this repo's own primitives: on the five-metal fixture the
    packaged deck reports exactly one violation per ``*.A.1`` category
    before the pass, and no violation of any kind afterwards -- in
    particular no new ``*.A.1``, ``*.W.*`` or ``*.S.*``."""
    layout, top = _layout(DBU, _victims())
    before = tmp_path / "before.gds"
    layout.write(str(before))
    assert _deck_counts(before) == Counter(
        {rule: 1 for rule, _, _, _ in FLOORS.values()}
    )

    assert _repair(layout, top)["status"] == "clean"
    after = tmp_path / "after.gds"
    layout.write(str(after))
    assert _deck_counts(after) == Counter()


@_needs_klayout
def test_the_deck_still_flags_a_violation_the_pass_refused_to_patch(tmp_path):
    """The boxed-in victim is the one ``*.A.1`` violation the deck sees
    before the pass, and -- because the pass drew nothing -- the only one it
    sees after: the spacing floor did reject the only patches available, and
    none of them reached the stream to become an ``M1.S.*`` violation."""
    layout, top = _layout(DBU, {M1: [(0, 0, 20, 20), *_BOXED_IN]})
    before = tmp_path / "before.gds"
    layout.write(str(before))
    counts = _deck_counts(before)
    assert counts == Counter({"M1.A.1": 1})

    assert _repair(layout, top)["status"] == "violations"
    after = tmp_path / "after.gds"
    layout.write(str(after))
    assert _deck_counts(after) == counts
