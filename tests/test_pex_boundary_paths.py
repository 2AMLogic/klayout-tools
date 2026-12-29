"""The merged runset leg's ``digital_in_place.boundary_paths`` statement
(issue #11089): what ``klt pex --engine klayout-runset --deck <curated>``
writes about the cards its merge actually attached, read off the
``extraction.net_correspondence`` block. The curated engine's statement is
tested where it is produced, ``tests/test_pex_digital_in_place.py``; the
end-to-end merged run is ``tests/test_pex_digital_in_place_merged.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.extract_base import PARASITIC_MODEL_SCOPE
from klayout_tools.pex_boundary_paths import format_coverage, merged_boundary_paths

#: A merged leg's ``extraction.net_correspondence`` after a complete merge:
#: every curated parasitic island matched, nothing dropped, one DC tie.
_CORRESPONDENCE = {
    "matched": [{"runset": "\\$1", "curated": "A", "cluster_id": 1}],
    "unmatched_runset_nets": ["\\$7"],
    "unmatched_curated_nets": [],
    "unmatched_curated_clusters": [],
    "disagreements": [],
    "omitted_couplings": [],
    "substrate_return": {
        "curated": "vsubs",
        "runset": None,
        "node": "vsubs",
        "tie_resistance_ohm": 1e12,
    },
    "attached_card_count": 3,
}

_OMITTED = {"curated_nets": ["B", "Y"], "reason": "ambiguous_label"}


def _partial(**changes):
    return {
        **_CORRESPONDENCE,
        "unmatched_curated_clusters": [{"curated": "B", "cluster_id": 2}],
        "omitted_couplings": [_OMITTED],
        **changes,
    }


def test_merged_paths_describe_the_cards_the_writer_wrote():
    """AC 4: the supply and substrate entries are the merged writer's own
    topology and tie, not the curated engine's star and tie block."""
    paths = merged_boundary_paths(_CORRESPONDENCE)

    coupling = paths["inter_block_coupling"]
    assert (coupling["modelled"], coupling["lateral"]) == (True, False)
    assert coupling["coverage"] == {
        "complete": True,
        "matched_nets": 1,
        "unmatched_runset_net_count": 1,
        "unmatched_curated_island_count": 0,
        "omitted_couplings": [],
    }
    assert "carried between matched nets only" in coupling["scope"]
    assert PARASITIC_MODEL_SCOPE["coupling"] not in coupling["scope"]
    supply = paths["shared_supply_ground"]
    assert (supply["modelled"], supply["distributed_rc"]) == (False, False)
    assert supply["scope"].startswith(
        "per matched net, a star over the runset device terminals"
    )
    assert "contact and via (cut) resistance not included" in supply["scope"]
    assert "extraction.net_correspondence.series_resistance" in supply["scope"]
    assert "the taps share no impedance" in supply["scope"]
    assert supply["scope"].endswith("not a power-grid solve")
    assert PARASITIC_MODEL_SCOPE["resistance"] not in supply["scope"]
    substrate = paths["substrate"]
    assert substrate["modelled"] is False
    assert substrate["dc_tie"] == _CORRESPONDENCE["substrate_return"]
    assert "separate global node with the deck's DC tie" in substrate["scope"]
    assert "couples nets across the block boundary" in substrate["scope"]


def test_partial_coverage_drops_the_coupling_claim_and_names_what_was_left_out():
    """AC 6: an unmatched island or a dropped coupling is visible beside the
    statement, and the statement no longer claims the whole network."""
    coupling = merged_boundary_paths(_partial())["inter_block_coupling"]

    assert coupling["modelled"] is False
    assert coupling["coverage"] == {
        "complete": False,
        "matched_nets": 1,
        "unmatched_runset_net_count": 1,
        "unmatched_curated_island_count": 1,
        "omitted_couplings": [_OMITTED],
    }
    # Either cause alone is enough.
    for alone in (
        _partial(unmatched_curated_clusters=[]),
        _partial(omitted_couplings=[]),
    ):
        assert merged_boundary_paths(alone)["inter_block_coupling"]["modelled"] is False
    # A runset net the curated leg never modelled is not a loss by itself.
    assert (
        merged_boundary_paths(_CORRESPONDENCE)["inter_block_coupling"]["modelled"]
        is True
    )


def test_merged_substrate_tie_is_null_when_the_writer_wrote_no_tie():
    untied = {k: v for k, v in _CORRESPONDENCE.items() if k != "substrate_return"}

    assert merged_boundary_paths(untied)["substrate"]["dc_tie"] is None
    assert merged_boundary_paths({})["substrate"]["dc_tie"] is None


def test_an_empty_correspondence_reads_as_nothing_left_out_and_nothing_matched():
    assert merged_boundary_paths({})["inter_block_coupling"]["coverage"] == {
        "complete": True,
        "matched_nets": 0,
        "unmatched_runset_net_count": 0,
        "unmatched_curated_island_count": 0,
        "omitted_couplings": [],
    }


@pytest.mark.parametrize(
    ("coverage", "text"),
    [
        ({"complete": True}, "complete"),
        ("all", "unknown"),
        (
            {"complete": "yes"},
            "partial (? runset nets unmatched, ? curated islands unmatched, "
            "? couplings omitted)",
        ),
    ],
)
def test_coverage_text(coverage, text):
    """A ``complete`` that is not the literal ``True`` is no claim either;
    every count of the wrong shape renders as ``?``."""
    assert format_coverage(coverage) == text


def test_coverage_text_names_what_was_left_out():
    coverage = merged_boundary_paths(_partial())["inter_block_coupling"]["coverage"]

    assert format_coverage(coverage) == (
        "partial (1 runset nets unmatched, 1 curated islands unmatched, "
        "1 couplings omitted)"
    )
    # A count or list of the wrong shape renders as `?`, never raises.
    coverage["omitted_couplings"] = "none"
    del coverage["unmatched_runset_net_count"]
    assert format_coverage(coverage) == (
        "partial (? runset nets unmatched, 1 curated islands unmatched, "
        "? couplings omitted)"
    )
