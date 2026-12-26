"""Cross-layer lateral (side-by-side) coupling for `klt extract
--parasitics --critical-net` (issue #11237), through the real extractor.

Two conductors on *different* layers running side by side without
overlapping -- a gate poly line beside a local-interconnect line -- get no
coupling element from the vertical-overlap pass (it charges overlap area
only) or the same-layer sidewall pass (it compares nets within one metal
level). `PARASITICS.cross_layer_sidewalls` curates that term as `CrossLayerRC`
rows, and the pass in `klayout_tools.extract_parasitics_cross` charges it.
No built-in deck curates a row, so every test here that expects a coupling
value installs a deck of its own; the stock deck's part is the gap report.
The pass itself, on hand-built regions, is `test_extract_cross_layer_pass`.

sky130 fixtures, 0.001 um database units: poly 66/20 (label 66/5), li1
`metals[0]` 67/20 (label 67/5), met1 `metals[1]` 68/20 (label 68/5), licon
66/44 (poly to li1), mcon 67/44 (li1 to met1)."""

from __future__ import annotations

import dataclasses
import json

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_mod
from klayout_tools.decks import ParasiticsDeck, sky130
from klayout_tools.decks.parasitics import CrossLayerRC
from klayout_tools.extract import run_extract

COEF_FF_UM = 0.05
LOOKBACK_UM = 0.3
POLY_LI1 = CrossLayerRC("poly", 0, COEF_FF_UM, LOOKBACK_UM)
CROSS_ONLY = dataclasses.replace(sky130.PARASITICS, cross_layer_sidewalls=(POLY_LI1,))


def _layout(shapes: list[tuple]) -> kdb.Layout:
    """``("box", (layer, datatype), (x1, y1, x2, y2))`` draws a box and
    ``("label", (layer, datatype), "NAME", (x, y))`` a label, in um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for kind, (layer, datatype), *rest in shapes:
        if kind == "box":
            top.shapes(layout.layer(layer, datatype)).insert(kdb.DBox(*rest[0]))
        else:
            top.shapes(layout.layer(layer, datatype)).insert(
                kdb.DText(rest[0], kdb.DTrans(*rest[1]))
            )
    return layout


def _centre(box):
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _side_by_side(
    poly_box=(0, 0, 10, 0.2),
    li1_box=(0, 0.4, 10, 0.6),
    poly_label="A",
    li1_label="B",
    extra=(),
) -> kdb.Layout:
    """Issue #11237's reproduction: a poly wire and an li1 wire, each 10 um
    long and 0.2 um wide, 0.2 um apart, no overlap."""
    return _layout(
        [
            ("box", (66, 20), poly_box),
            ("label", (66, 5), poly_label, _centre(poly_box)),
            ("box", (67, 20), li1_box),
            ("label", (67, 5), li1_label, _centre(li1_box)),
            *extra,
        ]
    )


def _install_deck(monkeypatch, deck: ParasiticsDeck) -> None:
    monkeypatch.setattr(extract_mod, "get_parasitics_deck", lambda name: deck)


def _run(tmp_path, layout, **kwargs):
    """One ``--parasitics`` sky130 run: the report, its ``parasitics``
    block, that block's ``nets[]`` by name, and the written ``Ccc_*``
    cards as split fields."""
    path = tmp_path / "cross.gds"
    layout.write(str(path))
    netlist = tmp_path / "cross.spice"
    report = run_extract(
        str(path), "sky130", output=str(netlist), parasitics=True, **kwargs
    )
    para = report["parasitics"]
    by_net = {entry["net"]: entry for entry in para["nets"]}
    cards = [
        line.split()
        for line in netlist.read_text().splitlines()
        if line.startswith("Ccc_")
    ]
    return report, para, by_net, cards


def _ground(by_net):
    return {
        name: (entry["capacitance_ff"], entry["resistance_ohm"])
        for name, entry in by_net.items()
    }


# ---------------------------------------------------------------------------
# Acceptance: coefficient x facing length, and the gap when none is set
# ---------------------------------------------------------------------------


def test_coupling_equals_coefficient_times_facing_length(tmp_path, monkeypatch):
    """The issue's acceptance: with a poly/li1 coefficient whose lookback
    exceeds the 0.2 um spacing and both nets critical, `A`-`B` coupling is
    coefficient x 10 um of facing edge, as one `C` card."""
    _install_deck(monkeypatch, CROSS_ONLY)
    _, para, by_net, cards = _run(tmp_path, _side_by_side(), critical_nets=["A", "B"])
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(COEF_FF_UM * 10)
    assert by_net["A"]["coupled"] == [
        {
            "net": "B",
            "net_id": by_net["B"]["net_id"],
            "capacitance_ff": pytest.approx(0.5),
            "levels": [],
            "lateral_levels": [],
            "cross_layer_pairs": [["poly", 0]],
        }
    ]
    assert by_net["B"]["coupled"][0]["cross_layer_pairs"] == [["poly", 0]]
    assert cards == [["Ccc_A_B", "A__par", "B__par", "5e-16"]]


def test_row_roles_may_be_written_in_either_order(tmp_path, monkeypatch):
    """``CrossLayerRC(0, "poly")`` is the same pair as ``("poly", 0)``."""
    _install_deck(
        monkeypatch,
        dataclasses.replace(
            sky130.PARASITICS,
            cross_layer_sidewalls=(CrossLayerRC(0, "poly", COEF_FF_UM, LOOKBACK_UM),),
        ),
    )
    _, para, by_net, _ = _run(tmp_path, _side_by_side(), critical_nets=["A", "B"])
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.5)
    assert by_net["A"]["coupled"][0]["cross_layer_pairs"] == [["poly", 0]]


def test_coupling_is_additive_and_leaves_ground_terms_alone(tmp_path, monkeypatch):
    """Like the same-layer pass, this charge is not deducted from either
    net's ground term: each net's ground capacitance and resistance is the
    stock deck's own value for the same layout."""
    layout = _side_by_side()
    _install_deck(monkeypatch, CROSS_ONLY)
    _, para, by_net, _ = _run(tmp_path, layout, critical_nets=["A", "B"])
    _install_deck(monkeypatch, sky130.PARASITICS)
    _, stock, stock_by_net, stock_cards = _run(
        tmp_path, layout, critical_nets=["A", "B"]
    )
    assert stock["cc_count"] == 0 and stock_cards == []
    assert _ground(by_net) == _ground(stock_by_net)
    assert para["total_capacitance_ff"] == stock["total_capacitance_ff"]
    assert para["total_resistance_ohm"] == stock["total_resistance_ohm"]


def test_without_a_coefficient_the_pair_is_reported_as_a_gap(tmp_path, monkeypatch):
    """The issue's acceptance, second half: on the stock deck the report
    lists `poly`/`li1` as uncurated, and nothing else changes -- the
    capacitances are the hand-computed area + fringe terms, there is no
    coupling element, and no new warning fires."""
    _install_deck(monkeypatch, sky130.PARASITICS)
    report, para, by_net, cards = _run(
        tmp_path, _side_by_side(), critical_nets=["A", "B"]
    )
    gaps = para["cross_layer_pairs_without_coefficient"]
    assert ("poly", 0, 66, 20, 67, 20) in {
        (
            g["role_a"],
            g["role_b"],
            g["layer_a"],
            g["datatype_a"],
            g["layer_b"],
            g["datatype_b"],
        )
        for g in gaps
    }
    poly, li1 = sky130.PARASITICS.poly, sky130.PARASITICS.metals[0]
    # Each bar: 10 x 0.2 um area, 20.4 um perimeter.
    assert by_net["A"]["capacitance_ff"] == pytest.approx(
        2.0 * poly.cap_area_ff_um2 + 20.4 * poly.cap_perim_ff_um
    )
    assert by_net["B"]["capacitance_ff"] == pytest.approx(
        2.0 * li1.cap_area_ff_um2 + 20.4 * li1.cap_perim_ff_um
    )
    assert by_net["A"]["coupled"] == [] and by_net["B"]["coupled"] == []
    assert para["cc_count"] == 0 and cards == []
    assert "cross_layer_pairs" not in json.dumps(para["nets"])
    assert report["warnings"] == []


def test_curated_pair_leaves_the_gap_list(tmp_path, monkeypatch):
    """A pair with a row is not a gap; the deck's other pairs still are."""
    _install_deck(monkeypatch, CROSS_ONLY)
    _, para, _, _ = _run(tmp_path, _side_by_side(), critical_nets=["A", "B"])
    gaps = para["cross_layer_pairs_without_coefficient"]
    pairs = {(g["role_a"], g["role_b"]) for g in gaps}
    assert ("poly", 0) not in pairs
    assert ("poly", 1) in pairs and (0, 1) in pairs


# ---------------------------------------------------------------------------
# Acceptance: zero from this pass
# ---------------------------------------------------------------------------


def _joined_by_licon():
    """The reproduction with both bars labelled `A` and a licon spanning
    the gap between them: one net, on two layers."""
    return _side_by_side(li1_label="A", extra=[("box", (66, 44), (0, 0, 0.2, 0.6))])


def _with_third_net():
    return _side_by_side(
        extra=[
            ("box", (67, 20), (20, 0.4, 22, 0.6)),
            ("label", (67, 5), "C", (21, 0.5)),
        ]
    )


@pytest.mark.parametrize(
    ("layout", "critical", "row"),
    [
        pytest.param(
            _side_by_side(li1_box=(0, 0.5, 10, 0.7)),
            ["A", "B"],
            POLY_LI1,
            id="spacing-beyond-lookback",
        ),
        pytest.param(
            _side_by_side(),
            ["A", "B"],
            CrossLayerRC("poly", 0, COEF_FF_UM, 0.2),
            id="spacing-equal-to-lookback",
        ),
        pytest.param(_joined_by_licon(), ["A"], POLY_LI1, id="same-net"),
        pytest.param(_side_by_side(), ["C"], POLY_LI1, id="neither-net-critical"),
        pytest.param(
            _side_by_side(li1_box=(0, 0, 10, 0.2)),
            ["A", "B"],
            POLY_LI1,
            id="fully-overlapping-shapes",
        ),
    ],
)
def test_zero_coupling_cases(tmp_path, monkeypatch, layout, critical, row):
    """Each edge case the acceptance names: spacing at or beyond the
    lookback, the same net, neither net critical, and fully overlapping
    shapes all contribute nothing -- no capacitor, no card, and no
    `cross_layer_pairs` key on any pair."""
    _install_deck(
        monkeypatch,
        dataclasses.replace(sky130.PARASITICS, cross_layer_sidewalls=(row,)),
    )
    _, para, by_net, cards = _run(tmp_path, layout, critical_nets=critical)
    assert para["cc_count"] == 0
    assert para["total_coupling_capacitance_ff"] == 0.0
    assert cards == []
    assert all(entry["coupled"] == [] for entry in para["nets"])


def test_same_net_needs_a_connection_not_a_shared_label(tmp_path, monkeypatch):
    """Two disconnected shapes that merely share one label are two nets
    (issue #9516), so they are a genuine cross-layer pair."""
    _install_deck(monkeypatch, CROSS_ONLY)
    _, para, _, cards = _run(
        tmp_path, _side_by_side(li1_label="A"), critical_nets=["A"]
    )
    assert [entry["net"] for entry in para["nets"]] == ["A", "A"]
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.5)
    assert len(cards) == 1


# ---------------------------------------------------------------------------
# One card per pair, with the sum
# ---------------------------------------------------------------------------


def test_cross_and_vertical_coupling_share_one_card(tmp_path, monkeypatch):
    """A metal-to-metal (different level) pair with two kinds of coupling:
    `B`'s met1 covers 1.5 um of `A`'s li1 (vertical overlap, 0.3 um^2 x
    li1/met1's `metal_overlaps[0]`) and `B`'s other bar runs beside `A`'s
    li1 0.2 um away (cross-layer, 2 um x the row). One entry, one `C` card,
    the sum."""
    layout = _layout(
        [
            ("box", (67, 20), (0, 0, 2, 0.2)),
            ("label", (67, 5), "A", (1, 0.1)),
            ("box", (68, 20), (0.5, 0, 2.5, 0.2)),
            ("box", (68, 20), (0, 0.4, 2.5, 0.6)),
            ("box", (68, 20), (2.3, 0, 2.4, 0.6)),
            ("label", (68, 5), "B", (1, 0.5)),
        ]
    )
    row = CrossLayerRC(0, 1, 0.03, LOOKBACK_UM)
    vertical = 0.3 * sky130.PARASITICS.metal_overlaps[0]
    cross = 2.0 * row.cap_ff_um

    def run(deck):
        _install_deck(monkeypatch, deck)
        return _run(tmp_path, layout, critical_nets=["A", "B"])

    _, both, by_net, cards = run(
        dataclasses.replace(sky130.PARASITICS, cross_layer_sidewalls=(row,))
    )
    assert both["cc_count"] == 1
    assert both["total_coupling_capacitance_ff"] == pytest.approx(vertical + cross)
    assert by_net["A"]["coupled"] == [
        {
            "net": "B",
            "net_id": by_net["B"]["net_id"],
            "capacitance_ff": pytest.approx(vertical + cross),
            "levels": [[0, 1]],
            "lateral_levels": [],
            "cross_layer_pairs": [[0, 1]],
        }
    ]
    assert len(cards) == 1
    assert float(cards[0][3]) == pytest.approx((vertical + cross) * 1e-15)

    _, cross_only, _, _ = run(
        dataclasses.replace(
            sky130.PARASITICS, metal_overlaps=(), cross_layer_sidewalls=(row,)
        )
    )
    _, vertical_only, _, _ = run(sky130.PARASITICS)
    assert cross_only["total_coupling_capacitance_ff"] == pytest.approx(cross)
    assert vertical_only["total_coupling_capacitance_ff"] == pytest.approx(vertical)
    # Only the vertical pass moves charge off the ground term.
    assert both["total_capacitance_ff"] == vertical_only["total_capacitance_ff"]
    assert cross_only["total_capacitance_ff"] > both["total_capacitance_ff"]


def test_cross_and_same_layer_coupling_share_one_card(tmp_path, monkeypatch):
    """`A` and `B` are li1 bars 0.2 um apart (same-layer sidewall coupling,
    2 um x li1's `metal_sidewalls[0]`), and `B` also carries a met1 bar over
    its own li1 that faces `A`'s li1 across the same gap (cross-layer, 2 um
    x the row). One entry, one `C` card, the sum."""
    layout = _layout(
        [
            ("box", (67, 20), (0, 0, 2, 0.2)),
            ("label", (67, 5), "A", (1, 0.1)),
            ("box", (67, 20), (0, 0.4, 2, 0.6)),
            ("label", (67, 5), "B", (1, 0.5)),
            ("box", (68, 20), (0, 0.4, 2, 0.6)),
            ("box", (67, 44), (0.9, 0.45, 1.1, 0.65)),
        ]
    )
    row = CrossLayerRC(0, 1, 0.03, LOOKBACK_UM)
    _install_deck(
        monkeypatch,
        dataclasses.replace(sky130.PARASITICS, cross_layer_sidewalls=(row,)),
    )
    _, para, by_net, cards = _run(tmp_path, layout, critical_nets=["A", "B"])
    expected = 2.0 * (sky130.PARASITICS.metal_sidewalls[0] + row.cap_ff_um)
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(expected)
    assert by_net["A"]["coupled"] == [
        {
            "net": "B",
            "net_id": by_net["B"]["net_id"],
            "capacitance_ff": pytest.approx(expected),
            "levels": [],
            "lateral_levels": [0],
            "cross_layer_pairs": [[0, 1]],
        }
    ]
    assert len(cards) == 1


def test_two_role_pairs_on_one_net_pair_are_listed_in_order(tmp_path, monkeypatch):
    """`B`'s li1 runs 0.2 um above `A`'s poly and `B`'s met1 0.8 um above
    it: two rows feed the one `A`-`B` pair, which takes both charges and
    names both pairs, `"poly"` first."""
    layout = _layout(
        [
            ("box", (66, 20), (0, 0, 10, 0.2)),
            ("label", (66, 5), "A", (5, 0.1)),
            ("box", (67, 20), (0, 0.4, 10, 0.6)),
            ("label", (67, 5), "B", (5, 0.5)),
            ("box", (68, 20), (0, 1.0, 10, 1.2)),
            ("box", (67, 44), (5, 0.5, 5.2, 1.1)),
        ]
    )
    rows = (
        CrossLayerRC(1, "poly", 0.02, 1.0),
        CrossLayerRC("poly", 0, 0.05, LOOKBACK_UM),
    )
    _install_deck(
        monkeypatch, dataclasses.replace(sky130.PARASITICS, cross_layer_sidewalls=rows)
    )
    _, para, by_net, cards = _run(tmp_path, layout, critical_nets=["A", "B"])
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.5 + 0.2)
    assert by_net["A"]["coupled"][0]["cross_layer_pairs"] == [["poly", 0], ["poly", 1]]
    assert len(cards) == 1


# ---------------------------------------------------------------------------
# A run without a critical-net selection is the report it always was
# ---------------------------------------------------------------------------


def test_run_without_critical_nets_is_unchanged_by_a_curated_deck(
    tmp_path, monkeypatch
):
    """A deck that curates a row changes nothing in a run that names no
    critical net: same `parasitics` block, same warnings, same netlist, and
    no `cross_layer_pairs_without_coefficient` key."""
    layout = _side_by_side()
    _install_deck(monkeypatch, CROSS_ONLY)
    _, curated, _, curated_cards = _run(tmp_path, layout)
    _install_deck(monkeypatch, sky130.PARASITICS)
    report, stock, _, stock_cards = _run(tmp_path, layout)
    assert json.dumps(curated, sort_keys=True) == json.dumps(stock, sort_keys=True)
    assert curated["cc_count"] == 0
    assert "cross_layer_pairs_without_coefficient" not in curated
    assert report["warnings"] == []
    assert curated_cards == stock_cards == []


# ---------------------------------------------------------------------------
# The slim histogram and the gap report
# ---------------------------------------------------------------------------


def test_slim_histogram_buckets_cross_layer_pairs(tmp_path, monkeypatch):
    """`coupling_by_layer_pair` keys a cross-layer pair `"<role>/<role>"`,
    the spelling its `levels` buckets use."""
    _install_deck(monkeypatch, CROSS_ONLY)
    path = tmp_path / "cross.gds"
    _side_by_side().write(str(path))
    report = run_extract(
        str(path),
        "sky130",
        output=str(tmp_path / "cross.spice"),
        spef_output=str(tmp_path / "cross.spef"),
        parasitics=True,
        critical_nets=["A", "B"],
        report_parasitics="slim",
    )
    assert report["parasitics"]["coupling_by_layer_pair"] == {
        "poly/0": {"count": 1, "capacitance_ff": 0.5}
    }


def test_gap_field_is_absent_without_a_critical_net_selection(tmp_path, monkeypatch):
    """The gap list appears only for a run that requested critical nets,
    however it requested them, and never brings a warning of its own."""
    _install_deck(monkeypatch, sky130.PARASITICS)
    report, para, _, _ = _run(tmp_path, _with_third_net())
    assert "cross_layer_pairs_without_coefficient" not in para

    for kwargs in (
        {"critical_nets": ["A"]},
        {"critical_net_patterns": ["B*"]},
        {"critical_net_all": True},
    ):
        _, para, _, _ = _run(tmp_path, _with_third_net(), **kwargs)
        gaps = para["cross_layer_pairs_without_coefficient"]
        assert ("poly", 0, 66, 20, 67, 20) in {
            (
                g["role_a"],
                g["role_b"],
                g["layer_a"],
                g["datatype_a"],
                g["layer_b"],
                g["datatype_b"],
            )
            for g in gaps
        }
        assert len(gaps) == 21  # poly and six metal levels
        assert not any("cross_layer" in w for w in report["warnings"])
    assert report["warnings"] == []
