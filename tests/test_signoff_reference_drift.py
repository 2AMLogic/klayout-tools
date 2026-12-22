"""An ``lvs`` citation's ``reference_drift`` (issue #9684).

``klt signoff --manifest`` re-hashed a cited ``lvs`` report's *layout*
(``input_verified``, issue #2196) but never the **reference** netlist the
compare also ran against, which the envelope pins under
``environment.reference_sha256`` and ``klt lvs --check`` re-hashes. A
reference regenerated in the same checkout left item 4 ``met`` while ``--check``
exited ``3``. A drifted reference now refuses ``met`` (``stale_evidence``);
``current`` and ``unverifiable`` leave the grade alone.

The end-to-end cases cite a genuine ``klt lvs`` envelope (a ``layout.netlist``
request, so the pre-extracted shape) and hold it against ``check_lvs_report``,
so ``stale`` is shown to be that row ``DRIFTED`` rather than asserted from a
hand-built hash. Every grading case runs from a working directory other than
the report's, because the cited report -- not the grader's cwd -- is the
anchor. The ``--check`` record comparison for the new key is covered in
``test_signoff_reference_drift_check.py``.
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from klayout_tools.lvs import check_lvs_report, run_lvs
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_reference_drift import (
    disclosure,
    power_delivery_part_refusal,
    reference_drift_entry,
    refusal,
    with_entry,
)

_INVERTER = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""
#: The same circuit with one device resized -- what regenerating the reference
#: netlist from a changed schematic produces: other bytes, other hash.
_REGENERATED = _INVERTER.replace("W=1.0U", "W=2.0U")


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _committed_lvs(tmp_path, *, reference_text=_INVERTER, real_git=False):
    """A checkout holding a netlist pair and the genuine ``klt lvs`` report of
    comparing them, committed under ``evidence/``. Returns ``(report_path,
    reference_path)``; ``reference`` is the live generated-netlist path.

    The checkout is a bare ``.git`` marker by default, which the grader reads
    as no functioning index; ``real_git`` makes it a real repository, whose
    index then decides which files are gradable (issue #5857)."""
    repo = tmp_path / "repo"
    if real_git:
        repo.mkdir(parents=True)
        _git(repo, "init", "-q")
    else:
        (repo / ".git").mkdir(parents=True)
    layout = _write(repo / "netlists" / "layout.spice", _INVERTER)
    reference = _write(repo / "netlists" / "reference.spice", reference_text)
    request = {
        "layout": {"netlist": str(layout), "top": "inv"},
        "reference": {"netlist": str(reference), "top": "inv"},
    }
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
    path = _write(repo / "evidence" / "lvs_report.json", json.dumps(report))
    return path, reference


def _track(report_path, *names):
    """Stage ``names`` (checkout-relative) so the repository's index tracks them."""
    _git(report_path.parent.parent, "add", *names)


def _item_4(report_path):
    result = build_tier_report(
        {"block": "demo", "kind": "analog", "evidence": {"4": str(report_path)}}
    )
    return next(item for item in result["items"] if item["id"] == 4)


@pytest.fixture
def elsewhere(tmp_path, monkeypatch):
    """Grade from a directory that is neither the report's nor the checkout's."""
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    return other


def test_a_current_reference_grades_met_and_discloses_current(tmp_path, elsewhere):
    report_path, reference = _committed_lvs(tmp_path)
    recorded = json.loads(report_path.read_text())["environment"]["reference_sha256"]

    item = _item_4(report_path)

    assert item["status"] == "met"
    assert item["citation"]["input_verified"] is True
    assert item["citation"]["reference_drift"] == {
        "state": "current",
        "reference": "netlists/reference.spice",
        "cited_reference_sha256": recorded,
        "current_reference_sha256": recorded,
    }


def test_a_regenerated_reference_refuses_met_and_agrees_with_lvs_check(
    tmp_path, elsewhere, monkeypatch
):
    """The issue's reproduction: layout untouched, reference regenerated in
    the same checkout. ``input_verified`` re-hashes only the layout, so it is
    still true -- and the item is still not ``met``."""
    report_path, reference = _committed_lvs(tmp_path)
    recorded = json.loads(report_path.read_text())["environment"]["reference_sha256"]
    reference.write_text(_REGENERATED)

    item = _item_4(report_path)

    assert item["status"] == "unmet"
    assert item["reason"] == "stale_evidence"
    assert item["citation"] is None
    drift = item["detail"]["reference_drift"]
    assert drift["state"] == "stale"
    assert drift["reference"] == "netlists/reference.spice"
    assert drift["cited_reference_sha256"] == recorded
    assert drift["current_reference_sha256"] not in (None, recorded)
    assert "klt lvs --check" in item["detail"]["hint"]
    assert item["detail"]["artifact_binding"]["members"] == [
        {
            "path": "netlists/reference.spice",
            "content_hash": recorded,
            "status": "stale",
            "reason": "reference_drifted",
        }
    ]

    # `klt lvs --check`, run from the report's own directory, agrees: the same
    # row, DRIFTED, with the same two hashes.
    monkeypatch.chdir(report_path.parent)
    checked = check_lvs_report(str(report_path))
    row = next(
        c for c in checked["checks"] if c["field"] == "environment.reference_sha256"
    )
    assert checked["status"] == "drifted"
    assert row["match"] is False
    assert (row["expected"], row["actual"]) == (
        drift["cited_reference_sha256"],
        drift["current_reference_sha256"],
    )
    layout_row = next(
        c for c in checked["checks"] if c["field"] == "environment.layout_sha256"
    )
    assert layout_row["match"] is True


def test_an_untracked_reference_is_unverifiable_a_tracked_one_is_graded(
    tmp_path, elsewhere
):
    """The grading basis is the git index, not the working tree (issue #5857):
    a regenerated reference the index does not track is not gradable evidence
    -- it would read differently in a fresh clone -- so it is ``unverifiable``
    and the grade stands. Once tracked, the same drift refuses ``met``."""
    report_path, reference = _committed_lvs(tmp_path, real_git=True)
    _track(report_path, "netlists/layout.spice", "evidence/lvs_report.json")
    reference.write_text(_REGENERATED)

    untracked = _item_4(report_path)
    assert untracked["status"] == "met"
    assert untracked["citation"]["reference_drift"]["state"] == "unverifiable"

    _track(report_path, "netlists/reference.spice")
    tracked = _item_4(report_path)
    assert tracked["status"] == "unmet"
    assert tracked["reason"] == "stale_evidence"
    assert tracked["detail"]["reference_drift"]["state"] == "stale"


def test_text_report_names_the_reference_drift(tmp_path, elsewhere, capsys):
    from klayout_tools.cli import main

    report_path, reference = _committed_lvs(tmp_path)
    reference.write_text(_REGENERATED)
    manifest = _write(
        tmp_path / "manifest.json",
        json.dumps(
            {"block": "demo", "kind": "analog", "evidence": {"4": str(report_path)}}
        ),
    )

    main(["signoff", "--manifest", str(manifest)])
    out = capsys.readouterr().out

    assert "reason: stale_evidence" in out
    assert "member netlists/reference.spice: stale (reference_drifted)" in out


def test_an_unchanged_reference_is_not_reported_in_text(tmp_path, elsewhere, capsys):
    from klayout_tools.cli import main

    report_path, _ = _committed_lvs(tmp_path)
    manifest = _write(
        tmp_path / "manifest.json",
        json.dumps(
            {"block": "demo", "kind": "analog", "evidence": {"4": str(report_path)}}
        ),
    )

    main(["signoff", "--manifest", str(manifest)])

    assert "reference_drift" not in capsys.readouterr().out


def test_the_layout_and_the_reference_are_verified_against_their_own_pins(
    tmp_path, elsewhere
):
    """Moved from ``test_signoff.py`` and updated. ``provenance.input`` pins the
    *layout* side of an LVS compare (issue #1969) and ``input_verified``
    re-hashes it only -- re-hashing the reference against that hash would
    report a mismatch that is not one. The reference is held to its *own* pin,
    ``environment.reference_sha256``: it still grades ``met`` when its bytes
    differ from the layout's and match that pin."""
    from test_signoff import LVS_MATCH_ENVELOPE, _hash_of

    layout_path = _write(tmp_path / "design.spice", "* extracted layout netlist\n")
    reference_path = _write(
        tmp_path / "golden.spice", "* an entirely different schematic netlist\n"
    )
    envelope = {
        **LVS_MATCH_ENVELOPE,
        "environment": {
            **LVS_MATCH_ENVELOPE["environment"],
            "reference_sha256": _digest(reference_path.read_text()),
        },
        "provenance": {
            **LVS_MATCH_ENVELOPE["provenance"],
            "input": {"content_hash": _hash_of(layout_path), "role": "netlist"},
        },
    }
    lvs_path = _write(tmp_path / "lvs.json", json.dumps(envelope))

    item = _item_4(lvs_path)

    assert item["status"] == "met"
    assert item["citation"]["input_verified"] is True
    assert item["citation"]["reference_drift"]["state"] == "current"


def _lvs_envelope(*, reference, reference_sha256, layout_sha256="abc"):
    """A hand-built passing ``klt lvs`` envelope -- the shapes a real run does
    not produce (a bare-string ``reference``, no recorded hash, ``external``)."""
    environment = {"engine": "klayout", "layout_sha256": layout_sha256}
    if reference_sha256 is not None:
        environment["reference_sha256"] = reference_sha256
    return {
        "schema_version": 1,
        "engine": "klayout",
        "layout": "design.spice",
        "reference": reference,
        "top": "INV",
        "parameter_tolerance": None,
        "status": "match",
        "mismatch_count": 0,
        "category_counts": {},
        "counts": {
            "nets": {"layout": 2, "reference": 2, "matched": 2},
            "devices": {"layout": 2, "reference": 2, "matched": 2},
            "pins": {"layout": 2, "reference": 2, "matched": 2},
        },
        "device_classes": ["nfet", "pfet"],
        "environment": environment,
        "mismatches": [],
        "provenance": {
            "klt_version": "0.8.0",
            "klayout_version": "0.30.10",
            "pdk": None,
            "deck": None,
            "input": {"content_hash": "sha256:layoutA"},
        },
    }


def _digest(text):
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()


def _entry_for(tmp_path, envelope, *, name="lvs.json"):
    evidence = _write(tmp_path / "evidence" / name, json.dumps(envelope))
    return reference_drift_entry("lvs", envelope, {}, str(evidence))


def test_a_bare_relative_reference_resolves_from_the_report_not_the_cwd(
    tmp_path, elsewhere
):
    """An older report echoes ``reference`` bare, as the request file wrote it
    -- relative to the report's directory, not to wherever grading runs."""
    _write(tmp_path / "evidence" / "golden.spice", _INVERTER)
    envelope = _lvs_envelope(
        reference="golden.spice", reference_sha256=_digest(_INVERTER)
    )

    assert _entry_for(tmp_path, envelope)["state"] == "current"

    _write(tmp_path / "evidence" / "golden.spice", _REGENERATED)
    stale = _entry_for(tmp_path, envelope)
    assert stale["state"] == "stale"
    assert stale["current_reference_sha256"] == _digest(_REGENERATED)


def test_a_candidate_that_matches_wins_over_one_that_does_not(tmp_path, monkeypatch):
    """The layout side's rule, kept: a same-named file at another candidate
    location must not turn a fresh citation stale."""
    _write(tmp_path / "evidence" / "golden.spice", _INVERTER)
    cwd = tmp_path / "cwd"
    _write(cwd / "golden.spice", _REGENERATED)
    monkeypatch.chdir(cwd)
    envelope = _lvs_envelope(
        reference="golden.spice", reference_sha256=_digest(_INVERTER)
    )

    assert _entry_for(tmp_path, envelope)["state"] == "current"


@pytest.mark.parametrize(
    ("reference", "recorded", "present"),
    [
        pytest.param("golden.spice", None, True, id="no-recorded-hash"),
        pytest.param("golden.spice", "", True, id="empty-recorded-hash"),
        pytest.param("missing.spice", "ab" * 32, False, id="reference-not-found"),
        pytest.param(
            {"path": None, "scope": "external"}, "ab" * 32, False, id="external-scope"
        ),
        pytest.param(None, "ab" * 32, False, id="no-reference-echo"),
        pytest.param(["golden.spice"], "ab" * 32, True, id="malformed-reference"),
        pytest.param("artifact:golden", "ab" * 32, True, id="unavailable-artifact"),
    ],
)
def test_nothing_to_compare_is_unverifiable_and_grades_as_before(
    tmp_path, elsewhere, reference, recorded, present
):
    if present:
        _write(tmp_path / "evidence" / "golden.spice", _INVERTER)
    envelope = _lvs_envelope(reference=reference, reference_sha256=recorded)

    entry = _entry_for(tmp_path, envelope)
    assert entry["state"] == "unverifiable"
    assert entry["current_reference_sha256"] is None
    assert entry["cited_reference_sha256"] == (recorded or None)

    result = build_tier_report(
        {
            "block": "demo",
            "kind": "analog",
            "evidence": {"4": str(tmp_path / "evidence" / "lvs.json")},
        }
    )
    item = next(item for item in result["items"] if item["id"] == 4)
    assert item["status"] == "met"
    assert item["citation"]["reference_drift"]["state"] == "unverifiable"


def test_an_unreadable_reference_is_unverifiable_not_an_error(tmp_path, elsewhere):
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    golden = _write(tmp_path / "evidence" / "golden.spice", _INVERTER)
    golden.chmod(0)
    try:
        envelope = _lvs_envelope(reference="golden.spice", reference_sha256="ab" * 32)
        assert _entry_for(tmp_path, envelope)["state"] == "unverifiable"
    finally:
        golden.chmod(0o644)


def test_only_an_lvs_citation_carries_it():
    envelope = _lvs_envelope(reference="golden.spice", reference_sha256="ab" * 32)
    resolution = {"kind": "drc", "envelope": envelope, "spec": {}}

    assert reference_drift_entry("drc", envelope, {}, None) is None
    assert with_entry(resolution)["reference_drift"] is None
    assert disclosure(with_entry(resolution)) == {}
    assert disclosure({}) == {}
    assert refusal(with_entry(resolution), {}) is None
    assert refusal({}, {}) is None


def test_only_a_stale_entry_refuses():
    def resolution(state):
        return {
            # Item 11's ``lvs`` part gets the layout check too (#10212), so
            # the stand-in names the kind that check reads.
            "kind": "lvs",
            "envelope": {},
            "reference_drift": {
                "state": state,
                "reference": "golden.spice",
                "cited_reference_sha256": "aa",
                "current_reference_sha256": "bb",
            },
        }

    for state in ("current", "unverifiable"):
        detail = {}
        assert refusal(resolution(state), detail) is None
        assert detail == {}
        assert power_delivery_part_refusal({"lvs": resolution(state)}, dict) is None

    detail = {}
    assert refusal(resolution("stale"), detail) == "stale_evidence"
    assert detail["reference_drift"]["state"] == "stale"
    assert detail["artifact_binding"]["members"][0]["status"] == "stale"
    # No detail to fill is not an error: the reason alone still refuses.
    assert refusal(resolution("stale"), None) == "stale_evidence"
    reason, part_detail = power_delivery_part_refusal(
        {"lvs": resolution("stale")}, dict
    )
    assert (reason, part_detail) == ("stale_evidence", detail)


def test_a_failing_lvs_keeps_its_own_reason_over_the_drift(tmp_path, elsewhere):
    """The refusal gates a verdict that would otherwise be ``met`` -- a report
    that did not pass is still ``check_failed``, with the drift disclosed in
    the cited evidence it echoes."""
    _write(tmp_path / "evidence" / "golden.spice", _REGENERATED)
    envelope = _lvs_envelope(
        reference="golden.spice", reference_sha256=_digest(_INVERTER)
    )
    envelope.update(status="mismatch", mismatch_count=1)
    _write(tmp_path / "evidence" / "lvs.json", json.dumps(envelope))

    result = build_tier_report(
        {
            "block": "demo",
            "kind": "analog",
            "evidence": {"4": str(tmp_path / "evidence" / "lvs.json")},
        }
    )
    item = next(item for item in result["items"] if item["id"] == 4)

    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    assert item["detail"]["cited_evidence"]["reference_drift"]["state"] == "stale"


def _report_11(tmp_path, golden_text):
    """The tier report grading item 11 on a passing ``erc`` + ``lvs`` pair
    whose ``lvs`` part pinned the reference it compared against
    (``_INVERTER``), with ``golden`` now holding ``golden_text``."""
    from test_signoff import (
        LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
        _power_delivery_evidence,
    )

    envelope = json.loads(json.dumps(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE))
    envelope["environment"]["reference_sha256"] = _digest(_INVERTER)
    _write(tmp_path / "golden.spice", golden_text)
    evidence = _power_delivery_evidence(tmp_path, lvs_envelope=envelope)
    return build_tier_report(
        {"block": "demo", "kind": "analog", "evidence": {"11": evidence}}
    )


def _item_11(tmp_path, golden_text):
    report = _report_11(tmp_path, golden_text)
    return next(item for item in report["items"] if item["id"] == 11)


def test_item_11_discloses_a_current_reference_on_its_lvs_part(tmp_path, elsewhere):
    item = _item_11(tmp_path, _INVERTER)

    assert item["status"] == "met"
    lvs_part = next(p for p in item["citation"]["parts"] if p["kind"] == "lvs")
    assert lvs_part["reference_drift"]["state"] == "current"


def test_item_11_refuses_an_lvs_part_whose_reference_drifted(tmp_path, elsewhere):
    """Item 11 cites the same ``lvs`` report item 4 grades; a reference-side
    regeneration voids the verdict there too."""
    item = _item_11(tmp_path, _REGENERATED)

    assert item["status"] == "unmet"
    assert item["reason"] == "stale_evidence"
    assert item["detail"]["reference_drift"]["state"] == "stale"
