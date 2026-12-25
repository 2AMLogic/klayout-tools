"""Tests for the gf180mcu deck's ESD implant (`ESD.*`) and guard-ring marker
(`GR.*`) rules and the disclosure of the upstream rules not transcribed
(issue #3792), plus the derived-region rules `ESD.3a`, `GR.4`, `GR.6`,
`GR.11`, `NW.1a_MV` and `coverage.drm_rule_ids` (issue #11142).

The gap these close: `klt drc --deck gf180mcu` reported `clean` for layouts
the PDK's own `esd.rb` / `guard_ring.rb` fail, because the curated deck had no
rule for the ESD (24/0) or GUARD_RING_MK (167/5) layers and did not say so.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.decks import DrcRule, get_deck, get_unmodeled_rules
from klayout_tools.decks.gf180mcu import (
    LAYER_NAMES,
    UNMODELED_RULES,
    UNTRANSCRIBED_RULES,
)
from klayout_tools.drc import run_drc
from klayout_tools.drc_coverage_fields import drm_rule_id_coverage

DOGBONE_GF180MCU = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "dogbone-terminal"
    / "example_gf180mcu.gds"
)
ESD = (24, 0)
COMP = (22, 0)
NPLUS = (32, 0)
NWELL = (21, 0)
DUALGATE = (55, 0)
PAD = (37, 0)
GUARD_RING_MK = (167, 5)
METAL_LAYERS = {
    "metal1": (34, 0),
    "metal2": (36, 0),
    "metal3": (42, 0),
    "metal4": (46, 0),
    "metal5": (81, 0),
    "metaltop": (53, 0),
}


def _write(path, shapes) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for (layer, datatype), items in shapes.items():
        index = layout.layer(layer, datatype)
        layout.set_info(index, kdb.LayerInfo(layer, datatype))
        for item in items:
            top.shapes(index).insert(item)
    layout.write(str(path))
    return str(path)


def test_new_rules_are_registered_with_provenance():
    deck = {rule.id: rule for rule in get_deck("gf180mcu")}
    expected = {
        "esd.width.1": "ESD.1",
        "esd.space.1": "ESD.2",
        "esd.overlap.comp.1": "ESD.4b",
        "esd.area.1": "ESD.5a",
        "esd.holes_area.1": "ESD.5b",
        "esd.separation.nplus.1": "ESD.8",
        "esd.separation.pplus.1": "ESD.8",
        "comp.separation.guard_ring_mk.1": "GR.2",
        "metaltop.separation.guard_ring_mk.1": "GR.2",
    }
    for rule_id, upstream in expected.items():
        provenance = deck[rule_id].provenance
        assert provenance is not None, rule_id
        assert provenance.rule_id == upstream
        assert provenance.source_path.endswith(("/esd.rb", "/guard_ring.rb")), rule_id
    assert LAYER_NAMES[ESD] == "ESD"
    assert LAYER_NAMES[GUARD_RING_MK] == "GUARD_RING_MK"


def test_esd_width_and_space_violations_are_flagged(tmp_path):
    # 0.5um-wide implant (< 0.6); two 1um-wide implants 0.5um apart (< 0.6).
    narrow = _write(tmp_path / "narrow.gds", {ESD: [kdb.Box(0, 0, 500, 2000)]})
    close = _write(
        tmp_path / "close.gds",
        {ESD: [kdb.Box(0, 0, 1000, 1000), kdb.Box(1500, 0, 2500, 1000)]},
    )
    assert run_drc(narrow, "gf180mcu")["rule_counts"]["esd.width.1"] >= 1
    assert run_drc(close, "gf180mcu")["rule_counts"]["esd.space.1"] >= 1


def test_comp_too_close_to_guard_ring_marker_is_flagged(tmp_path):
    near = _write(
        tmp_path / "near.gds",
        {
            COMP: [kdb.Box(0, 0, 1000, 1000)],
            GUARD_RING_MK: [kdb.Box(6000, 0, 20000, 20000)],  # 5um away
        },
    )
    far = _write(
        tmp_path / "far.gds",
        {
            COMP: [kdb.Box(0, 0, 1000, 1000)],
            GUARD_RING_MK: [kdb.Box(11_000, 0, 30_000, 20_000)],  # 10um away
        },
    )
    assert (
        run_drc(near, "gf180mcu")["rule_counts"]["comp.separation.guard_ring_mk.1"] >= 1
    )
    conforming = run_drc(far, "gf180mcu")
    assert "comp.separation.guard_ring_mk.1" not in conforming["rule_counts"]
    assert "comp.separation.guard_ring_mk.1" in conforming["coverage"]["rules_checked"]


def test_conforming_esd_is_clean_of_esd_rules(tmp_path):
    ok = _write(tmp_path / "ok.gds", {ESD: [kdb.Box(0, 0, 1000, 1000)]})
    report = run_drc(ok, "gf180mcu")
    assert not [r for r in report["rule_counts"] if r.startswith("esd.")]
    assert "esd.width.1" in report["coverage"]["rules_checked"]


def test_untranscribed_rules_are_disclosed_without_degrading_status():
    report = run_drc(str(DOGBONE_GF180MCU), "gf180mcu")
    coverage = report["coverage"]
    assert coverage["unmodeled_rules"] == sorted(UNMODELED_RULES)
    assert get_unmodeled_rules("gf180mcu") == sorted(UNMODELED_RULES)
    # The ESD/GR remainder is disclosed alongside the MT30/MSLOT ids (#3796).
    assert set(UNTRANSCRIBED_RULES) <= set(UNMODELED_RULES)
    # Disclosed, not graded (like `unchecked_rules`): a violation-free
    # gf180mcu layout stays `clean`, so `klt eval` / `klt signoff` can pass it.
    assert report["status"] == "clean"
    assert not coverage["skipped"]


def _assert_fires(tmp_path, rule_id, shapes) -> None:
    report = run_drc(_write(tmp_path / "violate.gds", shapes), "gf180mcu")
    assert report["rule_counts"].get(rule_id, 0) >= 1, report["rule_counts"]


def _assert_passes(tmp_path, rule_id, shapes) -> None:
    """``rule_id`` ran against real geometry and reported nothing."""
    report = run_drc(_write(tmp_path / "conform.gds", shapes), "gf180mcu")
    assert rule_id in report["coverage"]["rules_checked"]
    assert rule_id not in report["rule_counts"]


def test_derived_region_rules_carry_upstream_provenance():
    deck = {rule.id: rule for rule in get_deck("gf180mcu")}
    expected = {
        "esd.separation.ncomp.1": ("ESD.3a", "esd.rb"),
        "comp.width.guard_ring_mk.1": ("GR.6", "guard_ring.rb"),
        "guard_ring_mk.interacting.pad.1": ("GR.11", "guard_ring.rb"),
        "nwell.width.mv.1": ("NW.1a_MV", "nwell.rb"),
        **{
            f"{stem}.width.guard_ring_mk.1": ("GR.4", "guard_ring.rb")
            for stem in METAL_LAYERS
        },
    }
    for rule_id, (upstream, filename) in expected.items():
        provenance = deck[rule_id].provenance
        assert provenance is not None, rule_id
        assert provenance.rule_id == upstream, rule_id
        assert provenance.source_path.endswith(f"/{filename}"), rule_id


@pytest.mark.parametrize("gap,fires", [(590, True), (600, False)])
def test_esd_space_to_ncomp(tmp_path, gap, fires):
    shapes = {
        COMP: [kdb.Box(0, 0, 1000, 1000)],
        NPLUS: [kdb.Box(-200, -200, 1200, 1200)],
        ESD: [kdb.Box(1000 + gap, 0, 2600, 1000)],
    }
    check = _assert_fires if fires else _assert_passes
    check(tmp_path, "esd.separation.ncomp.1", shapes)


def test_esd_space_to_ncomp_is_measured_to_the_derived_region(tmp_path):
    # An unimplanted COMP, and Nplus over field, sit 0.1um from the implant:
    # neither is NCOMP. The NCOMP further along is far enough away.
    _assert_passes(
        tmp_path,
        "esd.separation.ncomp.1",
        {
            COMP: [kdb.Box(0, 0, 1000, 1000), kdb.Box(5000, 0, 6000, 1000)],
            NPLUS: [kdb.Box(0, 2100, 1000, 3000), kdb.Box(4900, -100, 6100, 1100)],
            ESD: [kdb.Box(1100, 0, 2100, 3000)],
        },
    )


@pytest.mark.parametrize("stem", list(METAL_LAYERS))
def test_metal_width_on_guard_ring(tmp_path, stem):
    rule_id = f"{stem}.width.guard_ring_mk.1"
    layer = METAL_LAYERS[stem]
    marker = {GUARD_RING_MK: [kdb.Box(0, 0, 20_000, 40_000)]}
    _assert_fires(tmp_path, rule_id, {**marker, layer: [kdb.Box(0, 0, 11_900, 40_000)]})
    _assert_passes(
        tmp_path, rule_id, {**marker, layer: [kdb.Box(0, 0, 12_000, 40_000)]}
    )


def test_comp_width_on_guard_ring(tmp_path):
    rule_id = "comp.width.guard_ring_mk.1"
    marker = {GUARD_RING_MK: [kdb.Box(0, 0, 20_000, 40_000)]}
    _assert_fires(tmp_path, rule_id, {**marker, COMP: [kdb.Box(0, 0, 15_900, 40_000)]})
    _assert_passes(tmp_path, rule_id, {**marker, COMP: [kdb.Box(0, 0, 16_000, 40_000)]})


@pytest.mark.parametrize(
    "layer,rule_id",
    [
        (METAL_LAYERS["metal1"], "metal1.width.guard_ring_mk.1"),
        (COMP, "comp.width.guard_ring_mk.1"),
    ],
)
def test_guard_ring_widths_select_only_shapes_sharing_area(tmp_path, layer, rule_id):
    # `not_outside`: a narrow shape that only abuts the marker, and one away
    # from it, are not guard-ring shapes.
    report = run_drc(
        _write(
            tmp_path / "beside.gds",
            {
                GUARD_RING_MK: [kdb.Box(0, 0, 20_000, 40_000)],
                layer: [
                    kdb.Box(20_000, 0, 21_000, 40_000),
                    kdb.Box(50_000, 0, 51_000, 40_000),
                ],
            },
        ),
        "gf180mcu",
    )
    assert rule_id in report["coverage"]["rules_checked"]
    assert rule_id not in report["rule_counts"]


def test_guard_ring_without_a_pad_layer_is_flagged(tmp_path):
    path = _write(
        tmp_path / "nopad.gds", {GUARD_RING_MK: [kdb.Box(0, 0, 20_000, 20_000)]}
    )
    report = run_drc(path, "gf180mcu")
    assert report["rule_counts"]["guard_ring_mk.interacting.pad.1"] == 1
    assert "37/0" not in report["coverage"]["layers_checked"]


def test_guard_ring_pad_is_per_marker_shape(tmp_path):
    rule_id = "guard_ring_mk.interacting.pad.1"
    marker = [kdb.Box(0, 0, 20_000, 20_000), kdb.Box(50_000, 0, 70_000, 20_000)]
    first_only = [kdb.Box(5000, 5000, 15_000, 15_000)]
    report = run_drc(
        _write(tmp_path / "one.gds", {GUARD_RING_MK: marker, PAD: first_only}),
        "gf180mcu",
    )
    assert report["rule_counts"][rule_id] == 1
    _assert_passes(
        tmp_path,
        rule_id,
        {
            GUARD_RING_MK: marker,
            PAD: [*first_only, kdb.Box(55_000, 5000, 65_000, 15_000)],
        },
    )


@pytest.mark.parametrize("width,fires", [(850, True), (860, False)])
def test_nwell_width_inside_dualgate(tmp_path, width, fires):
    shapes = {
        NWELL: [kdb.Box(0, 0, width, 4000)],
        DUALGATE: [kdb.Box(-1000, -1000, 3000, 5000)],
    }
    check = _assert_fires if fires else _assert_passes
    check(tmp_path, "nwell.width.mv.1", shapes)


def test_nwell_outside_dualgate_is_not_held_to_the_mv_rule(tmp_path):
    report = run_drc(
        _write(
            tmp_path / "lv.gds",
            {
                NWELL: [kdb.Box(0, 0, 500, 4000)],
                DUALGATE: [kdb.Box(500, 0, 3000, 4000)],  # abuts, no shared area
            },
        ),
        "gf180mcu",
    )
    assert "nwell.width.mv.1" not in report["rule_counts"]


def test_transcribed_ids_left_the_unmodeled_list():
    assert not {"ESD.3a", "GR.4", "GR.6", "GR.11", "NW.1a_MV"} & set(UNMODELED_RULES)
    still_excluded = {"ESD.3b", "ESD.9", "GR.1", "GR.3", "DV.1", "NW.1a_LV"}
    assert still_excluded <= set(UNMODELED_RULES)


def test_report_maps_deck_ids_to_drm_names(tmp_path):
    path = _write(tmp_path / "ok.gds", {ESD: [kdb.Box(0, 0, 1000, 1000)]})
    coverage = run_drc(path, "gf180mcu")["coverage"]
    drm = coverage["drm_rule_ids"]
    assert drm["esd.width.1"] == "ESD.1"
    # Skipped/inapplicable ids are mapped too.
    assert "nwell.width.mv.1" in coverage["rules_skipped"]
    assert drm["nwell.width.mv.1"] == "NW.1a_MV"
    ids = {*coverage["rules_checked"], *coverage["rules_skipped"]}
    assert {record["id"] for record in coverage["inapplicable"]} <= set(drm)
    provenance = {r.id: r.provenance for r in get_deck("gf180mcu")}
    assert drm == {i: provenance[i].rule_id for i in ids if provenance[i]}
    assert list(drm) == sorted(drm)
    # `rules_checked`/`inapplicable` keep their shape.
    assert all(isinstance(i, str) for i in coverage["rules_checked"])


def test_drm_map_follows_a_rule_selection(tmp_path):
    path = _write(tmp_path / "ok.gds", {ESD: [kdb.Box(0, 0, 1000, 1000)]})
    report = run_drc(path, "gf180mcu", rules=["esd.width.1"])
    assert report["coverage"]["drm_rule_ids"] == {"esd.width.1": "ESD.1"}


def test_drm_map_omits_rules_without_provenance():
    rule = DrcRule(
        id="x.width.1",
        description="no upstream citation",
        layer=(1, 0),
        check="width",
        threshold_dbu=1,
    )
    assert drm_rule_id_coverage([rule], ["x.width.1"], []) == {"drm_rule_ids": {}}
