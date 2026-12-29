"""The item-7 opt-in ``require_digital_in_place`` on a **merged runset leg**
(issue #11089): ``klt pex --engine klayout-runset --deck <curated>
--digital-in-place`` writes a block whose boundary paths are that leg's own
statement, and ``klt signoff`` accepts it when it is well-formed, refuses a
tampered one, and grades a curated-engine report exactly as before. The
producer side is ``tests/test_pex_digital_in_place_merged.py``; the opt-in on
a curated report is ``tests/test_signoff_digital_in_place.py``, whose
envelope fixtures this file reuses.
"""

from __future__ import annotations

import pytest

from klayout_tools.pex_boundary_paths import boundary_paths, merged_boundary_paths
from klayout_tools.signoff_details import _format_digital_in_place
from klayout_tools.signoff_pex_disclosure import (
    DIGITAL_IN_PLACE_CELL_OPTION,
    REASON_DIGITAL_NOT_IN_PLACE,
    digital_in_place_block,
)
from test_pex_runset_signoff import (
    PEX_RUNSET_MERGED_PASS_ENVELOPE,
    PEX_RUNSET_PASS_ENVELOPE,
)
from test_signoff_digital_in_place import _COUPLED, _OPTION, _edited, _item7

#: A merged leg's correspondence as the envelope above carries it, with the
#: two lists the writer always publishes beside it.
_CORRESPONDENCE = {
    **PEX_RUNSET_MERGED_PASS_ENVELOPE["extraction"]["net_correspondence"],
    "unmatched_curated_clusters": [],
    "omitted_couplings": [],
}
_PATHS = merged_boundary_paths(_CORRESPONDENCE)
_MERGED = {
    **PEX_RUNSET_MERGED_PASS_ENVELOPE,
    "testbenches": _COUPLED["testbenches"],
    "extraction": {
        **PEX_RUNSET_MERGED_PASS_ENVELOPE["extraction"],
        "top": "MIXED_TOP",
        "net_correspondence": _CORRESPONDENCE,
    },
    "digital_in_place": _edited(cell="DIGI", boundary_paths=_PATHS),
}


def _block(**changes):
    return {**_MERGED["digital_in_place"], **changes}


def _paths(name, **changes):
    return {**_PATHS, name: {**_PATHS[name], **changes}}


def _graded(tmp_path, envelope):
    """Item 7's analog row under the opt-in, expecting the declared cell."""
    item = _item7(tmp_path, envelope, {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: "DIGI"})
    return (item["status"], item["reason"]), item


# --- A well-formed merged block stands as the claim ------------------------ #


def test_opt_in_accepts_a_well_formed_merged_block(tmp_path):
    (status, reason), item = _graded(tmp_path, _MERGED)

    assert (status, reason) == ("met", None)
    assert item["citation"]["digital_in_place"] == _MERGED["digital_in_place"]
    assert item["citation"]["pex_extraction"]["engine"] == "klayout-runset"


def test_a_merged_block_with_partial_coverage_stands_and_discloses_it(tmp_path):
    """Partial coverage is quoted, not graded: the block says what the merge
    attached, and the reader of the citation sees it beside the verdict."""
    partial = {
        **_CORRESPONDENCE,
        "unmatched_curated_clusters": [{"curated": "Y", "cluster_id": 4}],
        "omitted_couplings": [
            {"curated_nets": ["VGND", "Y"], "reason": "unmatched_endpoint"}
        ],
    }
    envelope = {
        **_MERGED,
        "extraction": {**_MERGED["extraction"], "net_correspondence": partial},
        "digital_in_place": _block(boundary_paths=merged_boundary_paths(partial)),
    }

    assert digital_in_place_block(envelope) == envelope["digital_in_place"]
    assert _graded(tmp_path, envelope)[0] == ("met", None)


def test_without_the_opt_in_the_merged_block_rides_the_citation(tmp_path):
    item = _item7(tmp_path, _MERGED)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["digital_in_place"]["boundary_paths"] == _PATHS


# --- A tampered merged block is refused ------------------------------------ #


_COUPLING = _PATHS["inter_block_coupling"]
_SUBSTRATE = _PATHS["substrate"]

#: One edit each to an otherwise well-formed block. Every one is a value
#: `klt pex` could not have written for the correspondence beside it.
_TAMPERED = [
    _block(boundary_paths=_paths("inter_block_coupling", modelled=False)),
    _block(boundary_paths=_paths("inter_block_coupling", lateral=True)),
    _block(boundary_paths=_paths("inter_block_coupling", scope="all nets")),
    _block(boundary_paths=_paths("inter_block_coupling", coverage=None)),
    _block(
        boundary_paths={
            **_PATHS,
            "inter_block_coupling": {
                k: v for k, v in _COUPLING.items() if k != "coverage"
            },
        }
    ),
    _block(
        boundary_paths=_paths(
            "inter_block_coupling",
            coverage={**_COUPLING["coverage"], "complete": False},
        )
    ),
    _block(
        boundary_paths=_paths(
            "inter_block_coupling",
            coverage={**_COUPLING["coverage"], "matched_nets": 2},
        )
    ),
    _block(boundary_paths=_paths("shared_supply_ground", distributed_rc=True)),
    _block(boundary_paths=_paths("shared_supply_ground", modelled=True)),
    _block(boundary_paths=_paths("substrate", dc_tie=None)),
    _block(
        boundary_paths=_paths(
            "substrate", dc_tie={**_SUBSTRATE["dc_tie"], "tie_resistance_ohm": 1.0}
        )
    ),
    # The curated engine's statement cannot stand in for the merged one.
    _block(
        boundary_paths=boundary_paths(
            lateral_coupling=False, distributed_rc=False, substrate_dc_tie=None
        )
    ),
    _block(boundary_paths={**_PATHS, "substrate": "not modelled"}),
]


@pytest.mark.parametrize("block", _TAMPERED)
def test_opt_in_refuses_a_tampered_merged_block(tmp_path, block):
    envelope = {**_MERGED, "digital_in_place": block}

    assert digital_in_place_block(envelope) is None
    assert _graded(tmp_path, envelope)[1]["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_a_flipped_coupling_claim_on_partial_coverage_is_refused(tmp_path):
    """The one edit the flag exists to catch: a partial merge reported as
    carrying the whole network."""
    partial = {
        **_CORRESPONDENCE,
        "unmatched_curated_clusters": [{"curated": "Y", "cluster_id": 4}],
    }
    paths = merged_boundary_paths(partial)
    flipped = {
        **paths,
        "inter_block_coupling": {
            **paths["inter_block_coupling"],
            "modelled": True,
            "coverage": {**paths["inter_block_coupling"]["coverage"], "complete": True},
        },
    }
    envelope = {
        **_MERGED,
        "extraction": {**_MERGED["extraction"], "net_correspondence": partial},
        "digital_in_place": _block(boundary_paths=flipped),
    }

    assert digital_in_place_block(envelope) is None


@pytest.mark.parametrize(
    "extraction",
    [
        # A plain runset leg's shape: no correspondence at all.
        PEX_RUNSET_PASS_ENVELOPE["extraction"] | {"parasitics_carried": True},
        # A merged leg that attached nothing: `klt pex` refuses the run.
        _MERGED["extraction"]
        | {"net_correspondence": {**_CORRESPONDENCE, "attached_card_count": 0}},
        # The count is an integer, never a boolean or a string.
        _MERGED["extraction"]
        | {"net_correspondence": {**_CORRESPONDENCE, "attached_card_count": True}},
        _MERGED["extraction"]
        | {"net_correspondence": {**_CORRESPONDENCE, "attached_card_count": "7"}},
        _MERGED["extraction"] | {"net_correspondence": "all matched"},
        # A list that is not one: read as malformed, never as empty.
        _MERGED["extraction"]
        | {"net_correspondence": {**_CORRESPONDENCE, "matched": 7}},
        _MERGED["extraction"]
        | {
            "net_correspondence": {
                **_CORRESPONDENCE,
                "substrate_return": "tied to ground",
            }
        },
    ],
)
def test_no_runset_shape_but_a_merged_leg_that_attached_cards_carries_the_block(
    tmp_path, extraction
):
    envelope = {**_MERGED, "extraction": extraction}

    assert digital_in_place_block(envelope) is None
    assert _graded(tmp_path, envelope)[1]["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_no_parasitics_still_outranks_the_opt_in_on_a_runset_leg(tmp_path):
    envelope = {
        **_MERGED,
        "extraction": {**_MERGED["extraction"], "parasitics_carried": False},
    }

    assert _graded(tmp_path, envelope)[1]["reason"] == "no_parasitics"


# --- A curated-engine report grades as before ------------------------------ #


def test_a_curated_report_is_unaffected_by_the_merged_branch(tmp_path):
    assert _item7(tmp_path, _COUPLED, _OPTION)["status"] == "met"
    # Its block is held to the curated statement, not the merged one.
    envelope = {**_COUPLED, "digital_in_place": _edited(boundary_paths=_PATHS)}

    assert digital_in_place_block(envelope) is None
    assert _item7(tmp_path, envelope, _OPTION)["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_the_merged_and_curated_statements_differ_where_the_models_do():
    """Hold the two apart where a reader could otherwise conflate them."""
    curated = boundary_paths(
        lateral_coupling=False, distributed_rc=False, substrate_dc_tie=None
    )

    assert curated["inter_block_coupling"]["modelled"] is True
    assert "coverage" not in curated["inter_block_coupling"]
    assert set(_PATHS["inter_block_coupling"]) == {
        "modelled",
        "lateral",
        "scope",
        "coverage",
    }
    assert (
        curated["shared_supply_ground"]["scope"]
        != _PATHS["shared_supply_ground"]["scope"]
    )
    # Both write a star now (issue #11528); the merged statement is the one
    # that names the terminal join and the lumped fallback.
    merged = _PATHS["shared_supply_ground"]["scope"]
    assert "terminal join" in merged and "no mappable terminal" in merged
    assert "terminal join" not in curated["shared_supply_ground"]["scope"]


# --- Text rendering -------------------------------------------------------- #


def test_digital_in_place_line_states_the_merged_coverage():
    line = _format_digital_in_place(_MERGED["digital_in_place"])

    assert "cell=DIGI x1" in line
    assert "inter_block_coupling=modelled(lateral=off)(coverage=complete)" in line
    assert "shared_supply_ground=not_modelled(distributed_rc=off)" in line
    assert "substrate=not_modelled" in line


def test_digital_in_place_line_names_a_partial_merge():
    partial = {
        **_CORRESPONDENCE,
        "unmatched_curated_clusters": [{"curated": "Y", "cluster_id": 4}],
        "omitted_couplings": [{"curated_nets": ["VGND", "Y"], "reason": "x"}],
    }
    line = _format_digital_in_place(
        _block(boundary_paths=merged_boundary_paths(partial))
    )

    assert (
        "inter_block_coupling=not_modelled(lateral=off)"
        "(coverage=partial (0 runset nets unmatched, 1 curated islands unmatched, "
        "1 couplings omitted))"
    ) in line
