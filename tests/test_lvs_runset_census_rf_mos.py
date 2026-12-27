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
        ("w={0.5u * 1} ng=1", "w={0.5u * 1} ng=1"),
        ("w={0.5u * 1} ng=1", "w={0.5u *1} ng=1"),
        ("w=0.5u ng={1 * 1}", "w=0.5u ng={1* 1}"),
        ("w=0.5u ng={1 *1}", "w=0.5u ng={1\n+ * 1}"),
        ("w=0.5u ng='1 * 1'", "w=0.5u ng=' 1*1 '"),
        ('w="0.5u * 1" ng=1', 'w="0.5u *1" ng=1'),
        ("w=0.5u ng = 1 * 1", "w={0.5u * 1} ng=2 * 0.5"),
    ],
    ids=[
        "same-text",
        "width-spacing",
        "ng-spacing",
        "continued-ng",
        "quoted-ng",
        "double-quoted-width",
        "equivalent-values",
    ],
)
def test_cmos5l_expression_spacing_preserves_signoff_census(tmp_path, first, second):
    deck = _write_spice(tmp_path / "sg13cmos5l.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        f"M1 d g s b rfnmos l=0.72u {first}\nM2 d g s b rfnmos l=0.72u {second}\n",
    )
    kept = {"rfnmos": 1}
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert verdict["device_census"]["reference_source"] == {"RFNMOS": 1}
    assert unrecognised_device_gaps(verdict) == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (" ng = 1", " ng = 2"),
        (" ng={1}*2", " ng={1}*3"),
        (" ng={1}*2 m=1", " ng={1}*3 m=1"),
        (" ng='1'*2", " ng='1' * 3"),
        (' ng="1" * 2', ' ng="1"*3'),
        (" ng={1}*2", " ng={1}*2"),
        (" ng={ 1 *1 }", " ng={1 * 2}"),
        (" ng={1e-3}", " ng={1e - 3}"),
        (" ng=1 ng=2", " ng=2 ng=1"),
        (" ng={1>=1}", " ng=1"),
        (" ng={unknown+0}", " ng={unknown+0}"),
        (" ng=unknown", " ng=unknown"),
        (" ng=1e999", " ng=1e999"),
    ],
    ids=[
        "spaced",
        "braced-suffix",
        "braced-suffix-before-next-parameter",
        "single-quoted-suffix",
        "double-quoted-suffix",
        "same-incomplete-value",
        "different-expressions",
        "exponent-vs-subtraction",
        "reassigned",
        "boolean-vs-number",
        "unresolved-expression",
        "unresolved-name",
        "nonfinite",
    ],
)
def test_cmos5l_keeps_cards_apart_by_their_other_parameters(tmp_path, first, second):
    """The stock MOS class drops ``ng``: the fold must retain its parsed value."""
    cards = _card("rfnmos", first) + _card("rfnmos", second, name="M2")

    assert _census_of(tmp_path, cards) == {"RFNMOS": 2}


def test_cmos5l_does_not_fold_duplicate_card_names(tmp_path):
    cards = _card("rfnmos", " ng=1") + _card("rfnmos", " ng=1")
    cards += _card("rfnmos", " ng=1", name="M2")

    assert _census_of(tmp_path, cards) == {"RFNMOS": 3}


def test_cmos5l_mos_parameter_keys_are_scoped_to_each_circuit(tmp_path):
    first = _card("rfnmos", " ng=1") + _card("rfnmos", " ng=1", name="M2")
    second = _card("rfnmos", " ng=1") + _card("rfnmos", " ng=2", name="M2")
    cards = f".subckt first d g s b\n{first}.ends\n"
    cards += f".subckt second d g s b\n{second}.ends\n"

    assert _census_of(tmp_path, cards) == {"RFNMOS": 3}


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (" ng=1 ; finger = 1", " ng=1; finger = 2", 1),
        (" ng=1 ; ng = 2", " ng=2 ; ng = 1", 2),
        ("\n+ ng = 1 ; finger = 1", "\n+ ng = 1 ; finger = 2", 1),
        ("\n+ ng = 1 ; ng = 2", "\n+ ng = 2 ; ng = 1", 2),
        (" ; finger = 1\n+ ng = 1", " ; finger = 2\n+ ng = 2", 1),
    ],
    ids=[
        "different-comments",
        "different-parameters",
        "continued-same-parameter",
        "continued-different-parameters",
        "continued-comment",
    ],
)
def test_cmos5l_parallel_mos_fold_ignores_comments(tmp_path, first, second, expected):
    cards = _card("rfnmos", first) + _card("sg13_lv_nmos", " rfmode = 1" + second, "M2")

    assert _census_of(tmp_path, cards) == {"RFNMOS": expected}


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
            _card("rfnmos", " ng = 1 * 1") + _card("rfnmos", " ng=1 * 2", name="M2"),
            [("RFNMOS", 2, 1)],
        ),
    ],
    ids=["matching", "card_lost", "different-parallel-ng"],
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
