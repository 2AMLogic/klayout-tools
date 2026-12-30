"""gf180mcu's gate Poly2/COMP rules: ``PL.4``, ``PL.5a``/``PL.5b`` and ``DF.6``
(issue #12046).

Until this issue the curated deck passed a MOSFET drawn with no Poly2 end cap,
or with field Poly2 abutting COMP. Each rule is a literal transcription of
``rule_decks/poly2.rb`` / ``comp.rb``, split 3.3V / 5V-6V by ``Dualgate``; see
:mod:`klayout_tools.decks.gf180mcu_gate`.

The fixture is the issue's: a 2 x 2 um COMP and one Poly2 box, in nm. Only the
gate rules are asserted, since the bare fixture draws no implant or tap.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_deck, get_unmodeled_rules
from klayout_tools.drc import list_deck_rules, run_drc
from klayout_tools.gen import _diff_pair_layout, _pcell_library, generate
from klayout_tools.gen_layer_params import (
    _diff_pair_layer_params,
    _esd_device_layer_params,
    _mos_array_layer_params,
)
from klayout_tools.gen_tap_pads import _esd_clearance_params, _ring_clearance_params
from test_drc_gf180mcu_cut_containment import COMP, POLY2, SRAMCORE, _layout

ENDCAP, ENDCAP_MV = "poly2.endcap.comp.1", "poly2.endcap.comp.mv.1"
SPACE, SPACE_MV = "poly2.separation.comp.1", "poly2.separation.comp.mv.1"
OVERHANG, OVERHANG_MV = "comp.enclosing.poly2.1", "comp.enclosing.poly2.mv.1"
GATE_RULES = (ENDCAP, ENDCAP_MV, SPACE, SPACE_MV, OVERHANG, OVERHANG_MV)

DUALGATE = (55, 0)
OTP_MK, YMTP_MK, MVSD, MVPSD = (173, 5), (86, 17), (210, 0), (11, 39)

ACTIVE = (COMP, (0, 0, 2000, 2000))
UNDER_DUALGATE = (DUALGATE, (-1000, -1000, 3000, 3000))


def _gate(x0=860, x1=1140, *, bottom=220, top=220):
    """A Poly2 stripe crossing the COMP with the given end caps (nm)."""
    return (POLY2, (x0, -bottom, x1, 2000 + top))


def _field(gap):
    """Field Poly2 ``gap`` nm above the COMP's top edge."""
    return (POLY2, (0, 2000 + gap, 2000, 2500 + gap))


FLUSH = _gate(top=0)
ABUTTING = _field(0)


def _gate_hits(tmp_path, *shapes, child=None):
    """``{gate rule id: violation count}`` for ``ACTIVE`` plus ``shapes``."""
    path = _layout(tmp_path, "gate.gds", [ACTIVE, *shapes], child=child)
    counts = run_drc(path, "gf180mcu")["rule_counts"]
    return {rule: n for rule, n in counts.items() if rule in GATE_RULES}


def test_flush_end_cap_reports_end_cap_and_overhang(tmp_path):
    assert set(_gate_hits(tmp_path, FLUSH)) == {ENDCAP, OVERHANG}


def test_abutting_field_poly_reports_space_but_no_overhang(tmp_path):
    """The COMP carries no gate, so ``DF.6`` does not apply to it, as in the
    runset (which also reports ``PL.4`` here)."""
    assert set(_gate_hits(tmp_path, ABUTTING)) == {ENDCAP, SPACE}


def test_abutting_field_poly_does_not_add_an_overhang_beside_a_real_gate(tmp_path):
    """A second COMP with a legal gate is selected by ``DF.6``; the abutted,
    gate-less one still is not."""
    other = [(COMP, (5000, 0, 7000, 2000)), (POLY2, (5860, -220, 6140, 2220))]
    assert set(_gate_hits(tmp_path, ABUTTING, *other)) == {ENDCAP, SPACE}


def test_normal_transistor_raises_no_gate_rule(tmp_path):
    fingers = [_gate(x, x + 280) for x in (240, 860, 1480)]
    assert _gate_hits(tmp_path, *fingers) == {}


@pytest.mark.parametrize("marked", [False, True])
def test_end_cap_threshold_is_0_22_um_in_both_columns(tmp_path, marked):
    """A wide gate keeps the 5V/6V overhang legal while the cap varies."""
    extra = [UNDER_DUALGATE] if marked else []
    rule = ENDCAP_MV if marked else ENDCAP
    assert _gate_hits(tmp_path, _gate(top=215), *extra) == {rule: 1}
    assert _gate_hits(tmp_path, _gate(top=220), *extra) == {}
    assert _gate_hits(tmp_path, _gate(bottom=215), *extra) == {rule: 1}


@pytest.mark.parametrize(
    ("marked", "gap", "expected"),
    [
        (False, 95, {SPACE: 1}),
        (False, 100, {}),
        (True, 295, {SPACE_MV: 1}),
        (True, 300, {}),
    ],
)
def test_field_poly_space_threshold(tmp_path, marked, gap, expected):
    extra = [UNDER_DUALGATE] if marked else []
    assert _gate_hits(tmp_path, _field(gap), *extra) == expected


@pytest.mark.parametrize(
    ("marked", "overhang", "expected"),
    [
        (False, 235, {OVERHANG: 1}),
        (False, 240, {}),
        (True, 395, {OVERHANG_MV: 1}),
        (True, 400, {}),
    ],
)
def test_overhang_threshold(tmp_path, marked, overhang, expected):
    extra = [UNDER_DUALGATE] if marked else []
    gate = _gate(overhang, overhang + 700)
    assert _gate_hits(tmp_path, gate, *extra) == expected


@pytest.mark.parametrize(
    ("shape", "expected"),
    [(FLUSH, {ENDCAP_MV, OVERHANG_MV}), (ABUTTING, {ENDCAP_MV, SPACE_MV})],
)
def test_under_dualgate_only_the_5v_rules_report(tmp_path, shape, expected):
    assert set(_gate_hits(tmp_path, shape, UNDER_DUALGATE)) == expected


@pytest.mark.parametrize("marker", [OTP_MK, YMTP_MK, MVSD, MVPSD])
@pytest.mark.parametrize("shape", [FLUSH, ABUTTING])
def test_marker_exclusions(tmp_path, marker, shape):
    cover = (marker, (-500, -500, 2500, 2500))
    assert _gate_hits(tmp_path, shape, cover) == {}


@pytest.mark.parametrize("marker", [OTP_MK, YMTP_MK])
def test_otp_and_ymtp_are_clips(tmp_path, marker):
    """The part of the device outside the marker is still checked."""
    upper = (marker, (-500, 1000, 2500, 2500))
    assert set(_gate_hits(tmp_path, FLUSH, upper)) == {ENDCAP, OVERHANG}


@pytest.mark.parametrize("marker", [MVSD, MVPSD])
def test_comp_touching_an_ldmos_drain_marker_is_skipped_whole(tmp_path, marker):
    """The documented approximation: clipping there, as the pinned runset
    does, reports the PDK's own 10V PCells."""
    upper = (marker, (-500, 1000, 2500, 2500))
    assert _gate_hits(tmp_path, FLUSH, upper) == {}


def test_sramcore_excludes_only_the_overhang_at_3v3(tmp_path):
    """``df6_exclude`` names ``sramcore``; ``PL.4``/``PL.5_LV`` do not."""
    cover = (SRAMCORE, (-500, -500, 2500, 2500))
    assert set(_gate_hits(tmp_path, FLUSH, cover)) == {ENDCAP}
    assert set(_gate_hits(tmp_path, ABUTTING, cover)) == {ENDCAP, SPACE}


def test_sramcore_also_excludes_the_5v_field_space(tmp_path):
    cover = (SRAMCORE, (-500, -500, 2500, 2800))
    shapes = [_field(200), UNDER_DUALGATE]
    assert _gate_hits(tmp_path, *shapes) == {SPACE_MV: 1}
    assert _gate_hits(tmp_path, *shapes, cover) == {}


def test_gate_drawn_in_a_child_cell_is_checked(tmp_path):
    hits = _gate_hits(tmp_path, FLUSH, child=((POLY2,), (0, 0)))
    assert set(hits) == {ENDCAP, OVERHANG}


def test_native_ids_are_cited_and_no_longer_listed_unmodeled():
    cited = {
        rule.id: rule.provenance.rule_id
        for rule in get_deck("gf180mcu")
        if rule.id in GATE_RULES
    }
    assert cited == {
        ENDCAP: "PL.4_LV",
        ENDCAP_MV: "PL.4_MV",
        SPACE: "PL.5a_LV",
        SPACE_MV: "PL.5a_MV",
        OVERHANG: "DF.6_LV",
        OVERHANG_MV: "DF.6_MV",
    }
    native = {
        f"{r}_{c}" for r in ("PL.4", "PL.5a", "PL.5b", "DF.6") for c in ("LV", "MV")
    }
    assert native.isdisjoint(get_unmodeled_rules("gf180mcu"))


@pytest.mark.parametrize("marker", [MVSD, MVPSD])
def test_ldmos_marker_on_poly_alone_clips_the_end_cap(tmp_path, marker):
    """The marker stops 50 nm short of the COMP, so only Poly2 is clipped, to a
    50 nm cap, as ``poly2.not(mvsd).not(mvpsd)`` does."""
    over_cap = (marker, (-200, 2050, 2200, 5050))
    assert _gate_hits(tmp_path, _gate(top=300)) == {}
    assert _gate_hits(tmp_path, _gate(top=300), over_cap) == {ENDCAP: 1}


@pytest.mark.parametrize("marker", [MVSD, MVPSD])
def test_field_poly_inside_an_ldmos_marker_is_not_spaced(tmp_path, marker):
    cover = (marker, (-100, 2010, 2100, 2600))
    assert _gate_hits(tmp_path, _field(50)) == {SPACE: 1}
    assert _gate_hits(tmp_path, _field(50), cover) == {}


def test_sramcore_is_selected_on_what_the_otp_clip_leaves(tmp_path):
    """``poly_pl_mv.outside(sramcore)``: OTP cuts the stripe in two, and only
    the half reaching ``SramCore`` is dropped."""
    shapes = [
        (DUALGATE, (-1000, -1000, 7000, 3000)),
        (POLY2, (0, 0, 6000, 400)),
        (COMP, (4000, 600, 5800, 1800)),
        (OTP_MK, (1000, -200, 3000, 600)),
        (SRAMCORE, (-100, -100, 1400, 500)),
    ]
    path = _layout(tmp_path, "split.gds", shapes)
    assert run_drc(path, "gf180mcu")["rule_counts"].get(SPACE_MV) == 1


def test_poly_merely_touching_sramcore_is_still_outside_it(tmp_path):
    touching = (SRAMCORE, (-500, 2700, 2500, 3000))
    shapes = [_field(200), UNDER_DUALGATE, touching]
    assert _gate_hits(tmp_path, *shapes) == {SPACE_MV: 1}


@pytest.mark.parametrize("splits", [2, 13])
def test_ringless_diff_pair_tap_pads_clear_the_end_caps(tmp_path, splits):
    """At 13 splits the row is wide enough for a bottom tap pad under the
    gates, not only at the corners."""
    root = tmp_path / "pdk"
    make_install(root, "gf180mcuD", assets=())
    gds = tmp_path / "diff_pair.gds"
    report = generate(
        {
            "generator": "diff_pair",
            "pdk": {"variant": "gf180mcuD", "root": str(root)},
            "params": {
                "splits": splits,
                "l_um": 0.7,
                "voltage_flavor": "medium_voltage",
                "add_guard_ring": False,
            },
            "options": {"output": str(gds)},
        }
    )
    bottom = [
        port["y_um"] + port["width_um"] / 2
        for port in report["ports"]
        if port["name"].startswith("TAP_PAD") and port["direction_deg"] == 270
    ]
    assert len(bottom) == (2 if splits == 2 else 3)
    assert bottom == pytest.approx([-0.55] * len(bottom))
    counts = run_drc(str(gds), "gf180mcu")["rule_counts"]
    assert {rule: n for rule, n in counts.items() if rule in GATE_RULES} == {}


def test_clearance_follows_the_family_not_the_end_cap_length():
    """A family sharing gf180mcu's end-cap length inherits none of its
    spacing."""
    assert _ring_clearance_params("gf180mcu") == {"tap_poly_space_um": 0.3}
    assert _ring_clearance_params("sky130") == {"tap_poly_space_um": 0.0}
    assert _esd_clearance_params("sky130") == {
        "tap_poly_space_um": 0.0,
        "gate_pad_clearance_um": 0.0,
    }
    shared_cap = _diff_pair_layout(2.0, 0.7, 2, True, bottom_endcap_um=0.25)
    assert shared_cap["ring_offset_um"][0] == shared_cap["ring_offset_um"][1]


@pytest.mark.parametrize(
    "extra",
    [
        {"add_guard_ring": True},
        {"add_guard_ring": False, "rows": 1, "cols": 11, "dummy": 0},
    ],
    ids=["ringed", "ringless"],
)
def test_mos_array_ring_and_tap_pads_clear_the_end_caps(tmp_path, extra):
    """At this padding the `well_box` margin plus `ring_padding_um` is 0.50um,
    0.05um short of the end cap plus `PL.5a_MV`."""
    root = tmp_path / "pdk"
    make_install(root, "gf180mcuD", assets=())
    gds = tmp_path / "mos_array.gds"
    report = generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": "gf180mcuD", "root": str(root)},
            "params": {
                "l_um": 0.7,
                "voltage_flavor": "medium_voltage",
                "ring_padding_um": 0.35,
                **extra,
            },
            "options": {"output": str(gds)},
        }
    )
    counts = run_drc(str(gds), "gf180mcu")["rule_counts"]
    assert {rule: n for rule, n in counts.items() if rule in GATE_RULES} == {}
    # The reported geometry follows the drawn one.
    layout = kdb.Layout()
    layout.read(str(gds))
    drawn = layout.top_cell().dbbox()
    assert [report["bbox_um"][k] for k in ("x0", "y0", "x1", "y1")] == pytest.approx(
        [drawn.left, drawn.bottom, drawn.right, drawn.top]
    )
    if not extra["add_guard_ring"]:
        bottom = [
            port["y_um"] + port["width_um"] / 2
            for port in report["ports"]
            if port["name"].startswith("TAP_PAD") and port["direction_deg"] == 270
        ]
        assert bottom == pytest.approx([-0.55] * len(bottom))
        assert len(bottom) > 2


_PARALLEL = {
    "rows": 1,
    "cols": 5,
    "dummy": 0,
    "fingers": 3,
    "finger_topology": "parallel",
    "ring_padding_um": 0.1,
}


@pytest.mark.parametrize(
    "generator, extra",
    [
        ("mos_array", {**_PARALLEL, "add_guard_ring": False}),
        ("mos_array", {**_PARALLEL, "add_guard_ring": True}),
        ("diff_pair", {"splits": 13, "add_guard_ring": False, "ring_padding_um": 0.0}),
        ("diff_pair", {"splits": 13, "add_guard_ring": True, "ring_padding_um": 0.0}),
        ("esd_device", {"add_guard_ring": True, "ring_padding_um": 0.0}),
    ],
    ids=["mos-ringless", "mos-ringed", "pair-ringless", "pair-ringed", "esd"],
)
def test_ring_and_tap_pads_clear_the_gate_poly_above(tmp_path, generator, extra):
    """No end cap on top: the poly comb or gate pad itself is what the top
    ring side or tap pads must keep `PL.5a_MV` away from."""
    root = tmp_path / "pdk"
    make_install(root, "gf180mcuD", assets=())
    gds = tmp_path / "device.gds"
    report = generate(
        {
            "generator": generator,
            "pdk": {"variant": "gf180mcuD", "root": str(root)},
            "params": {"l_um": 0.7, "voltage_flavor": "medium_voltage", **extra},
            "options": {"output": str(gds)},
        }
    )
    counts = run_drc(str(gds), "gf180mcu")["rule_counts"]
    assert {rule: n for rule, n in counts.items() if rule in GATE_RULES} == {}
    layout = kdb.Layout()
    layout.read(str(gds))
    drawn = layout.top_cell().dbbox()
    assert [report["bbox_um"][k] for k in ("x0", "y0", "x1", "y1")] == pytest.approx(
        [drawn.left, drawn.bottom, drawn.right, drawn.top]
    )


@pytest.mark.parametrize(
    "name, layer_params, added",
    [
        (
            "mos_array",
            _mos_array_layer_params,
            ["tap_poly_space_um", "gap_contact_enclosure_um"],
        ),
        (
            "diff_pair",
            _diff_pair_layer_params,
            ["tap_poly_space_um", "gap_contact_enclosure_um", "row_poly_space_um"],
        ),
        (
            "esd_device",
            _esd_device_layer_params,
            ["gate_pad_clearance_um", "tap_poly_space_um", "gap_contact_enclosure_um"],
        ),
    ],
)
def test_pcell_vector_saved_without_the_new_params_replays(name, layer_params, added):
    """KLayout replays a saved PCell's values by position, so a parameter
    declared anywhere but last shifts every value after it."""
    lib = _pcell_library()
    decl = lib.layout().pcell_declaration(name)
    names = [p.name for p in decl.get_parameters()]
    assert names[-len(added) :] == added
    layout = kdb.Layout()
    layout.dbu = 0.001
    resolved = layer_params({"variant": "gf180mcuD"}, {"flavor": "nfet"})
    values = {**resolved, **dict.fromkeys(added, 0.0)}
    current = layout.cell(layout.add_pcell_variant(lib, decl.id(), values))
    saved = list(current.pcell_parameters())[: -len(added)]
    replayed = layout.cell(layout.add_pcell_variant(lib, decl.id(), saved))
    assert not replayed.dbbox().empty()
    assert replayed.dbbox() == current.dbbox()


def test_list_rules_names_the_sramcore_selection():
    rules = {r["id"]: r for r in list_deck_rules("gf180mcu")["rules"]}
    assert rules[SPACE_MV]["derived_layer"]["outside_layers"] == ["108/5"]
    assert "outside_layers" not in rules[SPACE]["derived_layer"]
