"""Issue #11168: the ``klayout-runset`` source census looks a card up by its
element letter as well as its number, so ``M1`` and ``C1`` in one circuit do
not shadow each other and keep parallel cards from folding."""

from __future__ import annotations

import pytest

from klayout_tools import lvs_runset_census
from klayout_tools.signoff_runset import unrecognised_device_gaps
from test_lvs_runset_census import _DECK_TEXT, _clamp_reference, _write_spice

# Two identical cards per element letter, every letter numbered from 1.
_PAIRS = "".join(
    f"{letter}{number} {body}\n"
    for letter, body in (
        ("M", "d g s b nmod w=1u l=1u"),
        ("C", "p m 74f cap_cmim"),
        ("R", "a b 1k"),
        ("L", "a b 1n"),
        ("D", "a b dmod"),
        ("Q", "c b e qmod"),
    )
    for number in (1, 2)
)
_CLASSES = ("CAP_CMIM", "DMOD", "IND", "NMOD", "QMOD", "RES")


def _census_of(tmp_path, cards: str, deck_name="sg13g2.lvs"):
    deck = _write_spice(tmp_path / deck_name, _DECK_TEXT)
    ref = _write_spice(tmp_path / "ref.spice", cards)
    return lvs_runset_census._reference_source_census(ref, deck)


@pytest.mark.parametrize(
    ("deck_name", "per_class"),
    [("sg13g2.lvs", 1), ("sg13cmos5l.lvs", 1), ("gf180mcu.lvs", 2)],
)
def test_cards_sharing_a_number_across_letters_fold(tmp_path, deck_name, per_class):
    """Only the SG13G2 family folds; any other deck counts every card."""
    counts = _census_of(tmp_path, _PAIRS, deck_name)

    assert counts == dict.fromkeys(_CLASSES, per_class)


def test_a_matching_report_beside_a_colliding_number_has_no_gap(tmp_path):
    """The reported shape: a cap numbered like a MOS card left the MOS pair
    at two source cards against the runset's one device."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _write_spice(
        tmp_path / "ref.spice",
        "M1 d g s b nmod w=1u l=1u\nM2 d g s b nmod w=1u l=1u\nC1 p m 74f cap_cmim\n",
    )
    kept = {"NMOD": 1, "CAP_CMIM": 1}
    verdict = {"coverage": {}, "device_census": {"layout": kept, "reference": kept}}

    lvs_runset_census._attach_reference_source(verdict, ref, deck, {})

    assert verdict["device_census"]["reference_source"] == kept
    assert unrecognised_device_gaps(verdict) == []


def test_esd_clamps_still_fold_beside_cards_sharing_their_numbers(tmp_path):
    """The clamp's class is generic, so it does not imply the element letter."""
    deck = _write_spice(tmp_path / "sg13g2.lvs", _DECK_TEXT)
    ref = _clamp_reference(
        tmp_path,
        "D1 vdd pad vss diodevdd_2kv m=1",
        "D2 vdd pad vss diodevdd_2kv m=1",
        "C1 vdd vss 74f cap_cmim",
        "C2 vdd vss 74f cap_cmim",
        "M1 vdd pad vss vss nmod w=1u l=1u",
    )

    counts = lvs_runset_census._reference_source_census(ref, deck)

    assert counts == {"CAP_CMIM": 1, "DIODEVDD_2KV": 1, "NMOD": 1}


def test_a_generic_rf_card_borrows_no_signature_of_its_number(tmp_path):
    cards = (
        "C1 g w g2 sub sg13_hv_svaricap l=0.3u w=3.74u Nx=1\n"
        "C2 g w g2 sub sg13_hv_svaricap l=0.3u w=3.74u Nx=1\n"
        "M1 d g s b nmod w=1u l=1u\nM2 d g s b nmod w=1u l=1u\n"
    )

    assert _census_of(tmp_path, cards) == {"NMOD": 1, "SG13_HV_SVARICAP": 2}


def test_cards_the_lookup_cannot_identify_stay_unfolded(tmp_path):
    """Cards of an included file are read by the reader, not by the lookup."""
    _write_spice(tmp_path / "units.spice", "C1 p m 74f cap_cmim\nC2 p m 74f cap_cmim\n")

    assert _census_of(tmp_path, ".include units.spice\n") == {"CAP_CMIM": 2}
