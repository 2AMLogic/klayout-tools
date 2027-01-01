"""``klt signoff --check`` and ``items[].unverified_inputs`` (issue #12416).

The summary restates citation fields that ``--check`` already compares, so
it is left out of the diff: a report committed before the key existed still
matches, an input that stopped verifying is drift on the citation field that
records it -- once, not a second time through the summary -- and the
exemption reaches no other key of the same name.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools._report_verify import LIST_ITEM
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_unverified_inputs import UNVERIFIED_INPUTS_REPORT_PATHS
from test_signoff import _manifest, _write
from test_signoff_input_index_basis import _git, _git_checkout
from test_signoff_pex_layout_verified import _ROW, _pex
from test_signoff_sim_closure import _circuit, _sim_report

#: Item 5's position in ``items[]``.
_SIM_ROW = 4


@pytest.fixture
def repo(tmp_path):
    return _git_checkout(tmp_path)


def _track(repo) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")


def _committed(repo, manifest, edit=lambda report: None) -> str:
    report = build_tier_report(manifest, repo_root=repo)
    edit(report)
    return _write(repo, "committed.json", report)


def _check(repo, committed, manifest) -> dict:
    return check_tier_report(committed, manifest, repo_root=repo)


def _fields(result) -> list[str]:
    return [entry["field"] for entry in result["drift"]]


def _without_summary(report) -> None:
    for item in report["items"]:
        item.pop("unverified_inputs", None)


def _unverifiable_pex(repo):
    """Item 7 over a report whose DUT was moved away before the commit."""
    pex, files = _pex(repo / "a")
    _track(repo)
    files["dut.spice"].rename(repo / "moved.spice")
    return _manifest(evidence={"7": pex}), files


def test_the_exclusion_is_the_item_level_key_and_nothing_else():
    assert UNVERIFIED_INPUTS_REPORT_PATHS == frozenset(
        {("items", LIST_ITEM, "unverified_inputs")}
    )


def test_check_matches_a_report_committed_before_the_summary(repo):
    manifest, _ = _unverifiable_pex(repo)

    def predate(report):
        assert "unverified_inputs" in report["items"][_ROW]
        _without_summary(report)

    result = _check(repo, _committed(repo, manifest, predate), manifest)

    assert (result["status"], result["drift"]) == ("match", [])
    # The response still shows what the running build renders.
    fresh = result["fresh"]["items"][_ROW]
    assert fresh["status"] == "met"
    assert fresh["unverified_inputs"]["unverifiable"] == 2


def test_check_matches_a_report_committed_with_the_summary(repo):
    manifest, _ = _unverifiable_pex(repo)

    result = _check(repo, _committed(repo, manifest), manifest)

    assert (result["status"], result["drift"]) == ("match", [])


@pytest.mark.parametrize("predates", [True, False])
def test_a_pex_input_that_stops_verifying_is_drift_on_its_citation(repo, predates):
    pex, files = _pex(repo / "a")
    _track(repo)
    manifest = _manifest(evidence={"7": pex})
    committed = _committed(repo, manifest, _without_summary if predates else str)
    files["dut.spice"].write_text("edited\n")

    result = _check(repo, committed, manifest)

    assert result["status"] == "drifted"
    # The existing verification results, each named once; the summary that
    # restates them adds no entry of its own.
    assert _fields(result) == [
        f"items.{_ROW}.citation.input_verified",
        f"items.{_ROW}.citation.pex_inputs.2.status",
        f"items.{_ROW}.citation.pex_inputs.3.status",
    ]
    fresh = result["fresh"]["items"][_ROW]
    assert fresh["unverified_inputs"]["stale"] == 2


@pytest.mark.parametrize("predates", [True, False])
def test_a_sim_include_that_goes_missing_is_drift_on_its_citation(repo, predates):
    _circuit(repo)
    manifest = _manifest(evidence={"5": _sim_report(repo)})
    _track(repo)
    committed = _committed(repo, manifest, _without_summary if predates else str)
    (repo / "sub.spice").rename(repo / "moved.spice")

    result = _check(repo, committed, manifest)

    assert result["status"] == "drifted"
    assert _fields(result) == [
        f"items.{_SIM_ROW}.citation.sim_closure.status",
        f"items.{_SIM_ROW}.citation.sim_closure.unverifiable",
    ]


def test_a_restored_input_is_drift_against_a_report_that_recorded_the_gap(repo):
    manifest, files = _unverifiable_pex(repo)
    committed = _committed(repo, manifest)
    (repo / "moved.spice").rename(files["dut.spice"])

    result = _check(repo, committed, manifest)

    assert result["status"] == "drifted"
    assert f"items.{_ROW}.citation.input_verified" in _fields(result)
    assert not any("unverified_inputs" in field for field in _fields(result))
    assert "unverified_inputs" not in result["fresh"]["items"][_ROW]


def test_the_same_name_anywhere_else_is_still_compared(repo):
    manifest, _ = _unverifiable_pex(repo)

    def misplace(report):
        report["unverified_inputs"] = {"stale": 0}
        report["items"][_ROW]["citation"]["unverified_inputs"] = {"stale": 0}

    result = _check(repo, _committed(repo, manifest, misplace), manifest)

    assert result["status"] == "drifted"
    assert _fields(result) == [
        f"items.{_ROW}.citation.unverified_inputs",
        "unverified_inputs",
    ]


def test_committed_report_round_trips_through_json(repo):
    """The summary is plain JSON: a committed file reads back equal."""
    manifest, _ = _unverifiable_pex(repo)
    report = build_tier_report(manifest, repo_root=repo)

    assert json.loads(json.dumps(report)) == report
