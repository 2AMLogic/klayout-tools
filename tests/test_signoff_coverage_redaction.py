"""Issue #11001: the manifest's opt-in ``redact_coverage_names`` -- T1 item
3's coverage disclosure in a form a project with a confidential deck can
commit (operator ruling, 2026-12-24).

The ``require_coverage_disclosure`` ratchet (``test_signoff_coverage_disclosure.
py``) grades a claim that enumerates its gaps by name. Under redaction the
declaration states a count and a salted digest per field instead, the report
carries no deck name on any path, and a missing salt never grades ``met``.
Every name here is made up.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import (
    build_tier_report,
)
from klayout_tools.signoff_coverage_ratchet import (
    COVERAGE_SALT_ENV,
    COVERAGE_SALT_MIN_CHARS,
    coverage_salt,
)
from klayout_tools.signoff_coverage_redaction import (
    field_digest,
    redacted_field,
)
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    DRC_CLEAN_NO_COVERAGE_ENVELOPE,
    DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    DRC_VIOLATIONS_ENVELOPE,
)
from test_signoff_coverage_disclosure import _GAPS
from test_signoff_foundry_cell_exception import RULES as EXCEPTION_RULES
from test_signoff_full_coverage_disclosure import (
    _APPROXIMATED,
    _UNMODELED,
    DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE,
)
from test_signoff_waiver_disclosure import DRC_WAIVED_CLEAN_ENVELOPE

SALT = "unit-test-salt-0123456789abcdef"
_REDACT = {"redact_coverage_names": True}
_FULL = {**_REDACT, "require_full_coverage_disclosure": True}

#: Every deck name the fixtures carry: a `klt signoff` report graded under
#: redaction must contain none of them, in JSON or in text.
_NAMES = (
    *_GAPS["layers_in_stream_without_rules"],
    *_GAPS["rules_skipped"],
    *_GAPS["deck_scope"],
    *_UNMODELED,
    *(rule["rule"] for rule in _APPROXIMATED),
    *DRC_WAIVED_CLEAN_ENVELOPE["waived_rule_counts"],
    *EXCEPTION_RULES,
)


@pytest.fixture(autouse=True)
def _no_salt_in_the_environment(monkeypatch):
    monkeypatch.delenv(COVERAGE_SALT_ENV, raising=False)


@pytest.fixture
def salt(monkeypatch):
    monkeypatch.setenv(COVERAGE_SALT_ENV, SALT)
    return SALT


def _write(tmp_path, name, payload) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def _manifest(**overrides) -> dict:
    return {"block": "demo-block", "kind": "analog", "evidence": {}, **overrides}


def _item3(evidence, **overrides) -> dict:
    manifest = _manifest(evidence={"3": evidence}, **overrides)
    return next(i for i in build_tier_report(manifest)["items"] if i["id"] == 3)


def _digest(salt: str, field: str, entries) -> dict:
    return redacted_field(salt, field, entries)


def _declared(salt: str, **fields) -> dict:
    return {name: _digest(salt, name, entries) for name, entries in fields.items()}


def _gaps(salt: str) -> dict:
    return _declared(salt, **_GAPS)


def _assert_no_names(payload) -> None:
    """AC: no deck name reaches the report -- not in a citation, a
    refusal, an echo or a fleet row."""
    dumped = json.dumps(payload)
    leaked = [name for name in _NAMES if name in dumped]
    assert leaked == []


def _text(argv, capsys) -> str:
    """Run ``argv`` and return stdout, whatever exit code: a fleet that is
    not all at T1 exits non-zero and still prints its roll-up."""
    main(argv)
    return capsys.readouterr().out


# --------------------------------------------------------------------------- #
# The key, and what it leaves alone
# --------------------------------------------------------------------------- #


def test_absent_false_or_null_renders_byte_identically(tmp_path):
    """AC: with the key absent, ``false`` or ``null`` the report is what it
    always was -- and a redacted-shaped declaration is not even read."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    evidence = {"3": drc}

    absent = build_tier_report(_manifest(evidence=evidence))
    for value in (False, None):
        assert (
            build_tier_report(_manifest(evidence=evidence, redact_coverage_names=value))
            == absent
        )
    assert next(i for i in absent["items"] if i["id"] == 3)["status"] == "met"
    assert next(i for i in absent["items"] if i["id"] == 3)["citation"]["coverage"] == (
        _GAPS
    )


def test_a_salt_in_the_environment_changes_nothing_without_the_key(
    tmp_path, monkeypatch, salt
):
    """The salt is read only when the key is on: with it off, a set salt --
    and even the plain ratchet -- grade and render exactly as before."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    plain = {name: list(entries) for name, entries in _GAPS.items()}
    evidence = {"3": {"file": drc, "coverage_disclosed": plain}}

    without = build_tier_report(
        _manifest(evidence=evidence, require_coverage_disclosure=True)
    )
    monkeypatch.delenv(COVERAGE_SALT_ENV)
    assert without == build_tier_report(
        _manifest(evidence=evidence, require_coverage_disclosure=True)
    )


def test_redaction_implies_the_ratchet(tmp_path, salt):
    """A declaration that cannot be compared is not a disclosure: under
    redaction alone an undeclared gap is refused, as under
    ``require_coverage_disclosure``."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    item = _item3(drc, **_REDACT)

    assert item["status"] == "unmet"
    assert item["reason"] == "coverage_undisclosed"
    assert set(item["detail"]["coverage_undisclosed"]) == {
        "redacted",
        *_GAPS,
    }


@pytest.mark.parametrize("value", ["true", 1, 0, {}, []])
def test_non_boolean_key_is_item_3_invalid_evidence_and_still_redacts(
    tmp_path, value, salt
):
    """AC: a mistyped key degrades item 3 alone, and -- because it may be a
    mistyped opt-in -- keeps every name out of the report all the same."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    violations = _write(tmp_path, "bad.json", DRC_VIOLATIONS_ENVELOPE)
    evidence = {"3": [{"file": drc}, {"file": violations}]}

    report = build_tier_report(
        _manifest(evidence=evidence, redact_coverage_names=value)
    )

    item = next(i for i in report["items"] if i["id"] == 3)
    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"
    assert item["detail"]["problem"] == "'redact_coverage_names' must be a boolean"
    _assert_no_names(report)
    # Item 3 alone: every other item grades exactly as with the key absent.
    baseline = build_tier_report(_manifest(evidence=evidence))
    assert [i for i in report["items"] if i["id"] != 3] == [
        i for i in baseline["items"] if i["id"] != 3
    ]


def test_a_malformed_redaction_key_is_named_after_the_two_ratchet_keys(tmp_path, salt):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    item = _item3(drc, require_coverage_disclosure="yes", redact_coverage_names=1)

    assert (
        item["detail"]["problem"] == "'require_coverage_disclosure' must be a boolean"
    )
    item = _item3(drc, redact_coverage_names="yes")
    assert item["detail"]["problem"] == "'redact_coverage_names' must be a boolean"


# --------------------------------------------------------------------------- #
# The digest
# --------------------------------------------------------------------------- #


def test_digest_is_salted_order_independent_and_deduplicated():
    """AC: the digest of a field depends on its comparison keys as a set,
    and on the salt -- never on the report's order or repetition."""
    keys = ["met5.5", "met5.4"]
    assert field_digest(SALT, "rules_skipped", keys) == field_digest(
        SALT, "rules_skipped", ["met5.4", "met5.5", "met5.4"]
    )
    assert field_digest(SALT, "rules_skipped", keys) != field_digest(
        "another-salt-0123456789", "rules_skipped", keys
    )
    # Domain-separated by field name and by part: no concatenation of a
    # salt, a field and a list equals another.
    assert field_digest(SALT, "rules_skipped", keys) != field_digest(
        SALT, "deck_scope", keys
    )
    assert field_digest("ab", "c", []) != field_digest("a", "bc", [])
    assert field_digest(SALT, "rules_skipped", keys) != field_digest(
        SALT, "rules_skipped", ["met5.4"]
    )
    assert len(field_digest(SALT, "rules_skipped", [])) == 64
    approximated = _digest(SALT, "approximated_rules", _APPROXIMATED)
    assert approximated["count"] == 2  # by rule id, two classes count once
    assert approximated == _digest(
        SALT,
        "approximated_rules",
        ["comp.tap_distance.nwell.lv.1", "comp.tap_distance.psub.lv.1"],
    )


@pytest.mark.parametrize(
    "value, usable",
    [
        (SALT, True),
        (f"  {SALT}\n", True),
        ("x" * COVERAGE_SALT_MIN_CHARS, True),
        ("x" * (COVERAGE_SALT_MIN_CHARS - 1), False),
        ("", False),
        ("   ", False),
        (None, False),
    ],
)
def test_the_salt_is_read_from_the_environment_and_must_be_long(value, usable):
    assert (coverage_salt({COVERAGE_SALT_ENV: value}) is not None) is usable
    assert coverage_salt({}) is None


# --------------------------------------------------------------------------- #
# Grading
# --------------------------------------------------------------------------- #


def test_matching_declaration_is_met_and_marked_redacted(tmp_path, salt):
    """AC: a matching count and digest is graded as the ruling says, and the
    citation says its disclosure is redacted."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    item = _item3({"file": drc, "coverage_disclosed": _gaps(salt)}, **_REDACT)

    assert item["status"] == "met"
    assert item["reason"] is None
    assert "detail" not in item
    coverage = item["citation"]["coverage"]
    assert coverage == {"redacted": True, **_gaps(salt)}
    assert coverage["rules_skipped"]["count"] == 2
    _assert_no_names(item)


def test_all_five_fields_are_redacted_under_the_full_ratchet(tmp_path, salt):
    """AC: the documented form covers the two fields only
    ``require_full_coverage_disclosure`` compares."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    approximated = [entry["rule"] for entry in _APPROXIMATED]
    declared = _declared(
        salt,
        **_GAPS,
        unmodeled_rules=_UNMODELED,
        approximated_rules=approximated,
    )

    item = _item3({"file": drc, "coverage_disclosed": declared}, **_FULL)

    assert item["status"] == "met"
    assert set(item["citation"]["coverage"]) == {
        "redacted",
        *_GAPS,
        "unmodeled_rules",
        "approximated_rules",
    }
    assert item["citation"]["coverage"]["unmodeled_rules"] == _digest(
        salt, "unmodeled_rules", _UNMODELED
    )
    # Under the three-field ratchet the two are not compared: a declaration
    # naming them is malformed, as under ``require_coverage_disclosure``.
    three_only = _item3({"file": drc, "coverage_disclosed": declared}, **_REDACT)
    assert three_only["reason"] == "invalid_evidence"
    assert "approximated_rules" not in three_only["detail"]["problem"]


def test_empty_fields_are_declared_as_count_zero(tmp_path, salt):
    """AC: empty lists. Nothing to disclose is a count of zero and the
    digest of the empty list -- and an absent field is that declaration."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    empty = _declared(salt, **{name: [] for name in _GAPS})

    declared = _item3({"file": drc, "coverage_disclosed": empty}, **_REDACT)
    absent = _item3(drc, **_REDACT)

    for item in (declared, absent):
        assert item["status"] == "met"
        assert item["citation"]["coverage"] == {
            "redacted": True,
            **_declared(salt, **{name: [] for name in _GAPS}),
        }
    assert all(pair["count"] == 0 for pair in empty.values())


def test_wrong_count_with_the_right_digest_is_refused(tmp_path, salt):
    """AC: the count is compared too, so a digest cannot be replayed over a
    different number of entries."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    claimed = {
        **_gaps(salt),
        "rules_skipped": {**_gaps(salt)["rules_skipped"], "count": 3},
    }

    item = _item3({"file": drc, "coverage_disclosed": claimed}, **_REDACT)

    assert item["status"] == "unmet"
    assert item["reason"] == "coverage_undisclosed"
    assert item["citation"] is None
    assert item["detail"]["coverage_undisclosed"] == {
        "redacted": True,
        "rules_skipped": {
            "reported": _gaps(salt)["rules_skipped"],
            "claimed": claimed["rules_skipped"],
        },
    }
    assert item["detail"]["cited_evidence"]["coverage"]["redacted"] is True
    _assert_no_names(item)


def test_a_drifted_declaration_names_the_field_not_the_entry(tmp_path, salt):
    """Set equality, like the plain form: a claim naming a gap the deck no
    longer has is refused on that field alone."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    drifted = _gaps(salt)
    drifted["deck_scope"] = _digest(salt, "deck_scope", ["5.x", "6.x", "7.x"])

    item = _item3({"file": drc, "coverage_disclosed": drifted}, **_REDACT)

    assert item["reason"] == "coverage_undisclosed"
    assert set(item["detail"]["coverage_undisclosed"]) == {"redacted", "deck_scope"}
    _assert_no_names(item)


def test_no_coverage_block_is_refused_as_redacted(tmp_path, salt):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_NO_COVERAGE_ENVELOPE)

    item = _item3({"file": drc, "coverage_disclosed": _gaps(salt)}, **_REDACT)

    assert item["reason"] == "coverage_undisclosed"
    assert item["detail"]["coverage_undisclosed"] == {
        "redacted": True,
        "reason": "no_coverage_block",
    }
    assert "coverage" not in item["detail"]["cited_evidence"]


@pytest.mark.parametrize(
    "declared",
    [
        # The plain form written under redaction: the names it carries must
        # be refused, never echoed.
        {name: list(entries) for name, entries in _GAPS.items()},
        ["70/20"],
        "70/20",
        {"rules_skipped": ["met5.4"]},
        {"rules_skipped": {"count": 1, "sha256": "met5.4"}},
        {"rules_skipped": {"count": 1, "sha256": "ZZ" * 32}},
        {"rules_skipped": {"count": 1, "sha256": "a" * 63}},
        {"rules_skipped": {"count": -1, "sha256": "a" * 64}},
        {"rules_skipped": {"count": True, "sha256": "a" * 64}},
        {"rules_skipped": {"count": 1.0, "sha256": "a" * 64}},
        {"rules_skipped": {"count": 1}},
        {"rules_skipped": {"sha256": "a" * 64}},
        {"rules_skipped": {"count": 1, "sha256": "a" * 64, "names": []}},
        {"unknown_field": {"count": 0, "sha256": "a" * 64}},
    ],
)
def test_malformed_declaration_is_invalid_evidence_and_echoes_nothing(
    tmp_path, declared, salt
):
    """AC: whatever shape a declaration has other than the redacted one,
    item 3 is ``invalid_evidence`` and the report carries none of it."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    report = build_tier_report(
        _manifest(
            evidence={"3": {"file": drc, "coverage_disclosed": declared}}, **_REDACT
        )
    )
    item = next(i for i in report["items"] if i["id"] == 3)

    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"
    assert item["detail"]["problem"] == (
        "'coverage_disclosed' must be an object whose keys are "
        "layers_in_stream_without_rules, rules_skipped or deck_scope and "
        "whose values are {count, sha256} objects"
    )
    _assert_no_names(report)


def test_malformed_declaration_is_refused_before_the_met_gate(tmp_path, salt):
    """An opt-in requirement never fails open: a failing envelope with a
    malformed declaration reports the declaration, not only the failure."""
    drc = _write(tmp_path, "drc.json", DRC_VIOLATIONS_ENVELOPE)

    item = _item3({"file": drc, "coverage_disclosed": ["met5.4"]}, **_REDACT)

    assert item["reason"] == "invalid_evidence"
    _assert_no_names(item)


def test_a_report_field_that_is_not_a_list_is_refused_as_redacted(tmp_path, salt):
    """The #10243 gate, marked redacted: evidence that cannot be read as
    written is never shown disclosed, whatever the declaration says."""
    envelope = {
        **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
        "coverage": {
            **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE["coverage"],
            "rules_skipped": "met5.4",
        },
    }
    drc = _write(tmp_path, "drc.json", envelope)

    item = _item3({"file": drc, "coverage_disclosed": _gaps(salt)}, **_REDACT)

    assert item["reason"] == "coverage_undisclosed"
    assert item["detail"]["coverage_undisclosed"] == {
        "redacted": True,
        "reason": "malformed_coverage_field",
        "fields": ["rules_skipped"],
    }
    _assert_no_names(item)


@pytest.mark.parametrize("salt_value", ["", "too-short", None])
def test_a_missing_salt_never_grades_met(tmp_path, monkeypatch, salt_value):
    """AC (ruling): the salt is required for grading. Without it even a
    declaration that would match is refused, and the echo it carries still
    states no name -- the counts, and no digest anyone could check."""
    if salt_value is not None:
        monkeypatch.setenv(COVERAGE_SALT_ENV, salt_value)
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    nothing = _item3(drc, **_REDACT)
    declared = _item3({"file": drc, "coverage_disclosed": _gaps(SALT)}, **_REDACT)

    for item in (nothing, declared):
        assert item["status"] == "unmet"
        assert item["reason"] == "coverage_undisclosed"
        assert item["detail"]["coverage_undisclosed"] == {
            "redacted": True,
            "reason": "salt_missing",
        }
        coverage = item["detail"]["cited_evidence"]["coverage"]
        assert coverage["rules_skipped"] == {"count": 2, "sha256": None}
        _assert_no_names(item)


def _expected_coverage(pairs: dict) -> str:
    """The text after ``coverage: `` for redacted ``pairs``: each field's
    count and the first twelve digits of its digest."""
    listed = ", ".join(
        f"{field}={pair['count']} (sha256 {pair['sha256'][:12]}…)"
        for field, pair in pairs.items()
    )
    return f"[redacted] {listed}"


def _assert_text_has_no_names(text: str) -> None:
    assert [name for name in _NAMES if name in text] == []
