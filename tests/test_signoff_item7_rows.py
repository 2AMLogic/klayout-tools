"""Item 7's declared row set: a gap recorded beside its `pex` citations.

Issue #9559. For a mixed-signal block the checklist's item 7 is "post-layout
re-verified with the digital block in place", which no `klt` verb can
evidence; a `klt pex` of the analog cell alone is an honest result for the
block *without its neighbour*. A manifest now declares that shortfall under a
`spec_rows` key of item 7's own, in item 5's row and gap forms, and it grades
by item 5's rules through the same aggregation: item 7 stays
`unmet` / `partial_coverage` -- the declaration records the missing claim and
never satisfies it (operator ruling on #5858, 2026-11-17) -- with the cited
`pex` evidence still graded and named.

The cases live in their own file rather than beside item 5's in
`test_signoff_justified_gaps.py`, which sits 140 lines under the 500-line
file-size ratchet and cannot hold them together with the routing cases below;
the pin against the pre-#9559 build is `test_signoff_item7_pre_9559.py`.
Mirrors `test_signoff_corner_box.py`, item 7's other per-form file.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from test_signoff import (
    FUNCTIONAL_VERIFICATION_SDF_ENVELOPE,
    PEX_NOTHING_CHECKED_ENVELOPE,
    PEX_PASS_ENVELOPE,
    _manifest,
    _mixed_signal_manifest,
    _write,
)
from test_signoff_justified_gaps import _gap, _justified, _rationale

SIGNOFF_DOC = Path(__file__).parent.parent / "docs" / "cli" / "signoff.md"

#: The mixed-signal shortfall as a declared gap: the row id is the manifest
#: author's own, the gap text says what the cited `klt pex` did not exercise.
_GAP7 = {
    "id": "digital_neighbour_switching",
    "gap": "analog cell extracted alone; the digital block is not placed",
}


def _item7(evidence, spec_rows=None, **overrides) -> dict:
    manifest = _manifest(evidence=evidence, **overrides)
    if spec_rows is not None:
        manifest["spec_rows"] = spec_rows
    return next(i for i in build_tier_report(manifest)["items"] if i["id"] == 7)


# --- The gap forms, graded by item 5's rules ------------------------------- #


def test_item7_gap_beside_a_passing_pex_citation_is_partial_coverage(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)

    item = _item7({"7": pex}, {"7": [_GAP7]})

    assert (item["status"], item["reason"]) == ("unmet", "partial_coverage")
    assert item["citation"] is None
    assert item["detail"] == {
        "failed_rows": [],
        "uncovered_rows": [],
        "declared_gaps": [_GAP7],
        "unratified_rows": [],
        "row_sources": {},
    }
    # The cited evidence is still graded, and still named.
    assert [(g["citation"], g["status"]) for g in item["citations_graded"]] == [
        (pex, "met")
    ]


def test_item7_gap_beside_a_per_cell_pex_list_grades_every_member(tmp_path):
    a = _write(tmp_path, "a.json", PEX_PASS_ENVELOPE)
    b = _write(tmp_path, "b.json", PEX_PASS_ENVELOPE)

    item = _item7({"7": [a, {"file": b}]}, {"7": [_GAP7]})

    assert item["reason"] == "partial_coverage"
    assert [g["status"] for g in item["citations_graded"]] == ["met", "met"]
    assert item["detail"]["declared_gaps"] == [_GAP7]


def test_item7_gap_with_nothing_cited_is_partial_coverage(tmp_path):
    # A declared row set grades an empty citation set (issue #4190).
    item = _item7({}, {"7": [_GAP7]})

    assert (item["status"], item["reason"]) == ("unmet", "partial_coverage")
    assert item["citation"] is None
    assert item["detail"]["declared_gaps"] == [_GAP7]


def test_item7_gap_keeps_a_failing_citations_own_reason(tmp_path):
    nothing = _write(tmp_path, "nothing.json", PEX_NOTHING_CHECKED_ENVELOPE)

    item = _item7({"7": nothing}, {"7": [_GAP7]})

    assert (item["status"], item["reason"]) == ("unmet", "nothing_checked")
    assert item["detail"]["declared_gaps"] == [_GAP7]


def test_item7_justified_gaps_carry_the_item5_report_outcomes(tmp_path):
    rationale = _rationale(tmp_path)
    report = build_tier_report(
        _manifest(
            evidence={"7": _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)},
            spec_rows={
                "7": [
                    _justified(_gap(rationale=rationale)),
                    {
                        **_justified(_gap(rationale=rationale, issue=None)),
                        "id": "substrate_return",
                    },
                ]
            },
        )
    )
    item = next(i for i in report["items"] if i["id"] == 7)

    assert item["reason"] == "partial_coverage"
    assert item["detail"]["declared_gaps"] == []
    assert [g["id"] for g in item["detail"]["justified_gaps"]] == [
        "pvt_ss_125c",
        "substrate_return",
    ]
    assert report["t1_justified_gap_count"] == 2
    assert report["findings"] == [
        {
            "finding": "justified_gap_without_issue_link",
            "item": 7,
            "row": "substrate_return",
        }
    ]


@pytest.mark.parametrize(
    ("break_rationale", "reason"),
    [
        ("unreadable", "justified_gap_rationale_unreadable"),
        ("stale", "justified_gap_rationale_stale"),
    ],
)
def test_item7_broken_rationale_is_its_own_reason(tmp_path, break_rationale, reason):
    rationale = _rationale(tmp_path)
    if break_rationale == "unreadable":
        os.remove(rationale["file"])
    else:
        Path(rationale["file"]).write_text("\nan edit after the hash was taken\n")

    item = _item7({}, {"7": [_justified(_gap(rationale=rationale))]})

    assert item["reason"] == reason


@pytest.mark.parametrize(
    "rows",
    [
        [{"id": "x", "gap": 5}],
        [{"id": "x", "gap": {"reason": "no rationale artifact"}}],
        [{"id": "x", "gap": ""}],
        [{"id": ""}],
        [{"id": "x"}, {"id": "x"}],
        "not a list",
        [],
    ],
)
def test_item7_malformed_gap_declaration_is_invalid_evidence(rows):
    item = _item7({}, {"7": rows})

    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")


def test_item7_citation_cannot_cover_a_declared_gap_row(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)

    item = _item7(
        {"7": {"file": pex, "rows": ["digital_neighbour_switching"]}}, {"7": [_GAP7]}
    )

    assert item["reason"] == "invalid_evidence"


def test_item7_justified_gap_text_output(tmp_path, capsys):
    rationale = _rationale(tmp_path)
    manifest = _write(
        tmp_path,
        "m.json",
        _manifest(
            evidence={"7": _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)},
            spec_rows={"7": [_justified(_gap(rationale=rationale))]},
        ),
    )

    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "T1: 0/11 items met, 1 justified gaps" in out
    assert "justified gap: pvt_ss_125c" in out
    assert f"rationale: {rationale['file']}" in out
    assert "reason: partial_coverage" in out


def test_item7_declared_row_set_is_an_ordinary_one(tmp_path):
    """A row set item 7 declares follows item 5's row rules: a non-gap row is
    covered only by a citation's `rows` (a `pex` envelope carries no
    `measurements[]` tags), and configuration slices grade as for item 5."""
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)

    uncovered = _item7({"7": pex}, {"7": [{"id": "gain_db"}]})
    assert uncovered["reason"] == "partial_coverage"
    assert uncovered["detail"]["uncovered_rows"] == ["gain_db"]

    covered = _item7(
        {"7": {"file": pex, "rows": ["gain_db"]}}, {"7": [{"id": "gain_db"}]}
    )
    assert (covered["status"], covered["reason"]) == ("met", None)
    assert covered["row_coverage"]["row_sources"] == {"gain_db": "asserted"}

    extent = [{"id": "gain_db", "extent": ["a", "b"]}]
    sliced = _item7(
        {"7": {"file": pex, "rows": ["gain_db"], "covers": {"gain_db": ["a"]}}},
        {"7": extent},
    )
    assert sliced["reason"] == "partial_coverage"
    assert sliced["detail"]["partial_rows"] == [
        {"id": "gain_db", "extent": ["a", "b"], "covered": ["a"], "missing": ["b"]}
    ]

    # `joint_grid` stays item 5's form.
    joint = {"id": "j", "joint_grid": {"members": ["a", "b"]}}
    assert _item7({"7": pex}, {"7": [joint]})["reason"] == "invalid_evidence"


def test_documented_gap_form_grades_as_documented(tmp_path, monkeypatch):
    """AC: the manifest example under `docs/cli/signoff.md`'s "Item 7: a
    declared gap records the claim it cannot make" grades as the section
    says, and the checklist's item 7 carries the same reading."""
    heading = "#### Item 7: a declared gap records the claim it cannot make"
    section = SIGNOFF_DOC.read_text(encoding="utf-8").split(heading, 1)[1]
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pex").mkdir()
    (tmp_path / "pex" / "ota.json").write_text(json.dumps(PEX_PASS_ENVELOPE))
    (tmp_path / "gaps").mkdir()
    rationale = tmp_path / "gaps" / "digital-neighbour.md"
    rationale.write_text("# Decision\n\nThe digital block is not placed here.\n")
    gap = example["spec_rows"]["7"][0]["gap"]
    gap["rationale"]["content_hash"] = (
        f"sha256:{hashlib.sha256(rationale.read_bytes()).hexdigest()}"
    )

    item = _item7(example["evidence"], example["spec_rows"])

    assert (item["status"], item["reason"]) == ("unmet", "partial_coverage")
    assert item["citation"] is None
    assert [g["status"] for g in item["citations_graded"]] == ["met"]
    assert item["detail"]["declared_gaps"] == []
    assert item["detail"]["justified_gaps"] == [
        {
            "id": "digital_neighbour_switching",
            "reason": gap["reason"],
            "rationale": gap["rationale"],
            "issue": "#1234",
        }
    ]
    note = next(n for n in item["notes"] if "#9559" in n)
    assert "**records** the missing claim and never satisfies it" in note


# --- Which partition's item 7 the declaration reaches ---------------------- #


def test_item7_partition_qualified_gap_leaves_the_other_partition_alone(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    fv = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_SDF_ENVELOPE)

    report = build_tier_report(
        _mixed_signal_manifest(
            evidence={"7.analog": pex, "7.digital": fv}, spec_rows={"7.analog": [_GAP7]}
        )
    )
    by_partition = {i["partition"]: i for i in report["items"] if i["id"] == 7}

    assert by_partition["analog"]["reason"] == "partial_coverage"
    assert by_partition["analog"]["detail"]["declared_gaps"] == [_GAP7]
    assert (by_partition["digital"]["status"], by_partition["digital"]["reason"]) == (
        "met",
        None,
    )
    assert "detail" not in by_partition["digital"]


def test_item7_bare_gap_key_reaches_both_partitions(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    fv = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_SDF_ENVELOPE)

    report = build_tier_report(
        _mixed_signal_manifest(
            evidence={"7": pex, "7.digital": fv}, spec_rows={"7": [_GAP7]}
        )
    )

    for item in (i for i in report["items"] if i["id"] == 7):
        assert (item["status"], item["reason"]) == ("unmet", "partial_coverage")
        assert item["detail"]["declared_gaps"] == [_GAP7]


def test_item7_bad_partition_suffix_on_its_row_key_is_invalid_evidence(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    baseline = build_tier_report(_manifest(evidence={"7": pex}))["items"]

    actual = build_tier_report(
        _manifest(evidence={"7": pex}, spec_rows={"7.adc": [_GAP7]})
    )["items"]

    for old, new in zip(baseline, actual, strict=True):
        if old["id"] == 7:
            assert (new["status"], new["reason"]) == ("unmet", "invalid_evidence")
        else:
            assert new == old


# --- No declaration, no change --------------------------------------------- #


def test_item7_without_a_declared_row_set_renders_as_before(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    before = _item7({"7": pex})
    assert (before["status"], before["reason"]) == ("met", None)
    assert "citations_graded" not in before
    assert "detail" not in before

    # A row set another item declares leaves the item 7 row untouched, and
    # so does a top-level `spec_rows` that is not an object at all.
    for spec_rows in (
        {"5": [_justified(_gap(rationale=_rationale(tmp_path)))]},
        "not an object",
    ):
        report = build_tier_report(_manifest(evidence={"7": pex}, spec_rows=spec_rows))
        assert next(i for i in report["items"] if i["id"] == 7) == before

    # A single citation's `rows`/`covers` keys still carry no meaning.
    for keys in ({"rows": ["gain_db"]}, {"covers": {"gain_db": ["a"]}}):
        item = _item7({"7": {"file": pex, **keys}})
        assert (item["status"], item["reason"]) == ("met", None)
        assert "citations_graded" not in item


def test_item7_manifest_without_a_gap_still_checks_clean(tmp_path, capsys):
    manifest = _write(
        tmp_path,
        "m.json",
        _manifest(evidence={"7": _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)}),
    )
    committed = _write(
        tmp_path,
        "report.json",
        build_tier_report(json.loads(Path(manifest).read_text())),
    )

    assert main(["signoff", "--manifest", manifest, "--check", committed]) == 0
    assert "status: match" in capsys.readouterr().out
