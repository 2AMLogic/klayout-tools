"""The source census reads every three-terminal ``D`` model IHP's reader reads
(issue #9821), not only the two ESD clamps of issue #9814.

Split from ``test_lvs_runset_census.py``, which sits near the file-size
ceiling; its helpers are shared from there."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import lvs_runset_census
from klayout_tools.lvs_runset_reference import reference_spice_reader
from klayout_tools.lvs_runset_sg13g2_cards import folds_in_parallel, is_esd_clamp
from test_lvs_runset_census import _DECK_TEXT, _clamp_reference, _write_spice

#: The eight models beside ``diodevdd_2kv``/``diodevss_2kv`` that the pinned
#: deck's own unit fixtures use, each with the parameters its card carries
#: there (the isolbox card has a geometry, the diodes a multiplier).
SIBLING_MODELS = {
    "diodevdd_4kv": "m=1",
    "diodevss_4kv": "m=1",
    "idiodevdd_2kv": "m=1",
    "idiodevdd_4kv": "m=1",
    "idiodevss_2kv": "m=1",
    "idiodevss_4kv": "m=1",
    "schottky_nbl1": "m=1",
    "isolbox": "l=6.0u w=6.0u",
}
_FOLDING_MODELS = [model for model in SIBLING_MODELS if model != "isolbox"]
_DECKS = ["sg13g2.lvs", "sg13cmos5l.lvs"]


@pytest.mark.parametrize("deck_name", _DECKS)
@pytest.mark.parametrize("model", SIBLING_MODELS)
def test_sibling_models_count_as_their_own_class(tmp_path, deck_name, model):
    """Each card differs (its own pad net), so each counts, whatever the
    spelling: bare, a CDL ``$[...]`` wrapper, or a slash and mixed case."""
    params = SIBLING_MODELS[model]
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _clamp_reference(
        tmp_path,
        f"D1 vdd pad vss {model} {params}",
        f"D2 vdd pad2 vss $[{model.upper()}] {params}",
        f"D3 vdd pad3 vss / {model.capitalize()} {params}",
        pins="vdd pad pad2 pad3 vss",
    )

    assert lvs_runset_census._reference_source_census(ref, deck) == {model.upper(): 3}


def test_model_naming_a_foundry_token_is_recognised_by_the_substring_rule(tmp_path):
    """IHP's parser and ``create_diode`` test ``include?('diodev')``, so the
    census does too. The pinned reader's terminal map then reads only the
    ``diodevdd``/``diodevss``/``schottky``/``isolbox`` names, so a card like
    this one never reaches a runset report: recognising it can only make the
    source evidence larger, never let a report pass."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _clamp_reference(tmp_path, "D1 vdd pad vss nodiodev_x m=1")

    assert lvs_runset_census._reference_source_census(ref, deck) == {"NODIODEV_X": 1}


@pytest.mark.parametrize(
    "card",
    [
        # A token in a net name does not widen what the model field names.
        "D1 diodev_net schottky_net isolbox_net diodefoo m=1",
        "D1 vdd pad vss $[diodefoo_isol] m=1",
        # A recognised model on another net count is not the three-terminal
        # shape, whichever of the eight it is.
        "D1 vdd pad vss x idiodevss_4kv m=1",
        "D1 vdd pad vss x schottky_nbl1 m=1",
        "D1 vdd pad vss x isolbox l=6.0u w=6.0u",
    ],
)
def test_unrecognised_or_mis_shaped_sibling_card_fails_closed(tmp_path, card):
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _clamp_reference(
        tmp_path,
        "D0 vdd pad vss isolbox l=6.0u w=6.0u",
        card,
        pins="vdd pad vss x diodev_net schottky_net isolbox_net",
    )

    assert lvs_runset_census._reference_source_census(ref, deck) is None
    with pytest.raises(RuntimeError):
        kdb.Netlist().read(ref, reference_spice_reader(deck))


@pytest.mark.parametrize("model", _FOLDING_MODELS)
@pytest.mark.parametrize(
    ("deck_name", "deck_vars", "expected"),
    [
        ("sg13g2.lvs", {}, 4),
        ("sg13cmos5l.lvs", {}, 4),
        ("sg13g2.lvs", {"no_simplify": "true"}, 5),
        ("sg13g2.lvs", {"no_simplify": "true", "combine_devices": "true"}, 4),
    ],
)
def test_only_identical_parallel_sibling_cards_fold(
    tmp_path, model, deck_name, deck_vars, expected
):
    """The deck reads these models as one class (``Esd3Term``), which folds
    identical parallel cards exactly as the two original clamps do."""
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    params = SIBLING_MODELS[model]
    ref = _clamp_reference(
        tmp_path,
        f"D1 vdd pad vss {model} {params}",
        f"D2 vdd pad vss $[{model}] {params}",
        f"D3 vdd other vss {model} {params}",
        f"D4 vss pad vdd {model} {params}",
        f"D5 vdd pad vss {model} m=2",
        pins="vdd pad vss other",
    )

    counts = lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)

    assert counts == {model.upper(): expected}


@pytest.mark.parametrize(
    ("deck_name", "deck_vars"),
    [
        ("sg13g2.lvs", {}),
        ("sg13cmos5l.lvs", {}),
        ("sg13g2.lvs", {"combine_devices": "true"}),
        ("sg13g2.lvs", {"no_simplify": "true"}),
        ("sg13g2.lvs", {"no_simplify": "true", "combine_devices": "true"}),
    ],
)
def test_identical_parallel_isolbox_cards_count_separately(
    tmp_path, deck_name, deck_vars
):
    """The pinned ``Isolbox3Term`` turns parallel combination off, so the
    runset keeps every card whatever the combining options say; the census
    must not credit a fold the runset does not make."""
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _clamp_reference(
        tmp_path,
        "D1 vdd pad vss isolbox l=6.0u w=6.0u",
        "D2 vdd pad vss isolbox l=6.0u w=6.0u",
        "D3 vdd pad vss $[isolbox] l=6.0u w=6.0u",
        "D4 vdd pad vss isolbox l=7.0u w=6.0u",
    )

    counts = lvs_runset_census._reference_source_census(ref, deck, deck_vars=deck_vars)

    assert counts == {"ISOLBOX": 4}


@pytest.mark.parametrize(
    ("element", "model", "nets", "expected"),
    [
        ("D", "DIODEVDD_2KV", 3, True),
        ("D", "idiodevss_4kv", 3, True),
        ("D", "Schottky_NBL1", 3, True),
        ("D", "isolbox", 3, True),
        ("D", "nodiodev_x", 3, True),
        ("D", "diodefoo", 3, False),
        ("D", "", 3, False),
        ("D", "diodevdd_2kv", 2, False),
        ("D", "diodevdd_2kv", 4, False),
        ("Q", "diodevdd_2kv", 3, False),
    ],
)
def test_three_terminal_predicate_is_the_foundry_rule(element, model, nets, expected):
    assert is_esd_clamp(element, model, ["n"] * nets) is expected


def test_only_isolbox_is_exempt_from_parallel_folding():
    assert folds_in_parallel("DIODEVDD_2KV")
    assert folds_in_parallel("SCHOTTKY_NBL1")
    assert not folds_in_parallel("ISOLBOX")
    assert not folds_in_parallel("isolbox")
