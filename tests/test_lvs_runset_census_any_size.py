"""Issue #11149: the parallel cards the SG13G2-family runsets merge whatever
their size -- MOS cards of equal ``L`` and taps on the same ordered nets -- and
the cards that must keep counting separately, in
``device_census.reference_source``. The pinned-runset counterpart is in
``tests/test_lvs_runset_parallel_unit_cards.py``.

Issue #11167 adds the poly resistors (``rsil``, ``rppd``, ``rhigh``), which the
same decks fold only while ``no_parallel_res`` is off."""

from __future__ import annotations

import pytest

from klayout_tools import lvs_runset_census
from klayout_tools.signoff_runset import unrecognised_device_gaps
from test_lvs_runset_census import _DECK_TEXT, _write_spice


def _census_of(tmp_path, cards: str, deck_name="sg13g2.lvs", deck_vars=None):
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    return lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs"])
@pytest.mark.parametrize("model", ["ptap1", "ntap1"])
@pytest.mark.parametrize(
    "sizes",
    [
        ("w=40u l=0.78u", "w=50u l=0.78u"),
        ("A=608.4f P=3.12u", "A=624.0f P=3.16u"),
        ("w=40u l=0.78u", "w=40u l=0.78u"),
    ],
)
def test_parallel_taps_of_any_size_fold_on_ordered_nets(
    tmp_path, deck_name, model, sizes
):
    """``TapDeviceCombiner`` sums area and perimeter and checks no size, but
    wants each net on the same terminal (``TIE`` to ``TIE``)."""
    first, second = sizes
    name = model.upper()
    same = f"RT1 a b {model} {first}\nRT2 a b $[{model}] {second}\n"
    reversed_nets = f"RT1 a b {model} {first}\nRT2 b a {model} {second}\n"

    assert _census_of(tmp_path, same, deck_name) == {name: 1}
    assert _census_of(tmp_path, reversed_nets, deck_name) == {name: 2}


@pytest.mark.parametrize(
    ("deck_name", "deck_vars", "expected"),
    [
        ("sg13g2.lvs", {}, 1),
        ("sg13g2.lvs", {"no_parallel_res": "false"}, 1),
        ("sg13g2.lvs", {"no_parallel_res": "TRUE"}, 2),
        ("sg13cmos5l.lvs", {"no_parallel_res": "true"}, 2),
        ("sg13g2.lvs", {"no_simplify": "true"}, 2),
        ("sg13g2.lvs", {"no_simplify": "true", "combine_devices": "true"}, 1),
        (
            "sg13g2.lvs",
            {
                "no_simplify": "true",
                "combine_devices": "true",
                "no_parallel_res": "true",
            },
            2,
        ),
        ("gf180mcu.lvs", {}, 2),
    ],
)
@pytest.mark.parametrize("second", ["w=40u l=0.78u", "w=50u l=0.78u"])
def test_taps_fold_only_when_the_deck_combines_them(
    tmp_path, deck_name, deck_vars, expected, second
):
    # Valued, so the non-IHP control's plain reader accepts the cards.
    cards = f"RT1 a b 1 ptap1 w=40u l=0.78u\nRT2 a b 1 ptap1 {second}\n"

    counts = _census_of(tmp_path, cards, deck_name, deck_vars)

    assert counts == {"PTAP1": expected}


_MOS_1 = "M1 d g s b nmod w=1u l=0.13u\n"


@pytest.mark.parametrize(
    ("second", "deck_vars", "expected"),
    [
        ("M2 d g s b nmod w=2u l=0.13u", {}, 1),
        ("M2 s g d b nmod w=2u l=0.13u", {}, 1),
        ("M2 s g d b nmod w=1u l=0.13u", {}, 1),
        ("M2 d g s b nmod w=2u l=130n m=4 ng=2 as=1p ad=1p", {}, 1),
        ("M2 d g s b nmod w=2u l=0.13u rfmode=0", {}, 1),
        # ``no_parallel_res`` is the resistor and tap switch only.
        ("M2 d g s b nmod w=2u l=0.13u", {"no_parallel_res": "true"}, 1),
        ("M2 d g s b nmod w=2u l=0.2u", {}, 2),
        ("M2 d g s b nmod w=2u l=0.13u rfmode=1", {}, 2),
        ("M2 d g s b nmod w=2u l=0.13u rfmode = 1", {}, 2),
        ("M2 d g2 s b nmod w=2u l=0.13u", {}, 2),
        ("M2 d g s b2 nmod w=2u l=0.13u", {}, 2),
        ("M2 d g s2 b nmod w=2u l=0.13u", {}, 2),
        ("M2 d g s b nmod w=2u l=0.13u", {"no_simplify": "true"}, 2),
    ],
)
def test_parallel_mos_cards_of_any_width_fold(tmp_path, second, deck_vars, expected):
    counts = _census_of(tmp_path, f"{_MOS_1}{second}\n", deck_vars=deck_vars)

    assert counts == {"NMOD": expected}


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs"])
@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("", "rfmode=0.0", 1),
        ("rfmode=1", "RFMODE=1e0", 1),
        ("rfmode=0", "rfmode=1 ; rfmode=0", 2),
        ("rfmode={ 0 + 0 }", "rfmode={ 1 + 0 }", 2),
        ("rfmode=1", "rfmode={ 1 + 0 }", 1),
        ("rfmode={missing}", "rfmode={missing}", 2),
        ("rfmode={1/0}", "rfmode={1/0}", 2),
        # On from 0.5 up, as the deck's ``RFMODE_TO_BINARY`` has it.
        ("rfmode=1", "rfmode=2", 1),
        ("rfmode=0", "rfmode=0.4", 1),
        ("", "rfmode=0.5", 2),
    ],
)
def test_parallel_mos_use_evaluated_rfmode(
    tmp_path, deck_name, first, second, expected
):
    cards = (
        f"M1 d g s b nmod w=1u l=0.13u {first}\nM2 s g d b nmod w=2u l=0.13u {second}\n"
    )

    assert _census_of(tmp_path, cards, deck_name) == {"NMOD": expected}


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs"])
@pytest.mark.parametrize(
    ("model", "base"),
    [
        ("rfnmos", "SG13_LV_NMOS"),
        ("rfnmoshv", "SG13_HV_NMOS"),
        ("rfpmos", "SG13_LV_PMOS"),
        ("rfpmoshv", "SG13_HV_PMOS"),
        ("$[RFNMOS]", "SG13_LV_NMOS"),
    ],
)
@pytest.mark.parametrize(
    ("second", "expected"), [("", 1), ("rfmode=1", 1), ("rfmode=0", 2)]
)
def test_omitted_rfmode_is_on_for_rf_model_names(
    tmp_path, deck_name, model, base, second, expected
):
    """``rfnmos rfmode=0`` is an ordinary MOS to the deck: folding it into an
    RF card that states no mode would hide a dropped device. CMOS5L names
    that card by its base class (issue #11169); SG13G2 names every such card
    by it (issue #11213)."""
    cards = (
        f"M1 d g s b {model} w=1u l=0.13u\nM2 s g d b {model} w=2u l=0.13u {second}\n"
    )
    rf_cls = model.strip("$[]").upper()
    counts = {base: expected}
    if deck_name == "sg13cmos5l.lvs":
        counts = {rf_cls: 1, base: 1} if expected == 2 else {rf_cls: expected}

    assert _census_of(tmp_path, cards, deck_name) == counts


def test_mos_modes_are_scoped_to_each_circuit(tmp_path):
    cards = (
        ".subckt first d g s b\n"
        "M1 d g s b nmod w=1u l=0.13u rfmode=1\n"
        "M2 s g d b nmod w=2u l=0.13u rfmode=0\n"
        ".ends\n"
        ".subckt second d g s b\n"
        "M1 d g s b nmod w=1u l=0.13u\n"
        "M2 s g d b nmod w=2u l=0.13u rfmode=0.0\n"
        ".ends\n"
    )

    assert _census_of(tmp_path, cards) == {"NMOD": 3}


def test_mos_cards_of_two_models_or_another_deck_stay_apart(tmp_path):
    two_models = _MOS_1 + "M2 d g s b pmod w=1u l=0.13u\n"
    two_widths = _MOS_1 + "M2 d g s b nmod w=2u l=0.13u\n"

    assert _census_of(tmp_path, two_models) == {"NMOD": 1, "PMOD": 1}
    assert _census_of(tmp_path, two_widths, "gf180mcu.lvs") == {"NMOD": 2}


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs", "gf180mcu.lvs"])
@pytest.mark.parametrize(
    ("cards", "name"),
    [
        ("R1 a b 1k rsil w=1u l=1u\nR2 a b 1k rsil w=2u l=1u\n", "RSIL"),
        ("R1 a b 1k rmod\nR2 a b 2k rmod\n", "RMOD"),
        ("C1 p m 74f cap_cmim w=7u\nC2 p m 80f cap_cmim w=8u\n", "CAP_CMIM"),
        ("D1 a b dmod area=1p\nD2 a b dmod area=2p\n", "DMOD"),
        ("Q1 c b e qmod m=1\nQ2 c b e qmod m=2\n", "QMOD"),
    ],
)
def test_other_cards_of_different_size_still_count_separately(
    tmp_path, deck_name, cards, name
):
    """Every other combiner the decks install requires equal sizes."""
    assert _census_of(tmp_path, cards, deck_name) == {name: 2}


def test_spaced_parameters_still_tell_unit_cards_apart(tmp_path):
    """``w = 1u`` is the same card as ``w=1u``: the valueless ``C`` reader
    keeps no size, so losing the token would fold two different capacitors."""
    cards = (
        "C1 p m cap_cmim w = 6.99u l = 6.99u\nC2 p m cap_cmim w = 3.5u l = 6.99u\n"
        "C3 p m cap_cmim w=3.5u l=6.99u\n"
    )

    assert _census_of(tmp_path, cards) == {"CAP_CMIM": 2}


def test_a_card_lost_outside_a_folded_group_is_still_named(tmp_path):
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "RT1 a b ptap1 w=40u l=0.78u\nRT2 a b ptap1 w=50u l=0.78u\n"
        "MA d g s b nmod w=1u l=0.13u\nMB s g d b nmod w=2u l=0.13u\n"
        "C9 p m 74f cap_cmim\n",
    )
    kept = {"PTAP1": 1, "NMOD": 1}  # the runset's reader lost ``C9``
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert unrecognised_device_gaps(verdict) == [
        "source class 'CAP_CMIM' requires 1 converted device cards, but the "
        "reference accounts for 0. Devices may have been dropped on both sides "
        "or converted under an unverified class name"
    ]


# --- Issue #11167: poly resistors without parallel reduction ----------------


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs"])
@pytest.mark.parametrize("model", ["rsil", "rppd", "rhigh", "$[rsil]", "$rsil"])
@pytest.mark.parametrize(
    ("deck_vars", "expected"),
    [
        (None, 1),
        ({}, 1),
        ({"no_parallel_res": "false"}, 1),
        # ``RESDeviceCombiner`` merges in parallel only with ``PARALLEL_RES``,
        # and its series path needs exactly one shared main terminal, so the
        # deck keeps two identical parallel cards as two devices.
        ({"no_parallel_res": "true"}, 2),
        ({"no_parallel_res": "TRUE"}, 2),
        # Nothing folds without simplification, whatever the resistor switch.
        ({"no_simplify": "true"}, 2),
        (
            {
                "no_simplify": "true",
                "combine_devices": "true",
                "no_parallel_res": "true",
            },
            2,
        ),
    ],
)
def test_parallel_poly_resistors_fold_only_with_parallel_res(
    tmp_path, deck_name, model, deck_vars, expected
):
    """The deck gives ``rsil``, ``rppd`` and ``rhigh`` its own resistor class,
    whose combiner checks ``PARALLEL_RES`` (``deck_vars.no_parallel_res``)."""
    cards = f"RS1 a d sub! {model} w=1u l=1u\nRS2 a d sub! {model} w=1u l=1u\n"

    counts = _census_of(tmp_path, cards, deck_name, deck_vars)

    assert counts == {model.strip("$[]").upper(): expected}


@pytest.mark.parametrize("model", ["res_metal1", "res_topmetal1"])
@pytest.mark.parametrize(
    "deck_vars", [None, {"no_parallel_res": "true"}, {"no_parallel_res": "TRUE"}]
)
def test_parallel_metal_resistors_fold_whatever_the_resistor_switch(
    tmp_path, model, deck_vars
):
    """A metal resistor keeps KLayout's own resistor class, which combines
    identical parallel cards whatever ``no_parallel_res`` says."""
    cards = f"RM1 a d 20k {model} w=1u l=1u\nRM2 a d 20k {model} w=1u l=1u\n"

    assert _census_of(tmp_path, cards, deck_vars=deck_vars) == {model.upper(): 1}


@pytest.mark.parametrize(
    "cards",
    [
        ("RS1 a d sub! rsil w=1u l=1u\nRS2 a d sub! rsil w=2u l=1u\n"),
        ("RS1 a d sub! rsil w=1u l=1u\nRS2 a d gnd rsil w=1u l=1u\n"),
        ("RS1 a m sub! rsil w=1u l=1u\nRS2 m d sub! rsil w=1u l=1u\n"),
    ],
)
def test_poly_resistors_that_are_not_identical_parallel_cards_count_apart(
    tmp_path, cards
):
    """Only identical parallel cards are in question: a different size,
    another substrate or a series pair counts two either way."""
    for deck_vars in (None, {"no_parallel_res": "true"}):
        assert _census_of(tmp_path, cards, deck_vars=deck_vars) == {"RSIL": 2}


def test_poly_resistor_cards_of_another_deck_stay_apart(tmp_path):
    """Only the SG13G2-family decks are modelled; any other keeps the plain
    one-count-per-card evidence (valued, so its plain reader accepts them)."""
    cards = "RS1 a d 1k rsil w=1u l=1u\nRS2 a d 1k rsil w=1u l=1u\n"

    assert _census_of(tmp_path, cards, "gf180mcu.lvs") == {"RSIL": 2}


_RSIL_SHORTFALL = [
    "source class 'RSIL' requires 2 converted device cards, but the reference "
    "accounts for 1. Devices may have been dropped on both sides or converted "
    "under an unverified class name"
]


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "sg13cmos5l.lvs"])
@pytest.mark.parametrize(
    ("deck_vars", "source", "gaps"),
    [
        ({}, 1, []),
        ({"no_parallel_res": "false"}, 1, []),
        ({"no_parallel_res": "true"}, 2, _RSIL_SHORTFALL),
        ({"no_parallel_res": "TRUE"}, 2, _RSIL_SHORTFALL),
    ],
)
def test_two_poly_cards_the_runset_keeps_are_missed_when_both_sides_count_one(
    tmp_path, deck_name, deck_vars, source, gaps
):
    """The recognition check on the issue's probe: the layout and the converted
    reference each hold one RSIL where the source states two parallel ones.
    With the deck keeping them apart the source expects two, so the shortfall
    is named instead of hidden behind the layout/reference agreement."""
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "RS1 a d sub! rsil w=1u l=1u\nRS2 a d sub! rsil w=1u l=1u\n",
    )
    kept = {"RSIL": 1}
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, deck_vars)

    assert verdict["device_census"]["reference_source"] == {"RSIL": source}
    assert unrecognised_device_gaps(verdict) == gaps
