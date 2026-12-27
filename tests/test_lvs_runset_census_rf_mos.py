"""Issue #11169: ``sg13cmos5l.lvs`` compares an RF-mode MOS card under a device
class of its own (``rfnmos``, ...), so ``device_census.reference_source`` must
name the card by that class rather than by the model as written.

Issue #11213: ``sg13g2.lvs`` reads the same ``rf*`` aliases, but maps every
such card to its base model and keeps the mode as a parameter, so its census
names the card after the base class and folds it with a base card of the same
mode. The pinned-runset counterparts are in ``tests/test_lvs_runset_cmos5l_cards.py``
and ``tests/test_lvs_runset_parallel_unit_cards.py``."""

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
_IDS = [m for m, _ in _MODELS]


def _census_of(tmp_path, cards: str, deck_name="sg13cmos5l.lvs", deck_vars=None):
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    return lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)


def _card(model: str, params: str = "", name: str = "M1") -> str:
    return f"{name} d g s b {model} w=3u l=0.13u{params}\n"


@pytest.mark.parametrize("spell", [str.lower, str.upper], ids=["lower", "upper"])
@pytest.mark.parametrize(("base", "rf"), _MODELS, ids=_IDS)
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


@pytest.mark.parametrize(
    ("model", "params"),
    [
        ("sg13_lv_nmos", " rfmode=1"),
        ("rfnmos", ""),
        ("rfnmos", " rfmode=0"),
        ("$[rfnmos]", ""),
    ],
)
def test_other_decks_keep_the_model_as_written(tmp_path, model, params):
    assert _census_of(tmp_path, _card(model, params), "gf180mcu.lvs") == {
        model.upper(): 1
    }


# --- Issue #11213: ``sg13g2.lvs`` keeps the base class, the mode a parameter --


@pytest.mark.parametrize("spell", [str.lower, str.upper], ids=["lower", "upper"])
@pytest.mark.parametrize(("base", "rf"), _MODELS, ids=_IDS)
@pytest.mark.parametrize(
    ("written_rf", "params"),
    [
        (True, ""),
        (True, " rfmode=1"),
        # The mode never selects a class: ``rfmode=0`` stays the base class too.
        (True, " rfmode=0"),
        (True, " rfmode=yes"),
        (False, ""),
        (False, " rfmode=1"),
        (False, " rfmode=0"),
    ],
)
def test_sg13g2_names_an_rf_alias_after_its_base_class(
    tmp_path, spell, base, rf, written_rf, params
):
    """``map_mos_model`` maps the alias to the base model, whatever the mode,
    so the census keys the card under the base class in every spelling."""
    model = spell(rf if written_rf else base)

    counts = _census_of(tmp_path, _card(model, spell(params)), "sg13g2.lvs")

    assert counts == {base.upper(): 1}


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("$[rfnmos]", "SG13_LV_NMOS"),
        ("$[sg13_hv_pmos]", "SG13_HV_PMOS"),
        # Any other model keeps its name, whatever its ``rfmode``.
        ("nmod", "NMOD"),
        ("sg13_lv_nmosx", "SG13_LV_NMOSX"),
    ],
)
def test_sg13g2_reads_the_cdl_wrapper_and_leaves_other_models_alone(
    tmp_path, model, expected
):
    assert _census_of(tmp_path, _card(model, " rfmode=1"), "sg13g2.lvs") == {
        expected: 1
    }


@pytest.mark.parametrize(
    ("deck_vars", "expected"),
    [({}, 1), ({"no_simplify": "true"}, 2)],
    ids=["simplified", "no_simplify"],
)
def test_sg13g2_folds_the_two_spellings_of_one_rf_card(tmp_path, deck_vars, expected):
    """A capacitor and a listed subcircuit sharing M1's number still count."""
    cards = (
        _card("rfnmos")
        + _card("sg13_lv_nmos", " rfmode=1", name="M2")
        + "C1 p m 74f cap_cmim\n"
        + "X1 p m pdk__res\n"
    )

    counts = _census_of(tmp_path, cards, "sg13g2.lvs", deck_vars=deck_vars)

    assert counts == {"CAP_CMIM": 1, "PDK__RES": 1, "SG13_LV_NMOS": expected}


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
def test_sg13g2_folds_rf_cards_however_their_assignments_are_spaced(tmp_path, params):
    cards = _card("rfnmos") + (f"M2 d g s b sg13_lv_nmos w = 3u l =0.13u{params}\n")

    assert _census_of(tmp_path, cards, "sg13g2.lvs") == {"SG13_LV_NMOS": 1}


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
def test_sg13g2_folds_rf_cards_whatever_their_other_parameters(tmp_path, first, second):
    """The deck's MOS4 class has no ``ng``, so its combiner merges these cards
    (issue #11149); counting both would refuse a matching report."""
    cards = _card("rfnmos", first)
    cards += _card("sg13_lv_nmos", " rfmode=1" + second, name="M2")

    assert _census_of(tmp_path, cards, "sg13g2.lvs") == {"SG13_LV_NMOS": 1}


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        # The alias states no mode: the deck reads it as on, so a base card
        # that states on is the same device and one that states off is not.
        (" rfmode=1", 1),
        (" rfmode=0", 2),
        (" rfmode=0.5", 1),
        (" rfmode=0.4", 2),
        ("", 2),
        (" rfmode=yes", 2),
    ],
    ids=["on", "off", "half", "below-half", "omitted", "word"],
)
def test_sg13g2_keeps_an_alias_apart_from_a_base_card_of_another_mode(
    tmp_path, second, expected
):
    """Both cards land in the base class; the implied mode of the alias is on
    (issue #11149), so only a base card read as on folds with it."""
    cards = _card("rfnmos") + _card("sg13_lv_nmos", second, name="M2")

    assert _census_of(tmp_path, cards, "sg13g2.lvs") == {"SG13_LV_NMOS": expected}


def test_sg13g2_does_not_fold_duplicate_card_names(tmp_path):
    cards = _card("rfnmos") + _card("rfnmos") + _card("sg13_lv_nmos", name="M2")

    assert _census_of(tmp_path, cards, "sg13g2.lvs") == {"SG13_LV_NMOS": 3}


@pytest.mark.parametrize(
    "second",
    [
        "M2 s g d b sg13_lv_nmos w=3u l=0.26u rfmode=1\n",
        "M2 d g2 s b sg13_lv_nmos w=3u l=0.13u rfmode=1\n",
        "M2 d g s2 b sg13_lv_nmos w=3u l=0.13u rfmode=1\n",
    ],
    ids=["length", "gate", "source"],
)
def test_sg13g2_keeps_an_alias_apart_from_a_base_twin_that_is_not_parallel(
    tmp_path, second
):
    """Only the alias and its base name differ; the rest of the MOS fold
    criteria (issue #11149) still apply."""
    assert _census_of(tmp_path, _card("rfnmos") + second, "sg13g2.lvs") == {
        "SG13_LV_NMOS": 2
    }


@pytest.mark.parametrize(
    ("cards", "kept", "missing"),
    [
        (
            _card("rfnmos") + _card("sg13_lv_nmos", " rfmode=1", name="M2"),
            {"sg13_lv_nmos": 1},
            [],
        ),
        (
            _card("rfnmos") + _card("sg13_hv_nmos", " rfmode=1", name="M2"),
            {"sg13_hv_nmos": 1, "sg13_lv_nmos": 1},
            [],
        ),
        (
            _card("rfnmos") + _card("sg13_lv_nmos", " rfmode=0", name="M2"),
            {"sg13_lv_nmos": 1},
            [("SG13_LV_NMOS", 2, 1)],
        ),
        (
            _card("rfnmos") + _card("rfpmos", name="M2"),
            {},
            [("SG13_LV_NMOS", 1, 0), ("SG13_LV_PMOS", 1, 0)],
        ),
    ],
    ids=["matching", "matching-two-classes", "card_lost", "all_lost"],
)
def test_sg13g2_rf_cards_are_graded_under_the_base_class(
    tmp_path, cards, kept, missing
):
    """The issue's phantom gap: two source devices in the base class, one
    written with the alias, against a reference that accounts for one."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert unrecognised_device_gaps(verdict) == [
        f"source class '{name}' requires {source_count} converted device cards, "
        f"but the reference accounts for {ref_count}. Devices may have been "
        "dropped on both sides or converted under an unverified class name"
        for name, source_count, ref_count in missing
    ]


@pytest.mark.parametrize(
    ("cards", "source"),
    [
        (_card("rfnmos") + _card("sg13_lv_nmos", " rfmode=1", name="M2"), 1),
        (_card("rfnmos") + _card("sg13_lv_nmos", " rfmode=0", name="M2"), 2),
        (_card("rfnmos") + _card("rfnmos", name="M2"), 1),
    ],
    ids=["same-mode", "other-mode", "two-aliases"],
)
def test_sg13g2_folding_an_alias_with_its_base_twin_is_the_only_credit(
    tmp_path, cards, source
):
    """A matching report: the layout and the converted reference each hold the
    one device the runset folded (or the two it kept), and the source agrees."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    kept = {"sg13_lv_nmos": source}
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert verdict["device_census"]["reference_source"] == {"SG13_LV_NMOS": source}
    assert unrecognised_device_gaps(verdict) == []


@pytest.mark.parametrize(
    ("cards", "expected"),
    [
        (
            _card("rfnmos") + _card("sg13_lv_nmos", " rfmode=1", name="M2"),
            {"RFNMOS": 1},
        ),
        (
            _card("rfnmos") + _card("sg13_lv_nmos", " rfmode=0", name="M2"),
            {"RFNMOS": 1, "SG13_LV_NMOS": 1},
        ),
        (_card("$[rfnmos]"), {"RFNMOS": 1}),
    ],
    ids=["same-mode", "other-mode", "wrapped"],
)
def test_cmos5l_names_an_alias_after_the_rf_class_still(tmp_path, cards, expected):
    """The sibling deck's rule (issue #11169) is unchanged: the alias is the
    RF class unless a stated ``rfmode`` turns it off."""
    assert _census_of(tmp_path, cards) == expected
