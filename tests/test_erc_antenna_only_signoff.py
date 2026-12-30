"""How ``klt signoff`` reads a ``klt erc --antenna-only`` report (issue #12120):
it never counts as a passing ``erc`` run, in envelope aggregation, as a
numbered citation or for T1 item 11.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.erc import run_erc
from klayout_tools.signoff import build_signoff, build_tier_report
from test_erc_antenna_only import _inputs
from test_signoff import LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """A repo root, so signoff records the report's ``file`` against it."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _write(tmp_path, name: str, payload: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def _antenna_clean_report(tmp_path, *, pdk="sky130", **extra) -> str:
    """A real antenna-clean ``--antenna-only`` report over the layout with a
    missing tie, an absent supply and a floating gate."""
    gds, spec = _inputs(tmp_path, signal_um=3.0, **extra)
    report = run_erc(gds, spec, pdk=pdk, antenna_only=True)
    assert report["erc_finding_count"] == 0
    return _write(tmp_path, "erc.json", report)


def test_envelope_aggregation_does_not_pass_it(tmp_path):
    path = _antenna_clean_report(tmp_path)

    result = build_signoff([path])

    (check,) = result["checks"]
    assert result["status"] == "fail"
    assert check["kind"] == "erc" and check["status"] == "clean"
    assert check["passed"] is False
    assert check["detail"]["erc_antenna_only"] is True
    assert check["detail"]["erc_status"] == "not_checked"


def test_a_full_report_still_passes(tmp_path):
    """Neither the echo nor a skip record: graded as before."""
    allowed = [{"box": [0, 10, 1, 10.5], "reason": "spare gate"}]
    supply = [{"name": "VPWR", "kind": "supply"}]  # keeps its antenna exemption
    gds, spec = _inputs(
        tmp_path, signal_um=3.0, nets=supply, ties=[], floating_gate_allowed=allowed
    )
    report = run_erc(gds, spec, pdk="sky130")

    (check,) = build_signoff([_write(tmp_path, "full.json", report)])["checks"]

    assert check["passed"] is True
    assert "erc_antenna_only" not in check["detail"]


def _item(result: dict, item_id: int) -> dict:
    return next(i for i in result["items"] if i["id"] == item_id)


def _graded(tmp_path, evidence: dict) -> dict:
    manifest = {"block": "demo", "kind": "analog", "evidence": evidence}
    return build_tier_report(manifest, repo_root=tmp_path)


def test_numbered_citation_does_not_pass_it(tmp_path):
    path = _antenna_clean_report(tmp_path)

    item = _item(_graded(tmp_path, {"5": path}), 5)

    assert item["status"] == "unmet"
    assert item["reason"] == "partial_coverage"
    assert item["detail"]["erc_antenna_only"] is True


@pytest.mark.parametrize("with_lvs", [True, False], ids=["erc+lvs", "erc-alone"])
def test_item_11_does_not_pass_it(tmp_path, with_lvs):
    parts = [_antenna_clean_report(tmp_path)]
    if with_lvs:
        lvs = LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE
        parts.append(_write(tmp_path, "lvs.json", lvs))

    item = _item(_graded(tmp_path, {"11": parts}), 11)

    assert item["status"] == "unmet"
    assert item["reason"] == "partial_coverage"
    assert item["detail"] == {"erc_antenna_only": True}


@pytest.mark.parametrize("echo", [None, False], ids=["echo-removed", "echo-false"])
def test_skip_records_outweigh_a_missing_or_false_echo(tmp_path, echo):
    """``erc_coverage`` still says connectivity was skipped."""
    report = json.loads(Path(_antenna_clean_report(tmp_path)).read_text())
    del report["antenna_only"]
    if echo is not None:
        report["antenna_only"] = echo
    path = _write(tmp_path, "edited.json", report)

    (check,) = build_signoff([path])["checks"]

    assert check["passed"] is False
    assert check["detail"]["erc_antenna_only"] is True
    for item_id in (5, 11):
        item = _item(_graded(tmp_path, {str(item_id): path}), item_id)
        assert item["status"] == "unmet"
        assert item["reason"] == "partial_coverage"
        assert item["detail"]["erc_antenna_only"] is True


def test_ungraded_antenna_only_report_does_not_pass(tmp_path):
    """With nothing graded on either half there is no verdict to lean on."""
    path = _antenna_clean_report(tmp_path, pdk=None)

    (check,) = build_signoff([path])["checks"]
    item = _item(_graded(tmp_path, {"11": path}), 11)

    assert check["status"] == "not_checked" and check["passed"] is False
    assert item["status"] == "unmet" and item["reason"] == "partial_coverage"


def test_antenna_violation_stays_a_check_failure(tmp_path):
    gds, spec = _inputs(tmp_path)
    report = run_erc(gds, spec, pdk="sky130", antenna_only=True)

    item = _item(_graded(tmp_path, {"5": _write(tmp_path, "erc.json", report)}), 5)

    assert item["reason"] == "check_failed"
