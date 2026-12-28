"""``klt signoff --check`` and ``citation.pex_layout_verified`` (issue #11577):
a report committed before the key existed is not drift, a committed key is
compared, and the exemption reaches no other key of the same name.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_pex_inputs import drop_unrecorded_pex_layout_verified
from test_signoff import DRC_CLEAN_ENVELOPE, _manifest, _write
from test_signoff_pex_layout_verified import _ROW, _pex


def _committed(tmp_path, pex, edit=lambda citation: None):
    manifest = _manifest(evidence={"7": pex})
    report = build_tier_report(manifest)
    edit(report["items"][_ROW]["citation"])
    return manifest, _write(tmp_path, "committed.json", report)


def test_check_matches_a_report_committed_before_the_field(tmp_path):
    def pop(citation):
        assert citation.pop("pex_layout_verified") is True

    manifest, committed = _committed(tmp_path, _pex(tmp_path, external=True)[0], pop)

    result = check_tier_report(committed, manifest)

    assert (result["status"], result["drift"]) == ("match", [])
    fresh = result["fresh"]["items"][_ROW]["citation"]
    assert fresh["pex_layout_verified"] is True


def test_check_compares_a_committed_field(tmp_path):
    def unread(citation):
        citation["pex_layout_verified"] = None

    manifest, committed = _committed(tmp_path, _pex(tmp_path, external=True)[0], unread)

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.{_ROW}.citation.pex_layout_verified"
    ]


def test_check_names_a_layout_that_stopped_verifying(tmp_path):
    """Only the new field moves -- ``input_verified`` stays ``null`` beside a
    ``scope: "external"`` testbench -- and the removed layout is still named
    behind the drift."""
    pex, files = _pex(tmp_path, external=True)
    manifest, committed = _committed(tmp_path, pex)
    files["layout.oas"].unlink()

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.{_ROW}.citation.pex_layout_verified"
    ]
    assert result["drift_files"] == [
        {
            "field": f"items.{_ROW}",
            "item": 7,
            "partition": None,
            "path": str(files["layout.oas"]),
            "status": "unverifiable",
        }
    ]


def test_check_matches_a_list_report_committed_before_the_field(tmp_path):
    """Each ``citations[]`` member predates the key, not only the primary."""
    members = [_pex(tmp_path / name)[0] for name in ("a", "b")]
    manifest = _manifest(evidence={"7": members})
    report = build_tier_report(manifest)
    row = report["items"][_ROW]
    for citation in (row["citation"], *row["citations"]):
        citation.pop("pex_layout_verified", None)
    committed = _write(tmp_path, "committed.json", report)

    result = check_tier_report(committed, manifest)

    assert (result["status"], result["drift"]) == ("match", [])


@pytest.mark.parametrize(("tamper", "exit_code"), [(False, 0), (True, 3)])
def test_check_drops_only_the_citation_field_not_a_rule_id_spelled_like_it(
    tmp_path, capsys, tamper, exit_code
):
    """The legacy ``pex`` citation still matches while a waived count under a
    DRC rule id of the same name is compared like any other."""
    drc = _write(
        tmp_path,
        "drc.json",
        {
            **DRC_CLEAN_ENVELOPE,
            "waived_count": 3,
            "waived_rule_counts": {"pex_layout_verified": 3},
        },
    )
    manifest = _manifest(evidence={"3": drc, "7": _pex(tmp_path)[0]})
    report = build_tier_report(manifest)
    del report["items"][_ROW]["citation"]["pex_layout_verified"]
    counts = report["items"][2]["citation"]["waived"]["waived_rule_counts"]
    assert counts == {"pex_layout_verified": 3}
    if tamper:
        counts.clear()
    committed = _write(tmp_path, "committed.json", report)
    manifest_path = _write(tmp_path, "manifest.json", manifest)

    code = main(
        ["signoff", "--manifest", manifest_path, "--check", committed]
        + ["--format", "json"]
    )

    result = json.loads(capsys.readouterr().out)
    assert code == exit_code
    assert [entry["field"] for entry in result["drift"]] == (
        ["items.2.citation.waived.waived_rule_counts.pex_layout_verified"]
        if tamper
        else []
    )


def test_drop_covers_each_citation_slot_and_nothing_else():
    """``citation``, ``citations[]`` and ``detail.cited_evidence``; a key of
    the same name anywhere else, or beyond the committed rows, stays."""
    key = {"pex_layout_verified": True}
    fresh = {
        "items": [
            {
                "citation": {**key, "waived": {"waived_rule_counts": dict(key)}},
                "citations": [dict(key), dict(key)],
                "detail": {"cited_evidence": dict(key), "other": dict(key)},
            },
            {"citation": dict(key)},
        ]
    }
    committed = {
        "items": [
            {
                "citation": {"waived": {"waived_rule_counts": {}}},
                "citations": [{}],
                "detail": {"cited_evidence": {}, "other": {}},
            }
        ]
    }

    assert drop_unrecorded_pex_layout_verified(committed, fresh) == {
        "items": [
            {
                "citation": {"waived": {"waived_rule_counts": key}},
                "citations": [{}, key],
                "detail": {"cited_evidence": {}, "other": key},
            },
            {"citation": key},
        ]
    }
    assert fresh["items"][0]["detail"]["cited_evidence"] == key


def test_drop_leaves_a_fleet_report_alone():
    fresh = {"blocks": [{"block": "demo-block"}]}

    assert drop_unrecorded_pex_layout_verified({"blocks": []}, fresh) is fresh


def test_drop_keeps_a_field_the_committed_report_carries():
    fresh = {"items": [{"citation": {"pex_layout_verified": None}}]}
    committed = {"items": [{"citation": {"pex_layout_verified": True}}]}

    assert drop_unrecorded_pex_layout_verified(committed, fresh) == fresh
