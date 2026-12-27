"""``klt signoff --reproducible`` (issue #10106): a committed record that does
not depend on whether the grading host can read the runset a cited
PDK-runset LVS report names.

The mode normalises ``deck_drift`` the same way (issue #11337); those cases
are in ``test_signoff_deck_drift_reproducible``, and here it shows only as
the LVS citations' ``deck_drift`` reading ``not_recorded``.

These reuse ``test_signoff_runset.py``'s fixtures and sit beside that module
rather than inside it: it sits at the per-file size ratchet's hard limit
(``scripts/check_file_size_baseline.py``).
"""

# ruff: noqa: F401, F811  (the `runset` fixture is imported from the sibling module)

from __future__ import annotations

import copy
import json
from unittest.mock import Mock

import pytest

from klayout_tools import signoff_runset
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_runset import reproducible_rendering
from test_signoff import (
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    _item_11,
    _manifest,
    _power_delivery_evidence,
    _write,
)
from test_signoff_runset import _lvs_citations, _lvs_items, _runset_envelope, runset

#: The ways a cited runset can be unavailable on a host, as
#: ``test_signoff_runset.py`` parametrizes them.
_UNAVAILABLE = ["missing-absolute", "absent", "non-string"]

_STATUS = "runset_rehash_status"


def _unavailable(envelope: dict, tmp_path, case: str) -> dict:
    """Point a runset report at a deck this host cannot read."""
    if case == "missing-absolute":
        envelope["deck_file"] = str(tmp_path / "missing.lvs")
    elif case == "absent":
        del envelope["deck_file"]
    else:
        envelope["deck_file"] = 42
    return envelope


def _report(tmp_path, envelope: dict) -> dict:
    """The tier report for a manifest citing ``envelope`` for items 4 and 11."""
    parts = _power_delivery_evidence(tmp_path, lvs_envelope=envelope)
    return build_tier_report(_manifest(evidence={"4": parts[1], "11": parts}))


def _bytes(report: dict) -> str:
    """The bytes ``-o`` writes for ``report``."""
    return json.dumps(report, indent=2) + "\n"


def _runset_citations(report: dict) -> tuple[dict, dict]:
    """Item 4's citation and item 11's LVS part: the two places one cited
    runset report is rendered."""
    item_4 = next(item for item in report["items"] if item["id"] == 4)
    lvs_part = next(
        part for part in _item_11(report)["citation"]["parts"] if part["kind"] == "lvs"
    )
    return item_4["citation"], lvs_part


def _statuses(report: dict) -> tuple:
    return tuple(citation.get(_STATUS) for citation in _runset_citations(report))


def _without_status(value):
    """``value`` with every ``runset_rehash_status`` removed, recursively."""
    if isinstance(value, dict):
        return {k: _without_status(v) for k, v in value.items() if k != _STATUS}
    if isinstance(value, list):
        return [_without_status(v) for v in value]
    return value


def _as_the_mode_records(value):
    """``value`` with every ``runset_rehash_status`` removed and every
    ``deck_drift`` entry's live comparison replaced by the mode's (issue
    #11337: a default render as ``--reproducible`` records it, the runset
    status aside, which differs by design)."""
    if isinstance(value, dict):
        replaced = {
            k: _as_the_mode_records(v) for k, v in value.items() if k != _STATUS
        }
        if "cited_deck_content_hash" in replaced and "state" in replaced:
            replaced["state"] = "not_recorded"
            replaced["running_deck_content_hash"] = None
        return replaced
    if isinstance(value, list):
        return [_as_the_mode_records(v) for v in value]
    return value


@pytest.mark.parametrize("case", _UNAVAILABLE)
def test_record_is_byte_identical_with_the_runset_present_or_not(
    tmp_path, runset, case
):
    """AC: the same manifest and evidence render the same bytes whether the
    runset is present (hash matching) or absent -- item 4 and item 11's LVS
    half alike. Without the mode the two renders differ: the reported defect."""
    present = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    default_present = _report(tmp_path, present)
    default_absent = _report(
        tmp_path, _unavailable(copy.deepcopy(present), tmp_path, case)
    )

    assert _bytes(default_present) != _bytes(default_absent)
    assert _statuses(default_present) == (None, None)
    assert _statuses(default_absent) == ("unverifiable", "unverifiable")

    with reproducible_rendering():
        rendered = _bytes(_report(tmp_path, present))
        assert rendered == _bytes(
            _report(tmp_path, _unavailable(copy.deepcopy(present), tmp_path, case))
        )

    report = json.loads(rendered)
    assert _statuses(report) == ("not_recorded", "not_recorded")
    for default in (default_present, default_absent):
        assert _without_status(report) == _as_the_mode_records(default)


def test_every_citation_states_the_scope_with_one_value_on_both_hosts(tmp_path, runset):
    """AC: the citation states its verification scope explicitly, with the
    same value whether the re-hash matched or could not be attempted, and
    keeps distinguishing that from the default mode's "attempted,
    unavailable"."""
    present = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    absent = _unavailable(copy.deepcopy(present), tmp_path, "absent")

    with reproducible_rendering():
        hosts = [_lvs_citations(_lvs_items(tmp_path, env)) for env in (present, absent)]

    assert hosts[0] == hosts[1]
    for citation in hosts[0]:
        assert citation[_STATUS] == signoff_runset.REHASH_NOT_RECORDED
        assert citation[_STATUS] != signoff_runset.REHASH_UNVERIFIABLE
        assert citation["engine"] == "klayout-runset"
        assert citation["pdk_pin"]["pdk"] == "ihp-sg13g2"
    assert [c[_STATUS] for c in _lvs_citations(_lvs_items(tmp_path, absent))] == [
        "unverifiable",
        "unverifiable",
    ]


@pytest.mark.parametrize("readable", [True, False])
def test_the_runset_is_still_rehashed_once_per_item(
    tmp_path, runset, monkeypatch, readable
):
    """AC: the mode changes the rendering, not the check -- item 4 and item
    11 each still attempt the live re-hash, as without the mode."""
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    digest = (
        Mock(wraps=signoff_runset.sha256_file)
        if readable
        else Mock(side_effect=OSError("cannot read runset"))
    )
    monkeypatch.setattr(signoff_runset, "sha256_file", digest)

    with reproducible_rendering():
        items = _lvs_items(tmp_path, envelope)

    assert all(item["status"] == "met" for item in items), items
    assert digest.call_count == 2


def test_a_drifted_runset_is_still_a_mismatch(tmp_path, runset):
    """AC: a readable runset that no longer hashes to its pin is refused
    exactly as without the mode, and the refusal never claims the re-hash
    was not recorded."""
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    runset.write_text("# edited after the run\n")

    with reproducible_rendering():
        items = _lvs_items(tmp_path, envelope)

    for item in items:
        assert item["status"] == "unmet", item
        assert item["reason"] == "runset_hash_mismatch"
        assert item["citation"] is None
        assert _STATUS not in json.dumps(item.get("detail"))


def test_an_unpinned_runset_is_still_refused_unread(tmp_path, runset, monkeypatch):
    monkeypatch.setattr(signoff_runset, "PINNED_RUNSETS", {})
    digest = Mock(side_effect=AssertionError("an unpinned deck must not be read"))
    monkeypatch.setattr(signoff_runset, "sha256_file", digest)
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)

    with reproducible_rendering():
        items = _lvs_items(tmp_path, envelope)

    assert [item["reason"] for item in items] == ["runset_not_pinned"] * 2
    assert [item["citation"] for item in items] == [None, None]
    digest.assert_not_called()


def test_a_curated_report_changes_only_in_its_deck_drift(tmp_path):
    """A curated-deck report names no runset, so the mode reaches it only
    through ``deck_drift`` (issue #11337): its LVS citation records
    ``not_recorded`` instead of the live ``current``, and nothing else moves.
    The runset half of the mode is inert here."""
    default = _report(tmp_path, LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE)
    assert _STATUS not in _bytes(default)

    with reproducible_rendering():
        rendered = _bytes(_report(tmp_path, LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE))

    assert rendered == json.dumps(_as_the_mode_records(default), indent=2) + "\n"
    assert rendered != _bytes(default)


def test_the_mode_ends_with_its_scope(tmp_path, runset):
    """A grading after the scope renders the default way again."""
    envelope = _unavailable(
        _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset),
        tmp_path,
        "absent",
    )
    with reproducible_rendering():
        _lvs_items(tmp_path, envelope)

    citations = _lvs_citations(_lvs_items(tmp_path, envelope))

    assert [citation[_STATUS] for citation in citations] == ["unverifiable"] * 2


def test_check_reproduces_a_committed_record_on_a_host_without_the_runset(
    tmp_path, runset, capsys
):
    """The reported defect, end to end: a record committed where the pinned
    runset is installed re-graded as drifted in PDK-free CI. Committed and
    verified under ``--reproducible`` it matches; either side without the
    flag drifts, naming the field."""
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    parts = _power_delivery_evidence(tmp_path, lvs_envelope=envelope)
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(evidence={"4": parts[1], "11": parts})
    )
    committed = tmp_path / "signoff.json"
    argv = ["signoff", "--manifest", manifest_path, "--format", "json"]

    assert main([*argv, "--reproducible", "-o", str(committed)]) == 3
    capsys.readouterr()
    assert _statuses(json.loads(committed.read_text())) == ("not_recorded",) * 2
    with reproducible_rendering():
        assert committed.read_text() == _bytes(_report(tmp_path, envelope))

    runset.unlink()

    assert main([*argv, "--check", str(committed), "--reproducible"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    assert main([*argv, "--check", str(committed)]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "drifted"
    assert [entry["field"] for entry in payload["drift"]] == [
        "items.3.citation.runset_rehash_status",
        "items.10.citation.parts.1.runset_rehash_status",
    ]


def test_check_of_a_default_record_drifts_on_a_host_without_the_runset(
    tmp_path, runset, capsys
):
    """``--check`` leaves ``deck_drift`` out but compares
    ``runset_rehash_status``: a record rendered without the flag where the
    runset is readable does not verify where it is missing."""
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    parts = _power_delivery_evidence(tmp_path, lvs_envelope=envelope)
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(evidence={"4": parts[1], "11": parts})
    )
    committed = tmp_path / "signoff.json"
    argv = ["signoff", "--manifest", manifest_path, "--format", "json"]

    assert main([*argv, "-o", str(committed)]) == 3
    capsys.readouterr()
    assert main([*argv, "--check", str(committed)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    runset.unlink()

    assert main([*argv, "--check", str(committed)]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "drifted"
    assert [entry["field"] for entry in payload["drift"]] == [
        "items.3.citation.runset_rehash_status",
        "items.10.citation.parts.1.runset_rehash_status",
    ]


def test_a_fleet_roll_up_accepts_the_flag(tmp_path, runset, capsys):
    """``--fleet`` takes the flag; its reduced item views carry no runset
    citation, so the roll-up renders as it does without it."""
    envelope = _runset_envelope(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, runset)
    parts = _power_delivery_evidence(tmp_path, lvs_envelope=envelope)
    fleet_path = _write(
        tmp_path,
        "fleet.json",
        {"blocks": [_manifest(block="b", evidence={"4": parts[1], "11": parts})]},
    )
    argv = ["signoff", "--fleet", fleet_path, "--format", "json"]

    assert main(argv) == 3
    default = json.loads(capsys.readouterr().out)
    assert main([*argv, "--reproducible"]) == 3
    assert json.loads(capsys.readouterr().out) == default
    assert _STATUS not in json.dumps(default)


@pytest.mark.parametrize(
    ("argv", "exit_code", "message"),
    [
        (
            ["signoff", "lvs.json", "--reproducible"],
            1,
            "--reproducible only applies to --manifest/--fleet",
        ),
        (
            ["signoff", "--describe-grader", "--reproducible"],
            1,
            "--reproducible only applies to --manifest/--fleet",
        ),
        (
            ["signoff", "--attest", "9", "--inventory", "i.json", "--reproducible"],
            1,
            "--reproducible only applies to --manifest/--fleet",
        ),
        (
            ["signoff", "--record-run", "--reproducible", "--", "true"],
            1,
            "--reproducible only applies to --manifest/--fleet",
        ),
        (
            ["signoff", "--repin", "--manifest", "m.json", "--reproducible"],
            2,
            "--repin cannot be combined with --reproducible",
        ),
        (
            ["signoff", "--diff-reports", "a.json", "b.json", "--reproducible"],
            1,
            "--diff-reports cannot be combined with --reproducible",
        ),
    ],
)
def test_the_flag_is_refused_by_every_mode_that_grades_no_citation(
    capsys, argv, exit_code, message
):
    """A flag that would change nothing is refused, never ignored."""
    assert main([argv[0], "--format", "json", *argv[1:]]) == exit_code
    assert message in json.loads(capsys.readouterr().err)["error"]["message"]
