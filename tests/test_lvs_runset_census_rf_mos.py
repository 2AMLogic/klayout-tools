"""Issue #11169: ``sg13cmos5l.lvs`` compares an RF-mode MOS card under a device
class of its own (``rfnmos``, ...), so ``device_census.reference_source`` must
name the card by that class rather than by the model as written.
``sg13g2.lvs`` keeps one class plus an ``rfmode`` parameter and is unchanged.
The pinned-runset counterpart is in ``tests/test_lvs_runset_cmos5l_cards.py``."""

from __future__ import annotations

import pytest

from klayout_tools import lvs_runset_census
from klayout_tools.signoff_runset import unrecognised_device_gaps
from test_lvs_runset_census import _DECK_TEXT, _write_spice

_MODELS = [
    ("sg13_lv_nmos", "rfnmos"),
    ("sg13_hv_nmos", "rfnmoshv"),
    ("sg13_lv_pmos", "rfpmos"),
    ("sg13_hv_pmos", "rfpmoshv"),
]


def _census_of(tmp_path, cards: str, deck_name="sg13cmos5l.lvs", deck_vars=None):
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    return lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)


def _card(model: str, params: str = "", name: str = "M1") -> str:
    return f"{name} d g s b {model} w=3u l=0.13u{params}\n"


@pytest.mark.parametrize("spell", [str.lower, str.upper], ids=["lower", "upper"])
@pytest.mark.parametrize(("base", "rf"), _MODELS, ids=[m for m, _ in _MODELS])
@pytest.mark.parametrize(
    ("written_rf", "params", "is_rf"),
    [
        (False, "", False),
        (False, " rfmode=1", True),
        (False, " rfmode=0", False),
        (True, "", True),
        (True, " rfmode=1", True),
        # ``rfmode`` wins over the name.
        (True, " rfmode=0", False),
    ],
)
def test_cmos5l_names_a_mos_card_by_the_class_the_deck_gives_it(
    tmp_path, spell, base, rf, written_rf, params, is_rf
):
    model = spell(rf if written_rf else base)

    counts = _census_of(tmp_path, _card(model, spell(params)))

    assert counts == {(rf if is_rf else base).upper(): 1}


@pytest.mark.parametrize(
    ("model", "params", "expected"),
    [
        ("sg13_lv_nmos", " rfmode=0.5", "RFNMOS"),
        ("sg13_lv_nmos", " rfmode=0.4", "SG13_LV_NMOS"),
        ("sg13_lv_nmos", " rfmode=500m", "RFNMOS"),
        ("sg13_lv_nmos", " rfmode = 1", "RFNMOS"),
        # An expression with no value leaves the name to decide.
        ("rfnmos", " rfmode={rf_default+0}", "RFNMOS"),
        ("sg13_lv_nmos", " rfmode={rf_default+0}", "SG13_LV_NMOS"),
        # A comparison is a boolean, which ``to_f`` reads as 0.
        ("sg13_lv_nmos", " rfmode={1>=1}", "SG13_LV_NMOS"),
        ("sg13_lv_nmos", " rfmode={2*0.5}", "RFNMOS"),
        # A word is ``to_f``'d to 0 by the pinned reader.
        ("rfnmos", " rfmode=yes", "SG13_LV_NMOS"),
        ("$[sg13_lv_nmos]", " rfmode=1", "RFNMOS"),
        # Any other model keeps its name, whatever its ``rfmode``.
        ("nmod", " rfmode=1", "NMOD"),
    ],
)
def test_cmos5l_reads_rfmode_as_the_pinned_reader_does(
    tmp_path, model, params, expected
):
    assert _census_of(tmp_path, _card(model, params)) == {expected: 1}


@pytest.mark.parametrize("deck_name", ["sg13g2.lvs", "gf180mcu.lvs"])
@pytest.mark.parametrize(
    ("model", "params"),
    [("sg13_lv_nmos", " rfmode=1"), ("rfnmos", ""), ("rfnmos", " rfmode=0")],
)
def test_other_decks_keep_the_model_as_written(tmp_path, deck_name, model, params):
    counts = _census_of(tmp_path, _card(model, params), deck_name)

    assert counts == {model.upper(): 1}


@pytest.mark.parametrize(
    ("deck_vars", "expected"),
    [({}, 1), ({"no_simplify": "true"}, 2)],
    ids=["simplified", "no_simplify"],
)
def test_cmos5l_folds_the_two_spellings_of_one_rf_card(tmp_path, deck_vars, expected):
    """A capacitor and a listed subcircuit sharing M1's number still count."""
    cards = (
        _card("rfnmos")
        + _card("sg13_lv_nmos", " rfmode=1", name="M2")
        + "C1 p m 74f cap_cmim\n"
        + "X1 p m pdk__res\n"
    )

    counts = _census_of(tmp_path, cards, deck_vars=deck_vars)

    assert counts == {"CAP_CMIM": 1, "PDK__RES": 1, "RFNMOS": expected}


@pytest.mark.parametrize(
    "params",
    [
        " rfmode = 1",
        " rfmode =1",
        " rfmode= 1",
        "\trfmode\t=\t1",
        "\n+ rfmode\n+ = 1",
        " rfmode={ 2 * 0.5 }",
        " rfmode='2 * 0.5'",
    ],
)
def test_cmos5l_folds_rf_cards_however_their_assignments_are_spaced(tmp_path, params):
    cards = _card("rfnmos") + (f"M2 d g s b sg13_lv_nmos w = 3u l =0.13u{params}\n")

    assert _census_of(tmp_path, cards) == {"RFNMOS": 1}


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (" ng=1", " ng=2"),
        (" ng=1 m=1", " ng=2 m=3"),
        (" ng={1}*2", ' ng="1" * 3'),
        (" ng={unknown+0}", " ng=unknown"),
        (" ng=1 ; finger = 1", " ng=2; finger = 2"),
    ],
    ids=["ng", "ng-and-m", "expressions", "unresolved", "comments"],
)
def test_cmos5l_folds_rf_cards_whatever_their_other_parameters(tmp_path, first, second):
    """The deck's MOS4 class has no ``ng``, so its combiner merges these cards
    (issue #11149); counting both would refuse a matching report."""
    cards = _card("rfnmos", first)
    cards += _card("sg13_lv_nmos", " rfmode=1" + second, name="M2")

    assert _census_of(tmp_path, cards) == {"RFNMOS": 1}


def test_cmos5l_does_not_fold_duplicate_card_names(tmp_path):
    cards = _card("rfnmos") + _card("rfnmos") + _card("rfnmos", name="M2")

    assert _census_of(tmp_path, cards) == {"RFNMOS": 3}


def test_cmos5l_keeps_an_rf_card_apart_from_its_base_twin(tmp_path):
    cards = _card("sg13_lv_nmos") + _card("sg13_lv_nmos", " rfmode=1", name="M2")

    assert _census_of(tmp_path, cards) == {"RFNMOS": 1, "SG13_LV_NMOS": 1}


@pytest.mark.parametrize(
    ("cards", "missing"),
    [
        (_card("sg13_lv_nmos", " rfmode=1"), []),
        (
            _card("sg13_lv_nmos", " rfmode=1")
            + _card("sg13_lv_pmos", " rfmode=1", name="M2"),
            [("RFPMOS", 1, 0)],
        ),
        (
            _card("rfnmos") + "M2 d g s b rfnmos w=3u l=0.26u\n",
            [("RFNMOS", 2, 1)],
        ),
    ],
    ids=["matching", "card_lost", "different-length"],
)
def test_cmos5l_rf_cards_are_graded_under_the_runset_class(tmp_path, cards, missing):
    deck = _write_spice(tmp_path / "sg13cmos5l.lvs", _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    kept = {"rfnmos": 1}
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert unrecognised_device_gaps(verdict) == [
        f"source class '{name}' requires {source_count} converted device cards, "
        f"but the reference accounts for {ref_count}. Devices may have been "
        "dropped on both sides or converted under an unverified class name"
        for name, source_count, ref_count in missing
    ]
