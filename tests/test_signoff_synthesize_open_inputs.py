"""`klt signoff` grades the open-input counts of a `klt synthesize` report
(issue #11674) like its latches, loops and multiply-driven nets, and still
grades evidence committed before the counts existed."""

from __future__ import annotations

import pytest

from test_signoff import _synth_item_1, _synthesize_envelope


@pytest.mark.parametrize(
    "field", ["open_input_pins", "undriven_nets"], ids=["open-pin", "undriven-net"]
)
def test_open_input_count_grades_item_1_unmet(tmp_path, field):
    item = _synth_item_1(tmp_path, _synthesize_envelope(**{field: 1}))

    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"


def test_zero_open_input_counts_grade_item_1_met(tmp_path):
    item = _synth_item_1(
        tmp_path,
        _synthesize_envelope(open_input_pins=0, undriven_nets=0, open_inputs=[]),
    )

    assert item["status"] == "met"


def test_counts_absent_from_older_evidence_still_grade_met(tmp_path):
    """A report committed before issue #11674 records no open-input counts;
    its evidence is judged on the counts it does record."""
    envelope = _synthesize_envelope()
    assert not {"open_input_pins", "undriven_nets"} & set(envelope["structural"])

    assert _synth_item_1(tmp_path, envelope)["status"] == "met"


def test_missing_structural_block_grades_unmet(tmp_path):
    envelope = _synthesize_envelope()
    envelope["structural"] = None

    assert _synth_item_1(tmp_path, envelope)["status"] == "unmet"


@pytest.mark.parametrize(
    "synthesis, counts",
    [
        ({"abc_script": "strash;ifraig;map"}, {"$_AND_": 1}),
        ({"abc_script": "strash;ifraig;map"}, None),
    ],
    ids=["unmapped-generic-cell", "no-cell-counts"],
)
def test_custom_abc_mapping_with_residual_logic_grades_unmet(
    tmp_path, synthesis, counts
):
    """The custom-mapping grade issue #4015 already had, unchanged by the
    move: generic logic that survived the caller's script is a finding."""
    envelope = _synthesize_envelope()
    envelope["synthesis"] = synthesis
    envelope["instance_counts_by_type"] = counts

    assert _synth_item_1(tmp_path, envelope)["status"] == "unmet"


def test_custom_abc_mapping_with_no_residual_logic_grades_met(tmp_path):
    envelope = _synthesize_envelope()
    envelope["synthesis"] = {"abc_script": "strash;ifraig;map"}
    envelope["instance_counts_by_type"] = {"sky130_fd_sc_hd__and2_1": 3}

    assert _synth_item_1(tmp_path, envelope)["status"] == "met"
