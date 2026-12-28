"""Issue #10608: ``klt signoff`` refuses a ``klayout-runset`` LVS report that
was compared under ``layout.label_scope`` for T1 items 4 and 11, whatever its
status. The operator ruling on #6914 keeps a modified comparison diagnostic."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from klayout_tools import signoff_runset
from klayout_tools.signoff_power_delivery import _failed_lvs_verdict
from test_signoff import (
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    LVS_MISMATCH_ENVELOPE,
)
from test_signoff_runset import _item_4, _lvs_citations, _lvs_items, _runset_envelope
from test_signoff_runset import runset as runset
from test_signoff_runset_inductor import _mirrored_inductor_envelope

REASON = "runset_label_scoped"


@pytest.mark.parametrize("scope", ["top", "bogus", False])
def test_a_passing_scoped_report_is_refused_by_name(
    tmp_path, runset, monkeypatch, scope
):
    """The pinned runset, a full census and a clean compare do not help, and
    the runset is not read to say so. A value klt never writes fails closed."""
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    _lvs_citations(_lvs_items(tmp_path, envelope))  # both items met without it

    digest = Mock(side_effect=AssertionError("a scoped report needs no re-hash"))
    monkeypatch.setattr(signoff_runset, "sha256_file", digest)
    for item in _lvs_items(tmp_path, {**envelope, "label_scope": scope}):
        assert item["status"] == "unmet", item
        assert item["reason"] == REASON
        assert item["citation"] is None


def test_the_refusal_detail_names_the_scope(runset):
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    assert "label_scope" not in signoff_runset.runset_refusal_detail(envelope)
    detail = signoff_runset.runset_refusal_detail({**envelope, "label_scope": "top"})
    assert detail["label_scope"] == "top"
    assert detail["pdk_pin"]["pdk"] == "ihp-sg13g2"


def test_a_failing_scoped_report_is_named_too(tmp_path, runset):
    """Fixing its findings would not make it evidence, so the reason says that
    first; the report's own status stays readable beside it."""
    envelope = _runset_envelope(LVS_MISMATCH_ENVELOPE, runset, label_scope="top")
    item = _item_4(tmp_path, envelope)
    assert item["reason"] == REASON
    assert item["detail"]["cited_evidence"]["check_status"] == "mismatch"
    assert _failed_lvs_verdict(envelope, None)[0] == REASON
    reason, detail = _failed_lvs_verdict(envelope, {"supply_nets": ["VDD"]})
    assert reason == REASON
    assert detail["power_delivery"]["lvs_status"] == "mismatch"

    # Ahead of the mirrored-inductor2 limit, whose detail item 11 still carries.
    mirrored = _mirrored_inductor_envelope(LVS_MISMATCH_ENVELOPE, runset)
    mirrored["label_scope"] = "top"
    reason, detail = _failed_lvs_verdict(mirrored, None)
    assert reason == REASON
    assert detail["inductor_terminal_order"]["layout_terminal_1_net"] == "LB"


def test_an_inline_scoped_report_is_graded_as_before(tmp_path):
    """The curated engine owns its extraction and #9298 reports the field on
    evidence that has always counted; only a runset report is refused."""
    envelope = {**LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, "label_scope": "top"}
    _lvs_citations(_lvs_items(tmp_path, envelope))
