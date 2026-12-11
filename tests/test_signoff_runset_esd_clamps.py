"""Signoff item 4 grades an SG13G2 report holding native ESD clamps (issue #9814).

Split from ``test_signoff_runset.py``, which sits at the file-size ceiling; the
helpers and the pinned-runset fixture are shared from there."""

from __future__ import annotations

import pytest

from klayout_tools import lvs_runset_census
from test_signoff import LVS_MATCH_ENVELOPE
from test_signoff_runset import _item_4, _runset_envelope
from test_signoff_runset import runset as runset

_CLAMP_SETS = [
    ("diodevdd_2kv",),
    ("diodevss_2kv",),
    ("diodevdd_2kv", "diodevss_2kv"),
]


def _source_census(tmp_path, models) -> dict[str, int]:
    """The reference-source evidence the engine records for a clamp-only pad
    cell, from the real census rather than a hand-written count."""
    deck = tmp_path / "sg13g2.lvs"
    deck.write_text('DEVICE_LIST = ["pdk__fet"]\n')
    cards = "".join(f"D{i} vdd pad vss {m} m=1\n" for i, m in enumerate(models, 1))
    ref = tmp_path / "ref.spice"
    ref.write_text(f".subckt pad_cell vdd pad vss\n{cards}.ends\n")
    counts = lvs_runset_census._reference_source_census(str(ref), str(deck))
    assert counts is not None, "the clamp reference must carry source evidence"
    return counts


@pytest.mark.parametrize("models", _CLAMP_SETS)
def test_matching_report_with_consistent_clamp_counts_is_met(tmp_path, runset, models):
    source = _source_census(tmp_path, models)
    assert source == {m.upper(): 1 for m in models}
    envelope = _runset_envelope(
        LVS_MATCH_ENVELOPE,
        runset,
        device_census={
            "layout": {m: 1 for m in models},
            "reference": {m.upper(): 1 for m in models},
            "reference_source": source,
        },
    )

    item = _item_4(tmp_path, envelope)

    assert item["status"] == "met", item


@pytest.mark.parametrize("models", _CLAMP_SETS)
def test_clamps_dropped_from_both_sides_stay_unrecognised(tmp_path, runset, models):
    """The source still names the clamps, so layout and converted reference
    agreeing on ``NMOS`` alone is the both-sides-drop case of issue #6902."""
    source = _source_census(tmp_path, models)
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
