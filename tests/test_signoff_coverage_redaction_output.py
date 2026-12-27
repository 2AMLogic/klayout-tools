"""Issue #11001, the output half: under ``redact_coverage_names`` no deck
name reaches a `klt signoff` report or its text, on any path -- a failing
report's echo, a waiver run, a foundry-cell exception, a cross-check
citation, a per-cell list, the fleet roll-up -- and the private salt is
never printed. The grading half and the shared helpers are in
``test_signoff_coverage_redaction.py``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.coverage import build_check_coverage
from klayout_tools.signoff import (
    build_fleet_report,
    build_signoff,
    build_tier_report,
    check_tier_report,
)
from klayout_tools.signoff_coverage_ratchet import COVERAGE_SALT_ENV
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    DRC_VIOLATIONS_ENVELOPE,
)
from test_signoff_coverage_disclosure import _GAPS
from test_signoff_coverage_redaction import (
    _REDACT,
    SALT,
    _assert_no_names,
    _assert_text_has_no_names,
    _declared,
    _digest,
    _expected_coverage,
    _gaps,
    _item3,
    _manifest,
    _no_salt_in_the_environment,  # noqa: F401  (pytest fixture)
    _text,
    _write,
    salt,  # noqa: F401  (pytest fixture)
)
from test_signoff_drc_crosscheck import _both_clean
from test_signoff_foundry_cell_exception import RULES as EXCEPTION_RULES
from test_signoff_foundry_cell_exception import _drc as _exception_drc
from test_signoff_foundry_cell_exception import _setup
from test_signoff_waiver_disclosure import DRC_WAIVED_CLEAN_ENVELOPE

pytestmark = pytest.mark.usefixtures("_no_salt_in_the_environment", "salt")

# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["true", 1, 0, {}, []])
def test_a_malformed_key_redacts_a_drc_report_cited_under_item_2(tmp_path, value):
    """A mistyped key refuses item 3 alone, but a DRC report may be cited
    under any item: item 2 still grades, and must not publish names."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    report = build_tier_report(
        _manifest(evidence={"2": drc}, redact_coverage_names=value)
    )

    item = next(i for i in report["items"] if i["id"] == 2)
    assert item["status"] == "met"
    assert item["citation"]["coverage"] == {"redacted": True, **_gaps(SALT)}
    _assert_no_names(report)


def test_the_salt_is_read_when_a_different_ratchet_key_is_malformed(tmp_path):
    """A redacting report states digests, not ``null``, whichever key is
    the mistyped one."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    report = build_tier_report(
        _manifest(evidence={"2": drc}, require_coverage_disclosure="true", **_REDACT)
    )

    item = next(i for i in report["items"] if i["id"] == 2)
    assert item["citation"]["coverage"] == {"redacted": True, **_gaps(SALT)}
    _assert_no_names(report)


@pytest.mark.parametrize(
    ("status", "graded"), [("clean", "met"), ("clean_partial", "unmet")]
)
def test_a_partial_run_states_how_much_was_skipped_not_which_rules(
    tmp_path, status, graded
):
    """A partial run's ``skipped`` records name rules, and a citation quotes
    them -- on a met item and on a refused one."""
    skipped = [
        {"id": rule, "reason": "not_selected"} for rule in _GAPS["rules_skipped"]
    ]
    envelope = {
        **DRC_CLEAN_ENVELOPE,
        "status": status,
        "coverage": {
            **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE["coverage"],
            **build_check_coverage(
                checked=["met1.1"], skipped=skipped, inapplicable=[]
            ),
        },
    }
    drc = _write(tmp_path, "drc.json", envelope)

    report = build_tier_report(_manifest(evidence={"2": drc}, **_REDACT))

    item = next(i for i in report["items"] if i["id"] == 2)
    assert item["status"] == graded
    cited = item["citation"] or item["detail"]["cited_evidence"]
    assert cited["coverage_qualification"] == {
        "redacted": True,
        "reason": "partial_coverage",
        "skipped_total": 2,
    }
    _assert_no_names(report)


def test_check_failed_echo_is_redacted(tmp_path):
    """AC: ``check_failed``. A failing report's ``detail.cited_evidence``
    is the citation a met item would have carried -- redacted here too."""
    envelope = {
        **DRC_VIOLATIONS_ENVELOPE,
        "coverage": DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE["coverage"],
        "waived_count": 1,
        "waived_rule_counts": DRC_WAIVED_CLEAN_ENVELOPE["waived_rule_counts"],
        "provenance": DRC_WAIVED_CLEAN_ENVELOPE["provenance"],
    }
    drc = _write(tmp_path, "drc.json", envelope)

    report = build_tier_report(_manifest(evidence={"3": drc}, **_REDACT))
    item = next(i for i in report["items"] if i["id"] == 3)

    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    cited = item["detail"]["cited_evidence"]
    assert cited["coverage"] == {"redacted": True, **_gaps(SALT)}
    assert cited["waived"]["redacted"] is True
    _assert_no_names(report)


def test_a_waiver_run_citation_states_counts_not_rule_ids(tmp_path):
    """AC: waived rule ids. The marker count and the pin stay; the per-rule
    map becomes how many rules it named."""
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)

    item = _item3({"file": drc, "coverage_disclosed": _gaps(SALT)}, **_REDACT)

    assert item["status"] == "met"
    assert item["citation"]["waived"] == {
        "redacted": True,
        "waived_count": 3,
        "waived_rule_count": 1,
        "waivers_content_hash": DRC_WAIVED_CLEAN_ENVELOPE["provenance"]["waivers"][
            "content_hash"
        ],
    }
    _assert_no_names(item)


def test_foundry_cell_exceptions_state_a_rule_count(tmp_path):
    """AC: excepted rule ids. The cell and its hashes stay; ``rules``
    becomes ``rule_count``, on a met item and on a lapsed one."""
    report_path, exception = _setup(tmp_path)
    report = {
        **_exception_drc(str(tmp_path / "block.gds"), EXCEPTION_RULES),
        "coverage": DRC_CLEAN_ENVELOPE["coverage"],
    }
    drc = _write(tmp_path, "block-drc.json", report)
    nothing = _declared(SALT, **{name: [] for name in _GAPS})

    met = _item3(
        {
            "file": drc,
            "coverage_disclosed": nothing,
            "foundry_cell_exceptions": [exception],
        },
        **_REDACT,
    )
    assert met["status"] == "met"
    assert met["citation"]["foundry_cell_exceptions"] == [
        {
            "cell": "PAD",
            "cell_hash": exception["cell_hash"],
            "bare_cell_report": exception["bare_cell_report"],
            "rule_count": len(EXCEPTION_RULES),
        }
    ]
    _assert_no_names(met)

    lapsed = _item3(
        {
            "file": drc,
            "coverage_disclosed": nothing,
            "foundry_cell_exceptions": [{**exception, "rules": {"met4.2": 9}}],
        },
        **_REDACT,
    )
    assert lapsed["status"] == "unmet"
    assert lapsed["detail"]["foundry_cell_exceptions"] == {
        "applied": False,
        "lapsed": ["bare_cell_counts_differ", "block_counts_differ"],
    }
    assert lapsed["detail"]["cited_evidence"]["coverage"]["redacted"] is True
    _assert_no_names(lapsed)


def test_a_crosscheck_citation_redacts_each_engine(tmp_path):
    """AC: cross-check. The merged block and each side's own coverage are
    redacted; the verdict is the top-level status, as before."""
    drc = _write(tmp_path, "crosscheck.json", _both_clean())
    declared = _declared(
        SALT,
        layers_in_stream_without_rules=["70/20"],
        rules_skipped=[],
        deck_scope=["5.x"],
    )

    item = _item3({"file": drc, "coverage_disclosed": declared}, **_REDACT)

    assert item["status"] == "met"
    engines = item["citation"]["drc_crosscheck"]["engines"]
    assert engines["curated"]["coverage"] == item["citation"]["coverage"]
    assert engines["native"]["coverage"]["layers_in_stream_without_rules"] == _digest(
        SALT, "layers_in_stream_without_rules", []
    )
    assert engines["native"]["coverage"]["deck_scope"] == _digest(
        SALT, "deck_scope", ["5.x"]
    )
    _assert_no_names(item)


def test_every_member_of_a_report_list_is_redacted(tmp_path):
    a = _write(tmp_path, "a.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    b = _write(tmp_path, "b.json", DRC_CLEAN_ENVELOPE)
    nothing = _declared(SALT, **{name: [] for name in _GAPS})

    item = _item3(
        [
            {"file": b, "coverage_disclosed": nothing},
            {"file": a, "coverage_disclosed": _gaps(SALT)},
        ],
        **_REDACT,
    )

    assert item["status"] == "met"
    assert [c["coverage"]["redacted"] for c in item["citations"]] == [True, True]
    assert item["citations"][0]["coverage"]["rules_skipped"]["count"] == 0
    _assert_no_names(item)

    refused = _item3(
        [{"file": b, "coverage_disclosed": nothing}, {"file": a}], **_REDACT
    )
    assert refused["reason"] == "coverage_undisclosed"
    assert refused["detail"]["failed_citations"] == [a]
    assert set(refused["detail"]["coverage_undisclosed"]) == {"redacted", *_GAPS}
    _assert_no_names(refused)


def test_fleet_rollup_carries_redacted_rows_and_their_text(tmp_path, capsys):
    """AC: ``--fleet``, JSON and text. A row prints only when a count is
    non-zero, as a plain row prints only when a list is non-empty."""
    gaps = _write(tmp_path, "gaps.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    clean = _write(tmp_path, "clean.json", DRC_CLEAN_ENVELOPE)
    nothing = _declared(SALT, **{name: [] for name in _GAPS})
    blocks = [
        _manifest(
            block="with-gaps",
            evidence={"3": {"file": gaps, "coverage_disclosed": _gaps(SALT)}},
            **_REDACT,
        ),
        _manifest(
            block="clean",
            evidence={"3": {"file": clean, "coverage_disclosed": nothing}},
            **_REDACT,
        ),
    ]
    fleet_path = _write(tmp_path, "fleet.json", {"blocks": blocks})

    result = build_fleet_report({"blocks": blocks})

    row, empty = (block["drc_coverage"][0] for block in result["blocks"])
    assert row == {"item": 3, "partition": None, "redacted": True, **_gaps(SALT)}
    assert empty["rules_skipped"] == {
        "count": 0,
        "sha256": _digest(SALT, "rules_skipped", [])["sha256"],
    }
    _assert_no_names(result)

    out = _text(["signoff", "--fleet", fleet_path, "--format", "json"], capsys)
    assert SALT not in out
    out = _text(["signoff", "--fleet", fleet_path, "--format", "text"], capsys)
    lines = [line.strip() for line in out.splitlines() if "coverage:" in line]
    assert lines == [f"coverage: #3 {_expected_coverage(_gaps(SALT))}"]
    _assert_text_has_no_names(out)


def test_text_marks_every_redacted_line(tmp_path, capsys):
    """AC: the report says the disclosure is redacted -- the ``coverage:``
    and ``waived:`` lines of a met item, and a refusal's pairs."""
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)
    manifest_path = _write(
        tmp_path,
        "manifest.json",
        _manifest(
            evidence={"3": {"file": drc, "coverage_disclosed": _gaps(SALT)}}, **_REDACT
        ),
    )

    out = _text(["signoff", "--manifest", manifest_path, "--format", "text"], capsys)

    lines = [line.strip() for line in out.splitlines()]
    coverage = next(line for line in lines if line.startswith("coverage:"))
    assert coverage == f"coverage: {_expected_coverage(_gaps(SALT))}"
    waived = next(line for line in lines if line.startswith("waived:"))
    assert waived.startswith("waived: [redacted] waived_count=3, waived_rule_count=1, ")
    _assert_text_has_no_names(out)

    drifted = {
        **_gaps(SALT),
        "deck_scope": _digest(SALT, "deck_scope", ["5.x", "6.x", "7.x"]),
    }
    bad_path = _write(
        tmp_path,
        "bad.json",
        _manifest(
            evidence={"3": {"file": drc, "coverage_disclosed": drifted}}, **_REDACT
        ),
    )
    out = _text(["signoff", "--manifest", bad_path, "--format", "text"], capsys)
    undisclosed = next(
        line
        for line in out.splitlines()
        if line.strip().startswith("coverage undisclosed:")
    ).strip()
    reported = _gaps(SALT)["deck_scope"]
    assert undisclosed == (
        "coverage undisclosed: [redacted] deck_scope: "
        f"reported {reported['count']} (sha256 {reported['sha256'][:12]}…), "
        f"claimed {drifted['deck_scope']['count']} (sha256 "
        f"{drifted['deck_scope']['sha256'][:12]}…)"
    )
    _assert_text_has_no_names(out)


def test_text_names_a_missing_salt_and_no_digest(tmp_path, capsys, monkeypatch):
    """Without a salt the refusal says so, and the echo it prints carries
    counts with no digest at all."""
    monkeypatch.delenv(COVERAGE_SALT_ENV)
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    manifest_path = _write(
        tmp_path, "missing.json", _manifest(evidence={"3": drc}, **_REDACT)
    )

    out = _text(["signoff", "--manifest", manifest_path, "--format", "text"], capsys)

    lines = [line.strip() for line in out.splitlines()]
    assert (
        "coverage undisclosed: redacted disclosure cannot be graded: "
        "no private salt was provided"
    ) in lines
    undigested = {name: {"count": 0, "sha256": None} for name in _GAPS}
    undigested = {
        name: {"count": count, "sha256": None}
        for name, count in zip(_GAPS, (2, 2, 2), strict=True)
    }
    expected = ", ".join(
        f"{field}={pair['count']} (no digest)" for field, pair in undigested.items()
    )
    assert f"coverage: [redacted] {expected}" in lines
    _assert_text_has_no_names(out)


def test_the_salt_is_never_printed(tmp_path, capsys):
    """AC (ruling): the salt is held privately. It reaches no report, text
    line or error -- with a matching declaration, a drifted one and a
    malformed one, in both modes and both formats."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    drifted = {
        **_gaps(SALT),
        "rules_skipped": _digest(SALT, "rules_skipped", ["met5.4"]),
    }
    entries = (
        {"file": drc, "coverage_disclosed": _gaps(SALT)},
        {"file": drc, "coverage_disclosed": drifted},
        {"file": drc, "coverage_disclosed": ["met5.4"]},
    )
    manifests = [
        _write(tmp_path, f"m{i}.json", _manifest(evidence={"3": entry}, **_REDACT))
        for i, entry in enumerate(entries)
    ]
    fleet_path = _write(
        tmp_path,
        "fleet.json",
        {
            "blocks": [
                {
                    "block": f"b{i}",
                    "kind": "analog",
                    **_REDACT,
                    "evidence": {"3": entry},
                }
                for i, entry in enumerate(entries)
            ]
        },
    )

    out = "".join(
        _text(argv, capsys)
        for path in manifests
        for argv in (
            ["signoff", "--manifest", path, "--format", "json"],
            ["signoff", "--manifest", path, "--format", "text"],
        )
    )
    out += _text(["signoff", "--fleet", fleet_path, "--format", "json"], capsys)
    out += _text(["signoff", "--fleet", fleet_path, "--format", "text"], capsys)

    assert SALT not in out
    assert COVERAGE_SALT_ENV not in "".join(
        _text(["signoff", "--manifest", path, "--format", "json"], capsys)
        for path in manifests
    )


def test_check_needs_the_salt(tmp_path, capsys, monkeypatch):
    """AC: ``--check`` re-grades the manifest, so it needs the private salt
    as well as the private report: the same salt reproduces ``match``, and
    without it the redacted item no longer grades as committed."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)
    manifest = _manifest(
        evidence={"3": {"file": drc, "coverage_disclosed": _gaps(SALT)}}, **_REDACT
    )
    manifest_path = _write(tmp_path, "manifest.json", manifest)
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))

    assert check_tier_report(committed, manifest)["status"] == "match"
    exit_code = main(
        [
            "signoff",
            "--manifest",
            manifest_path,
            "--check",
            committed,
            "--format",
            "json",
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert '"status": "match"' in out
    assert SALT not in out

    monkeypatch.delenv(COVERAGE_SALT_ENV)
    result = check_tier_report(committed, manifest)
    assert result["status"] == "drifted"
    assert {entry["field"] for entry in result["drift"]} == {
        "items.2.citation",
        "items.2.detail",
        "items.2.reason",
        "items.2.status",
        "t1_met_count",
    }
    assert SALT not in json.dumps(result)


def test_envelope_aggregation_names_the_gaps_as_before(tmp_path):
    """Out of scope by design: ``klt signoff <file>`` reads no manifest, so
    it has no redaction to apply. The docs say so; this pins it."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE)

    result = build_signoff([drc])

    check = result["checks"][0]
    assert check["detail"]["coverage"] == _GAPS
