"""SG13G2 GatPoly capacitance under ``--parasitics`` (issue #12312): the
poly-to-substrate term, the same-layer sidewall between two nets' field poly,
the poly-to-metal plate overlap, and the report's list of conductors that have
no capacitance model.

Coefficients are IHP's nominal ``variants ()`` ``allpoly`` rows, cited on
``sg13g2.PARASITICS.poly_capacitance``; every expected value below is area or
length arithmetic on the drawn boxes (dbu 1 nm).
"""

from __future__ import annotations

from dataclasses import replace

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools import extract as extract_mod
from klayout_tools.decks import sg13g2
from klayout_tools.decks.parasitics import PolyCapacitance
from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitics_slim import coupling_by_layer_pair_histogram

POLY = (5, 0)
POLY_LABEL = (5, 1)
ACTIV = (1, 0)
CONT = (6, 0)
METALS = ((8, 0), (10, 0), (30, 0), (50, 0), (67, 0), (126, 0), (134, 0))

# Two 10 x 0.30 um strips, 0.20 um apart.
STRIP_A = (0, 0, 10000, 300)
STRIP_B = (0, 500, 10000, 800)
# 10 x 0.30 um of field poly: 87.433 aF/um^2 area, 44.537 aF/um perimeter.
STRIP_GROUND_FF = (3.0 * 87.433 + 20.6 * 44.537) / 1000.0
# 10 um of facing edge at 11.722 aF/um.
STRIP_SIDEWALL_FF = 10.0 * 11.722 / 1000.0
# A 1 um wide metal wire across a strip overlaps 1 x 0.30 um of it.
CROSSING_UM2 = 0.3
OVERLAP_FF_UM2 = tuple(
    value / 1000.0 for value in (78.653, 25.537, 14.808, 10.427, 8.046, 6.204, 3.408)
)
CROSSING_WIRE = (4000, -2000, 5000, 3000)

DIFFUSION_GAP = {"role": "diffusion", "layer": 1, "datatype": 0}
POLY_GAP = {"role": "poly", "layer": 5, "datatype": 0}


def _label(layer):
    return POLY_LABEL if layer == POLY else (layer[0], 25)


def _extract(tmp_path, shapes, labels, **options):
    """Extract ``shapes`` (``(layer, box)``) with ``labels`` (``(layer, name,
    x, y)``, the layer being the labelled conductor) and return the report's
    ``parasitics`` block and the SPICE text."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, box in shapes:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    for layer, name, x, y in labels:
        text = kdb.Text(name, kdb.Trans(x, y))
        top.shapes(layout.layer(*_label(layer))).insert(text)
    path = tmp_path / "in.gds"
    layout.write(str(path))
    spice = tmp_path / "out.spice"
    report = run_extract(
        str(path), "sg13g2", output=str(spice), parasitics=True, **options
    )
    return report["parasitics"], spice.read_text()


def _net(para, name):
    (entry,) = [net for net in para["nets"] if net["net"] == name]
    return entry


def _layers(para, name):
    return {row["layer"]: row for row in _net(para, name)["by_layer"]}


def _coupled(para, name):
    return {row["net"]: row for row in _net(para, name)["coupled"]}


def _cards(spice, prefix):
    return [line.split() for line in spice.splitlines() if line.startswith(prefix)]


def _capacitors_ff(spice, prefix):
    return {
        name: (a, b, float(farads) * 1e15)
        for name, a, b, farads in _cards(spice, prefix)
    }


def _two_strips(tmp_path, second=STRIP_B, **options):
    return _extract(
        tmp_path,
        [(POLY, STRIP_A), (POLY, second)],
        [(POLY, "A", 5000, 150), (POLY, "B", 5000, second[1] + 150)],
        **options,
    )


def _crossing(tmp_path, level, extra_shapes=(), extra_labels=(), **options):
    """A poly strip on net ``A`` under a wire of net ``B`` on metal ``level``."""
    metal = METALS[level]
    return _extract(
        tmp_path,
        [(POLY, STRIP_A), (metal, CROSSING_WIRE), *extra_shapes],
        [(POLY, "A", 500, 150), (metal, "B", 4800, 2000), *extra_labels],
        **options,
    )


def _without_poly_model(monkeypatch, model=None):
    deck = replace(sg13g2.PARASITICS, poly_capacitance=model)
    monkeypatch.setattr(extract_mod, "get_parasitics_deck", lambda name: deck)


def test_deck_rows_are_the_pinned_nominal_values():
    model = sg13g2.PARASITICS.poly_capacitance
    assert sg13g2.PARASITICS.poly is None  # no published poly sheet resistance
    assert model.cap_area_ff_um2 == pytest.approx(0.087433)
    assert model.cap_perim_ff_um == pytest.approx(0.044537)
    assert model.sidewall_ff_um == pytest.approx(0.011722)
    assert model.metal_overlaps_ff_um2 == pytest.approx(OVERLAP_FF_UM2)
    (space,) = [rule for rule in sg13g2.DECK if rule.id == "gatpoly.space.1"]
    # threshold_dbu is stated at 1 nm.
    assert model.sidewall_lookback_um == pytest.approx(2 * space.threshold_dbu / 1000)


def test_isolated_field_poly_has_ground_capacitance(tmp_path):
    para, spice = _extract(tmp_path, [(POLY, STRIP_A)], [(POLY, "A", 5000, 150)])

    assert STRIP_GROUND_FF == pytest.approx(1.179761, abs=1e-6)
    entry = _net(para, "A")
    assert entry["capacitance_ff"] == pytest.approx(STRIP_GROUND_FF, abs=1e-6)
    assert entry["resistance_ohm"] == 0.0
    assert _layers(para, "A")["poly"]["capacitance_ff"] == entry["capacitance_ff"]
    assert para["r_count"] == para["total_resistance_ohm"] == 0
    assert _cards(spice, "RA") == []
    assert _capacitors_ff(spice, "CA") == {
        "CA": ("A", "vsubs", pytest.approx(STRIP_GROUND_FF, abs=1e-6))
    }


def test_transistor_channel_is_left_to_the_device_model(tmp_path):
    # A 0.2 um gate crossing a 1 um tall active: only the two 0.5 um endcaps
    # are field poly.
    para, _ = _extract(
        tmp_path,
        [(ACTIV, (0, 0, 2000, 1000)), (POLY, (900, -500, 1100, 1500))],
        [(POLY, "G", 1000, 1200)],
    )

    field = (2 * 0.2 * 0.5 * 87.433 + 2 * 2 * (0.2 + 0.5) * 44.537) / 1000.0
    assert _layers(para, "G")["poly"]["capacitance_ff"] == pytest.approx(
        field, abs=1e-6
    )


@pytest.mark.parametrize("critical", [("A", "B"), ("A",), ("B",)])
def test_facing_strips_couple_when_either_net_is_critical(tmp_path, critical):
    para, spice = _two_strips(tmp_path, critical_nets=critical)

    pair = _coupled(para, "A")["B"]
    assert pair["capacitance_ff"] == pytest.approx(STRIP_SIDEWALL_FF, abs=1e-6)
    assert pair["poly_pairs"] == [["poly", "poly"]]
    assert pair["levels"] == pair["lateral_levels"] == []
    assert para["cc_count"] == 1
    assert _capacitors_ff(spice, "Ccc_") == {
        "Ccc_A_B": ("A", "B", pytest.approx(STRIP_SIDEWALL_FF, abs=1e-6))
    }
    # Additive: neither ground term is reduced.
    for name in ("A", "B"):
        assert _net(para, name)["capacitance_ff"] == pytest.approx(
            STRIP_GROUND_FF, abs=1e-6
        )
    assert coupling_by_layer_pair_histogram(para["nets"]) == {
        "poly/poly": {"count": 1, "capacitance_ff": pair["capacitance_ff"]}
    }


def test_facing_strips_do_not_couple_without_a_critical_selection(tmp_path):
    para, spice = _two_strips(tmp_path)

    assert para["cc_count"] == 0
    assert _net(para, "A")["coupled"] == []
    assert _cards(spice, "Ccc_") == []


# 0.36 um is the lookback itself: only strictly closer edges couple.
@pytest.mark.parametrize("gap_um", [0.36, 0.40])
def test_strips_out_of_lateral_range_do_not_couple(tmp_path, gap_um):
    bottom = 300 + round(gap_um * 1000)
    para, _ = _two_strips(
        tmp_path, (0, bottom, 10000, bottom + 300), critical_nets=("A", "B")
    )

    assert para["cc_count"] == 0


def test_sidewall_counts_both_sides_in_any_drawing_order(tmp_path):
    # B is one polygon-merged U around A: arms above and below, joined at the
    # left end, each 0.20 um from A.
    arms = [(-500, 500, 10000, 800), (-500, -500, 10000, -200)]
    spine = (-500, -500, -200, 800)
    values = []
    for index, order in enumerate(([*arms, spine], [spine, *arms[::-1]])):
        directory = tmp_path / str(index)
        directory.mkdir()
        para, _ = _extract(
            directory,
            [(POLY, STRIP_A), *((POLY, box) for box in order)],
            [(POLY, "A", 5000, 150), (POLY, "B", 5000, 650)],
            critical_nets=("A",),
        )
        values.append(_coupled(para, "A")["B"]["capacitance_ff"])

    assert values[0] == values[1]
    # Two 10 um sides plus the 0.3 um end.
    assert values[0] == pytest.approx(20.3 * 11.722 / 1000.0, rel=0.02)


@pytest.mark.parametrize("level", range(7))
def test_crossing_charges_each_metal_its_own_overlap_value(tmp_path, level):
    para, spice = _crossing(tmp_path, level)

    expected = CROSSING_UM2 * OVERLAP_FF_UM2[level]
    pair = _coupled(para, "A")["B"]
    assert pair["capacitance_ff"] == pytest.approx(expected, abs=1e-6)
    assert pair["poly_pairs"] == [["poly", level]]
    assert _capacitors_ff(spice, "Ccc_") == {
        "Ccc_A_B": ("A", _net(para, "B")["hub_net"], pytest.approx(expected, abs=1e-6))
    }
    # The poly keeps its whole substrate term; the metal over it is shielded.
    assert _net(para, "A")["capacitance_ff"] == pytest.approx(STRIP_GROUND_FF, abs=1e-6)
    rc = sg13g2.PARASITICS.metals[level]
    exposed_um2 = 1.0 * 5.0 - CROSSING_UM2
    assert _net(para, "B")["capacitance_ff"] == pytest.approx(
        exposed_um2 * rc.cap_area_ff_um2 + 12.0 * rc.cap_perim_ff_um, abs=1e-6
    )


def test_lower_metal_shields_the_overlap_above_it(tmp_path):
    # Net C's Metal1 covers the left half of where B's Metal3 crosses A.
    para, _ = _crossing(
        tmp_path,
        2,
        extra_shapes=[(METALS[0], (4000, -2000, 4500, 3000))],
        extra_labels=[(METALS[0], "C", 4200, 2000)],
    )

    under_a = _coupled(para, "A")
    assert under_a["C"]["capacitance_ff"] == pytest.approx(
        0.15 * OVERLAP_FF_UM2[0], abs=1e-6
    )
    assert under_a["B"]["capacitance_ff"] == pytest.approx(
        0.15 * OVERLAP_FF_UM2[2], abs=1e-6
    )


def test_area_claimed_by_poly_and_by_an_upper_metal_is_deducted_once(tmp_path):
    # Metal2 (B) over poly (A), with Metal3 (C) over the same crossing.
    para, _ = _crossing(
        tmp_path,
        1,
        extra_shapes=[(METALS[2], (4000, 0, 5000, 300))],
        extra_labels=[(METALS[2], "C", 4500, 150)],
    )

    rc = sg13g2.PARASITICS.metals[1]
    assert _net(para, "B")["capacitance_ff"] == pytest.approx(
        (5.0 - CROSSING_UM2) * rc.cap_area_ff_um2 + 12.0 * rc.cap_perim_ff_um,
        abs=1e-6,
    )


def test_metal_over_a_transistor_gate_couples_to_the_gate_net(tmp_path):
    para, _ = _extract(
        tmp_path,
        [
            (ACTIV, (0, 0, 2000, 1000)),
            (POLY, (900, -500, 1100, 1500)),
            (METALS[0], (500, 200, 1500, 800)),
        ],
        [(POLY, "G", 1000, 1200), (METALS[0], "B", 1000, 500)],
    )

    # 0.2 x 0.6 um, all of it over the channel.
    assert _coupled(para, "G")["B"]["capacitance_ff"] == pytest.approx(
        0.12 * OVERLAP_FF_UM2[0], abs=1e-6
    )


def test_gate_without_field_poly_couples_on_its_existing_node(tmp_path):
    # The entire gate is over active. Only the metal crossing adds capacitance.
    para, spice = _extract(
        tmp_path,
        [
            (ACTIV, (0, 0, 2000, 1000)),
            (POLY, (900, 0, 1100, 1000)),
            (METALS[0], (500, 200, 1500, 800)),
        ],
        [(POLY, "G", 1000, 500), (METALS[0], "B", 600, 500)],
    )

    expected = pytest.approx(0.12 * OVERLAP_FF_UM2[0], abs=1e-6)
    assert para["cc_count"] == 1
    gate = _net(para, "G")
    assert gate["capacitance_ff"] == 0
    assert gate["by_layer"] == []
    assert gate["hub_net"] == _cards(spice, "M")[0][2] == "G"
    assert _cards(spice, "CG") == []
    assert _coupled(para, "B")["G"]["net_id"] == gate["net_id"]
    assert _coupled(para, "G")["B"]["capacitance_ff"] == expected
    assert _capacitors_ff(spice, "Ccc_") == {
        "Ccc_B_G": (_net(para, "B")["hub_net"], "G", expected)
    }


def test_same_net_crossing_has_no_self_coupling(tmp_path):
    # A contact puts the crossing Metal1 wire on the poly strip's own net.
    para, spice = _extract(
        tmp_path,
        [(POLY, STRIP_A), (CONT, (4400, 70, 4560, 230)), (METALS[0], CROSSING_WIRE)],
        [(POLY, "A", 500, 150)],
        critical_nets=("A",),
    )

    assert para["cc_count"] == 0
    assert _net(para, "A")["coupled"] == []
    assert _cards(spice, "Ccc_") == []
    rc = sg13g2.PARASITICS.metals[0]
    assert _layers(para, "A")["metal0"]["capacitance_ff"] == pytest.approx(
        5.0 * rc.cap_area_ff_um2 + 12.0 * rc.cap_perim_ff_um, abs=1e-6
    )


@pytest.mark.parametrize("critical", [None, ("A",)])
def test_built_in_deck_names_unmodelled_diffusion(tmp_path, critical):
    para, _ = _two_strips(tmp_path, critical_nets=critical)

    assert para["conductors_without_capacitance_coefficient"] == [DIFFUSION_GAP]


@pytest.mark.parametrize("critical", [None, ("A",)])
def test_missing_poly_model_is_named(tmp_path, monkeypatch, critical):
    _without_poly_model(monkeypatch)

    para, _ = _two_strips(tmp_path, critical_nets=critical)

    assert para["conductors_without_capacitance_coefficient"] == [
        DIFFUSION_GAP,
        POLY_GAP,
    ]
    assert para["nets"] == []


def test_explicit_zero_poly_model_is_not_a_missing_one(tmp_path, monkeypatch):
    _without_poly_model(monkeypatch, PolyCapacitance(0.0, 0.0, sidewall_ff_um=0.0))

    para, _ = _two_strips(tmp_path, critical_nets=("A",))

    assert para["conductors_without_capacitance_coefficient"] == [DIFFUSION_GAP]
    assert [net["capacitance_ff"] for net in para["nets"]] == [0.0, 0.0]
    assert para["cc_count"] == 0


@pytest.mark.parametrize("explicit_zero", [False, True])
def test_diffusion_gap_follows_the_bound_model(tmp_path, explicit_zero):
    zero = {"sheet_res_ohm_sq": 0.0, "cap_area_ff_um2": 0.0, "cap_perim_ff_um": 0.0}
    coeff = curated_document("sg13g2", diffusion=zero if explicit_zero else None)
    para, _ = _extract(
        tmp_path,
        [(ACTIV, (0, 0, 2000, 1000)), (POLY, (900, -500, 1100, 1500))],
        [(POLY, "G", 1000, 1200)],
        parasitics_file=str(write_file(tmp_path, coeff)),
    )
    gaps = [POLY_GAP] if explicit_zero else [DIFFUSION_GAP, POLY_GAP]
    assert para["conductors_without_capacitance_coefficient"] == gaps
    rows = [row for net in para["nets"] for row in net["by_layer"]]
    assert any(row["layer"] == "diffusion" for row in rows) == explicit_zero


@pytest.mark.parametrize("distributed", [False, True])
def test_capacitance_only_gate_net_keeps_both_terminals(tmp_path, distributed):
    para, spice = _extract(
        tmp_path,
        [
            (ACTIV, (0, 0, 2000, 1000)),
            (ACTIV, (0, 2000, 2000, 3000)),
            (POLY, (900, -500, 1100, 3500)),
        ],
        [(POLY, "G", 1000, 1500)],
        critical_nets=("G",),
        distributed_rc=distributed,
    )
    assert para["r_count"] == para["total_resistance_ohm"] == 0
    assert _cards(spice, "RG") == []
    assert [mos[2] for mos in _cards(spice, "M")] == ["G", "G"]
    assert _net(para, "G")["hub_net"] == "G"
    assert _capacitors_ff(spice, "CG") == {
        "CG": ("G", "vsubs", pytest.approx(_net(para, "G")["capacitance_ff"], abs=1e-6))
    }


def test_explicit_resistance_override_prices_a_capacitance_only_net(tmp_path):
    para, spice = _extract(
        tmp_path,
        [(POLY, STRIP_A)],
        [(POLY, "A", 5000, 150)],
        mom_rlc_net="A",
        mom_rlc_resistance_ohm=2.5,
    )
    assert para["total_resistance_ohm"] == 2.5
    assert _cards(spice, "RA") == [["RA", "A", "A__par", "2.5"]]


def test_poly_model_leaves_resistance_and_the_graph_alone(tmp_path, monkeypatch):
    """Poly capacitance adds no series R and no graph conductor."""
    shapes = [
        (ACTIV, (0, 0, 2000, 1000)),
        (POLY, (900, -500, 1100, 2000)),
        (CONT, (920, 1700, 1080, 1860)),
        (METALS[0], (700, 1600, 1500, 1960)),
        (POLY, (3000, 0, 13000, 300)),  # isolated capacitance-only strip
    ]
    labels = [(METALS[0], "G", 1300, 1780), (POLY, "A", 3500, 150)]

    def resistance(directory):
        directory.mkdir()
        para, spice = _extract(directory, shapes, labels, resistance_graph=True)
        entry = _net(para, "G")
        (gate_r,) = _cards(spice, "RG")
        assert (
            float(gate_r[-1]) == para["total_resistance_ohm"] == entry["resistance_ohm"]
        )
        assert entry["resistance_ohm"] > 0
        assert para["r_count"] == 1
        assert _cards(spice, "RA") == []
        return gate_r, entry["resistance_graph"]

    modelled = resistance(tmp_path / "with")
    _without_poly_model(monkeypatch)

    assert modelled == resistance(tmp_path / "without")


def test_deck_cannot_set_both_poly_models(tmp_path, monkeypatch):
    deck = replace(sg13g2.PARASITICS, poly=sg13g2.PARASITICS.metals[0])
    monkeypatch.setattr(extract_mod, "get_parasitics_deck", lambda name: deck)

    with pytest.raises(ValueError, match="poly or poly_capacitance"):
        _extract(tmp_path, [(POLY, STRIP_A)], [(POLY, "A", 5000, 150)])
