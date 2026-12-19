"""Signoff item 4 grades an SG13G2 report holding native ESD clamps (issue #9814).

Split from ``test_signoff_runset.py``, which sits at the file-size ceiling; the
helpers and the pinned-runset fixture are shared from there."""

from __future__ import annotations

import pytest

from klayout_tools import lvs_runset_census
from test_lvs_runset_census_three_terminal_d import SIBLING_MODELS
from test_signoff import LVS_MATCH_ENVELOPE
from test_signoff_runset import _item_4, _runset_envelope
from test_signoff_runset import runset as runset

_CLAMP_SETS = [
    ("diodevdd_2kv",),
    ("diodevss_2kv",),
    ("diodevdd_2kv", "diodevss_2kv"),
]
# The sibling three-terminal ``D`` models of issue #9821, alone and mixed with
# an original clamp and with ``isolbox``, whose parallel cards never fold.
_SIBLING_SETS = [(model,) for model in SIBLING_MODELS] + [
    ("diodevdd_2kv", "schottky_nbl1", "isolbox"),
]


def _source_census(tmp_path, models, *, deck_vars=None) -> dict[str, int]:
    """The reference-source evidence the engine records for a clamp-only pad
    cell, from the real census rather than a hand-written count."""
    deck = tmp_path / "sg13g2.lvs"
    deck.write_text('DEVICE_LIST = ["pdk__fet"]\n')
    cards = "".join(f"D{i} vdd pad vss {m} m=1\n" for i, m in enumerate(models, 1))
    ref = tmp_path / "ref.spice"
    ref.write_text(f".subckt pad_cell vdd pad vss\n{cards}.ends\n")
    counts = lvs_runset_census._reference_source_census(
        str(ref), str(deck), deck_vars=deck_vars
    )
    assert counts is not None, "the clamp reference must carry source evidence"
    return counts


@pytest.mark.parametrize("models", _CLAMP_SETS)
@pytest.mark.parametrize(
    ("deck_vars", "expected"), [({}, 1), ({"no_simplify": "true"}, 2)]
)
def test_matching_report_with_consistent_clamp_counts_is_met(
    tmp_path, runset, models, deck_vars, expected
):
    source = _source_census(tmp_path, models * 2, deck_vars=deck_vars)
    assert source == {m.upper(): expected for m in models}
    envelope = _runset_envelope(
        LVS_MATCH_ENVELOPE,
        runset,
        device_census={
            "layout": {m: expected for m in models},
            "reference": {m.upper(): expected for m in models},
            "reference_source": source,
        },
    )

    item = _item_4(tmp_path, envelope)

    assert item["status"] == "met", item


@pytest.mark.parametrize("models", _SIBLING_SETS)
@pytest.mark.parametrize("deck_vars", [{}, {"no_simplify": "true"}])
def test_matching_report_with_sibling_models_is_met(
    tmp_path, runset, models, deck_vars
):
    """Two identical parallel cards of each model: one device after the deck
    folds them, two without, and always two for ``isolbox``, which the pinned
    deck never folds. The census must agree with the converted reference."""
    source = _source_census(tmp_path, models * 2, deck_vars=deck_vars)
    expected = {
        m.upper(): 2 if m == "isolbox" or deck_vars.get("no_simplify") else 1
        for m in models
    }
    assert source == expected
    envelope = _runset_envelope(
        LVS_MATCH_ENVELOPE,
        runset,
        device_census={
            "layout": {m.lower(): n for m, n in expected.items()},
            "reference": expected,
            "reference_source": source,
        },
    )

    item = _item_4(tmp_path, envelope)

    assert item["status"] == "met", item


@pytest.mark.parametrize("models", _CLAMP_SETS + _SIBLING_SETS)
def test_clamps_dropped_from_both_sides_stay_unrecognised(tmp_path, runset, models):
    """Even after parallel clamps fold, the source counts still expose a drop
    from both layout and converted reference (issue #6902)."""
    source = _source_census(tmp_path, models * 2)
    envelope = _runset_envelope(
        LVS_MATCH_ENVELOPE,
        runset,
        device_census={
            "layout": {"NMOS": 2},
            "reference": {"NMOS": 2},
            "reference_source": {"NMOS": 2, **source},
        },
    )

    item = _item_4(tmp_path, envelope)

    assert item["status"] == "unmet"
    assert item["reason"] == "runset_unrecognised_device"
    gaps = item["detail"]["runset_device_gaps"]
    for model in models:
        assert any(
            model.upper() in gap and "dropped on both sides" in gap for gap in gaps
        )
