"""Check the CMOS row rule table: literal values, DBU rounding and citations.

Expected values come from the cited rule sources, never from the curated DRC
engine; the deck is only cross-checked against the grid's own table.
"""

from fractions import Fraction

import pytest

from _cmos_row_grid_support import (
    BOUNDS,
    DECK_LAYERS,
    FAMILIES,
    build,
    dbu,
    points,
    ref,
)
from klayout_tools import decks
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_grid import build_row_grid


def _rule_rejections(pdk):
    fam = FAMILIES[pdk]
    m1, _, via = fam["layers"]
    return [
        (dict(variant="other"), "unsupported_variant"),
        (dict(dbu_um=0), "invalid_dimension"),
        (dict(dbu_um=float("inf")), "invalid_dimension"),
        (dict(dbu_um=True), "invalid_dimension"),
        (dict(net=""), "invalid_net"),
        (dict(net=5), "invalid_net"),
        (dict(wire_width_dbu={m1: dbu(fam["width"][0]) - 1}), "invalid_width"),
        (dict(wire_width_dbu={m1: float(dbu(fam["width"][0]))}), "invalid_width"),
        (dict(wire_width_dbu={m1: True}), "invalid_width"),
        (dict(wire_width_dbu={fam["other"]: 200}), "unsupported_layer"),
        (dict(wire_width_dbu=140), "invalid_width"),
        (dict(wire_width_dbu={via: 200}), "unsupported_layer"),
    ]


@pytest.mark.parametrize("pdk", FAMILIES)
def test_rule_side_input_raises_a_named_error(pdk):
    for overrides, code in _rule_rejections(pdk):
        with pytest.raises(RowError) as exc:
            build(pdk, **overrides)
        assert exc.value.code == code, overrides
    with pytest.raises(RowError) as exc:
        build_row_grid(pdk="sg13g2", variant="sg13g2", dbu_um=0.001, bounds_dbu=BOUNDS)
    assert exc.value.code == "unsupported_pdk"


@pytest.mark.parametrize(
    "pdk,dbu_um,expected",
    [
        (
            "sky130",
            0.003,
            dict(
                width=(47, 47),
                space=(47, 47),
                wide=94,
                enclosures=[19, 29, 19, 29],
                via=50,
                via_space=57,
                pad=(108, 108),
                pitch=155,
            ),
        ),
        (
            "gf180mcu",
            0.004,
            dict(
                width=(58, 70),
                space=(58, 70),
                wide=75,
                enclosures=[0, 15, 15, 3, 15, 15],
                via=65,
                via_space=65,
                pad=(95, 95),
                pitch=165,
            ),
        ),
    ],
)
def test_rule_distances_round_up_to_whole_dbu(pdk, dbu_um, expected):
    fam = FAMILIES[pdk]
    m1, m2, _ = fam["layers"]
    grid = build(pdk, dbu_um=dbu_um)
    scale = Fraction(str(dbu_um))
    for rule in grid["rules"]:
        rule_um = Fraction(str(rule["value_um"]))
        measured = Fraction(rule["value_dbu"]) * scale
        if rule["id"] in ("m1.6", "m2.6"):
            measured *= scale
        assert measured >= rule_um, rule["id"]
    assert grid["wire_width_dbu"] == dict(zip((m1, m2), expected["width"], strict=True))
    assert grid["pad_dbu"] == dict(zip((m1, m2), expected["pad"], strict=True))
    assert grid["pitch_dbu"] == expected["pitch"]
    assert ref(grid, fam["ids"]["via"])["value_dbu"] == expected["via"]
    assert ref(grid, fam["ids"]["via_space"])["value_dbu"] == expected["via_space"]
    assert ref(grid, fam["ids"]["space"])["value_dbu"] == expected["space"][0]
    assert ref(grid, fam["ids"]["wide"])["value_dbu"] == expected["wide"]
    assert [ref(grid, i)["value_dbu"] for i in fam["enclosure_refs"]] == expected[
        "enclosures"
    ]


@pytest.mark.parametrize("pdk,dbu_um", [("sky130", 0.007), ("gf180mcu", 0.003)])
def test_a_scale_that_cannot_express_the_fixed_via_is_rejected(pdk, dbu_um):
    with pytest.raises(RowError) as exc:
        build(pdk, dbu_um=dbu_um)
    assert exc.value.code == "unsupported_scale"
    assert FAMILIES[pdk]["ids"]["via"] in str(exc.value)


@pytest.mark.parametrize("pdk", FAMILIES)
def test_every_rule_cites_its_source_and_matches_the_deck(pdk):
    fam = FAMILIES[pdk]
    grid = build(pdk)
    nominal = Fraction(str(decks.get_nominal_dbu(pdk)))
    deck = {r.id: r for r in decks.get_deck(pdk)}
    unmodeled = set(decks.get_unmodeled_rules(pdk))
    rules = grid["rules"]
    assert all(r["variant"] == fam["variant"] and r["source"] for r in rules)
    ids = [r["id"] for r in rules]
    assert len(ids) == len(set(ids))
    literals = {r["id"] for r in rules if r["deck"] is None}
    assert literals == fam["literal_rules"]
    assert (
        literals <= unmodeled
    )  # the deck discloses every rule the grid holds as a literal
    for rule in rules:
        if rule["deck"] is None:
            continue
        found = deck[rule["deck"]]
        if found.check == "area":
            value = Fraction(found.area_min_dbu2) * nominal**2
        else:
            value = Fraction(found.threshold_dbu) * nominal
        assert value == Fraction(str(rule["value_um"])), rule["id"]
        assert found.layer == DECK_LAYERS[rule["deck"].split(".")[0]], rule["id"]
    wide = [r for r in rules if r["threshold_um"] is not None]
    assert [r["threshold_um"] for r in wide] == [fam["threshold"]] * 2
    assert {r["id"] for r in wide} == (
        {"m1.3ab", "m2.3ab"} if pdk == "sky130" else {"M1.2b", "M2.2b"}
    )
    sources = " ".join(r["source"] for r in rules)
    if pdk == "sky130":
        assert "sky130A_mr.drc" in sources and "sky130.lydrc" in sources
    else:
        assert "metal.rb" in sources and "via.rb" in sources
        assert "22_Metaln_58.csv" in sources and "23_Vian_59.csv" in sources
    notes = {r["id"]: r["note"] for r in rules}
    assert notes[fam["ids"]["via"]] == "fixed size"
    if pdk == "sky130":
        assert all("router" in notes[i] for i in ("m1.6", "m2.6"))  # not enforced here
    else:
        assert all(
            "landing pad" in notes[i] for i in ("V1.3c", "V1.3d", "V1.4b", "V1.4c")
        )


def test_a_deck_that_loses_a_rule_fails_by_name(monkeypatch):
    from klayout_tools import cmos_row_rules

    deck = [r for r in decks.get_deck("sky130") if r.id != "via.width.1"]
    monkeypatch.setattr(cmos_row_rules, "get_deck", lambda pdk: deck)
    with pytest.raises(RowError) as exc:
        build("sky130")
    assert exc.value.code == "deck_rule_mismatch"
    assert "via.width.1" in str(exc.value) and "via.1a" in str(exc.value)


@pytest.mark.parametrize("pdk", FAMILIES)
def test_wider_wires_widen_the_tracks(pdk):
    fam = FAMILIES[pdk]
    m1, m2, _ = fam["layers"]
    clean = build(pdk)
    width = clean["pad_dbu"][m1] + 300
    grid = build(pdk, wire_width_dbu={m1: width, m2: dbu(fam["width"][1])})
    assert grid["wire_width_dbu"] == {m1: width, m2: dbu(fam["width"][1])}
    assert grid["pad_dbu"] == {m1: width, m2: clean["pad_dbu"][m2]}
    assert grid["pitch_dbu"] == max(
        width + dbu(fam["space"][0]), clean["pad_dbu"][m2] + dbu(fam["space"][1])
    )
    ids = points(grid)
    assert len(ids) == 2 * len(grid["xs"]) * len(grid["ys"])
    assert (m1, 2500, 1650) in ids
    assert ref(grid, fam["ids"]["width"])["value_dbu"] == dbu(fam["width"][0])
