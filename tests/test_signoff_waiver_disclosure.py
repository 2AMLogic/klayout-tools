"""Issue #9549: a `klt drc --waivers` report's `status: "clean"` says nothing
about the markers a reviewed waiver file moved out of it.

`klt signoff` graded item 3 on that status alone -- the documented rule --
while citing the report field for field like an unwaived clean one. These
cover the disclosure that closes the gap: what the "clean" rests on, in the
three places the #2002 coverage disclosure already is (`checks[].detail`, a
`met` item's `citation`, and `--format text`), reported and never graded on,
with a never-waived report rendering exactly as before.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import (
    build_signoff,
    build_tier_report,
    check_tier_report,
)
from klayout_tools.signoff_coverage_disclosure import drc_citation_lines
from klayout_tools.signoff_drc_waiver import drc_waiver_disclosure, format_waived
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    DRC_CLEAN_NO_COVERAGE_ENVELOPE,
    DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    DRC_VIOLATIONS_ENVELOPE,
    LVS_MATCH_ENVELOPE,
)

WAIVERS_HASH = "sha256:" + "c" * 64

_PIN = {"file": "waivers.json", "content_hash": WAIVERS_HASH}

#: A `klt drc --waivers` report whose every marker was waived (#3483), in the
#: shape `_apply_waivers` emits: `status: "clean"`, the markers moved out of
#: `violations`, and `provenance.waivers` pinning the reviewed file.
DRC_WAIVED_CLEAN_ENVELOPE = {
    **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    "waived_count": 3,
    "waived_rule_counts": {"poly.width.1": 3},
    "waived": [
        {
            **DRC_VIOLATIONS_ENVELOPE["violations"][0],
            "source_cell": "sky130_fd_sc_hd__inv_2",
            "waiver_justification": "library cell",
        }
    ],
    "unused_waivers": [],
    "provenance": {**DRC_CLEAN_ENVELOPE["provenance"], "waivers": _PIN},
}

#: The same report as a default (never-waived) run would have written it.
DRC_UNWAIVED_CLEAN_ENVELOPE = {
    **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    "provenance": DRC_CLEAN_ENVELOPE["provenance"],
}

WAIVED = {
    "waived_count": 3,
    "waived_rule_counts": {"poly.width.1": 3},
    "waivers_content_hash": WAIVERS_HASH,
}

WAIVED_LINE = (
    "waived: waived_count=3, waived_rule_counts=1 (poly.width.1=3), "
    f"waivers_content_hash={WAIVERS_HASH}"
)


def _write(tmp_path, name, payload) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def _manifest(**overrides) -> dict:
    return {"block": "demo-block", "kind": "analog", "evidence": {}, **overrides}


def _item(result: dict, item_id: int) -> dict:
    return next(i for i in result["items"] if i["id"] == item_id)


def _item3(evidence, **overrides) -> dict:
    return _item(build_tier_report(_manifest(evidence={"3": evidence}, **overrides)), 3)


def _text(tmp_path, capsys, evidence, **overrides) -> list[str]:
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(evidence={"3": evidence}, **overrides)
    )
    main(["signoff", "--manifest", manifest_path, "--format", "text"])
    return [line.strip() for line in capsys.readouterr().out.splitlines()]


def _at(lines: list[str], prefix: str) -> int:
    return next(i for i, line in enumerate(lines) if line.startswith(prefix))


def _with_waived_after(mapping: dict, key: str) -> list[str]:
    """``mapping``'s key order with ``waived`` spliced in directly after ``key``."""
    keys = list(mapping)
    at = keys.index(key) + 1
    return [*keys[:at], "waived", *keys[at:]]


def test_tier_report_item_3_citation_carries_the_waiver_disclosure(tmp_path):
    """The `--manifest` citation names what the "clean" rests on: how many
    markers were waived, under which rules, and which waiver file -- and the
    verdict is the one the documented rule gives, `met`."""
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)

    item = _item3(drc)

    assert item["status"] == "met"
    assert item["reason"] is None
    assert item["citation"]["check_status"] == "clean"
    assert item["citation"]["waived"] == WAIVED


def test_cli_json_exposes_the_waived_block_on_item_3(tmp_path, capsys):
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)
    manifest_path = _write(tmp_path, "manifest.json", _manifest(evidence={"3": drc}))

    exit_code = main(["signoff", "--manifest", manifest_path, "--format", "json"])

    assert exit_code == 3  # the block is not T1 for unrelated reasons
    report = json.loads(capsys.readouterr().out)
    assert _item(report, 3)["citation"]["waived"] == WAIVED


def test_drc_detail_surfaces_the_waiver_disclosure(tmp_path):
    """Envelope aggregation carries the same block beside the coverage it
    already quoted."""
    path = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)

    check = build_signoff([path])["checks"][0]

    assert check["passed"] is True
    assert check["detail"]["waived"] == WAIVED
    assert check["detail"]["coverage"]["rules_skipped"] == ["met5.4", "met5.5"]


def test_a_failing_waiver_run_still_fails_and_cites_nothing(tmp_path):
    """No verdict changes: a run that waived some markers and kept others is
    still `violations`, still `check_failed`, and -- like every unmet item --
    carries no citation. The disclosure rides a `met` citation only."""
    path = _write(
        tmp_path,
        "drc.json",
        {
            **DRC_WAIVED_CLEAN_ENVELOPE,
            "status": "violations",
            "violation_count": 1,
            "rule_counts": {"poly.space.1": 1},
            "violations": DRC_VIOLATIONS_ENVELOPE["violations"],
        },
    )

    item = _item3(path)
    check = build_signoff([path])["checks"][0]

    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"
    assert item["citation"] is None
    # An unwaived marker is still a failure in aggregation mode too; the
    # disclosure only says what *was* waived.
    assert check["passed"] is False
    assert check["detail"]["waived"] == WAIVED


# --------------------------------------------------------------------------- #
# A never-waived report renders exactly as before (the hard requirement)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "envelope",
    [DRC_UNWAIVED_CLEAN_ENVELOPE, DRC_CLEAN_NO_COVERAGE_ENVELOPE],
    ids=["coverage-bearing", "pre-coverage"],
)
def test_unwaived_report_carries_no_waived_key(tmp_path, capsys, envelope):
    drc = _write(tmp_path, "drc.json", envelope)

    citation = _item3(drc)["citation"]
    detail = build_signoff([drc])["checks"][0]["detail"]

    assert citation["check_status"] == "clean"
    assert "waived" not in citation
    assert "waived" not in detail
    lines = _text(tmp_path, capsys, drc)
    assert any(line.startswith("cite:") for line in lines)
    assert not any(line.startswith("waived:") for line in lines)


@pytest.mark.parametrize("aggregate", [False, True], ids=["citation", "detail"])
def test_waived_report_is_the_unwaived_one_plus_one_key(tmp_path, aggregate):
    """Byte-identical apart from the additive key: same keys, same order,
    `waived` inserted directly after the `coverage` it qualifies."""
    waived = _write(tmp_path, "waived.json", DRC_WAIVED_CLEAN_ENVELOPE)
    unwaived = _write(tmp_path, "unwaived.json", DRC_UNWAIVED_CLEAN_ENVELOPE)

    def disclosure(path):
        if not aggregate:
            return _item3(path)["citation"]
        return build_signoff([path])["checks"][0]["detail"]

    with_waived, without = disclosure(waived), disclosure(unwaived)

    assert with_waived["waived"] == WAIVED
    assert list(with_waived) == _with_waived_after(without, "coverage")
    # The two reports are different files, so `file` is the one other
    # difference -- and each names its own, as before.
    del with_waived["waived"], with_waived["file"], without["file"]
    assert with_waived == without


def test_a_pre_9549_committed_report_rechecks_as_drifted_naming_the_key(tmp_path):
    """`--check` compares whole reports: a tier report committed before the
    key existed, over waiver-run evidence, reads `drifted` until it is
    regenerated -- and the diff names the one field that moved."""
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)
    manifest = _manifest(evidence={"3": drc})
    committed = build_tier_report(manifest)
    _item(committed, 3)["citation"].pop("waived")
    committed_path = _write(tmp_path, "committed.json", committed)

    result = check_tier_report(committed_path, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["items.2.citation.waived"]


def test_non_drc_kinds_never_carry_a_waiver_disclosure(tmp_path):
    """Only `drc` has a waiver run; nothing fabricates the key for a kind
    whose envelope merely carries a same-named field."""
    lvs = _write(tmp_path, "lvs.json", {**LVS_MATCH_ENVELOPE, "waived_count": 3})

    detail = build_signoff([lvs])["checks"][0]["detail"]
    item = _item(build_tier_report(_manifest(evidence={"4": lvs})), 4)

    assert item["status"] == "met"
    assert "waived" not in item["citation"]
    assert "waived" not in detail
    assert drc_waiver_disclosure("lvs", DRC_WAIVED_CLEAN_ENVELOPE) == {}


def test_a_default_run_is_not_a_waiver_run():
    """With or without a `coverage` block, a run that used no `--waivers`
    makes no waiver statement -- not an empty one."""
    assert drc_waiver_disclosure("drc", DRC_CLEAN_ENVELOPE) == {}
    assert drc_waiver_disclosure("drc", DRC_CLEAN_NO_COVERAGE_ENVELOPE) == {}


# --------------------------------------------------------------------------- #
# What counts as a waiver run, and what a damaged one reads as
# --------------------------------------------------------------------------- #


def test_waiver_run_that_waived_nothing_is_still_disclosed(tmp_path, capsys):
    """A reviewed file that was applied and matched nothing is a statement
    the verdict cannot be read without -- so a `0` is shown, not omitted."""
    drc = _write(
        tmp_path,
        "drc.json",
        {
            **DRC_CLEAN_ENVELOPE,
            "waived_count": 0,
            "waived_rule_counts": {},
            "waived": [],
            "unused_waivers": [{"cell": "c", "rule": "r", "justification": "j"}],
            "provenance": {**DRC_CLEAN_ENVELOPE["provenance"], "waivers": _PIN},
        },
    )

    assert _item3(drc)["citation"]["waived"] == {
        "waived_count": 0,
        "waived_rule_counts": {},
        "waivers_content_hash": WAIVERS_HASH,
    }
    lines = _text(tmp_path, capsys, drc)
    assert lines[_at(lines, "waived:")] == (
        "waived: waived_count=0, waived_rule_counts=0, "
        f"waivers_content_hash={WAIVERS_HASH}"
    )


_COUNTS = {"poly.width.1": 3}
_COUNTED = {"waived_count": 3, "waived_rule_counts": _COUNTS}

#: ``(overrides over a clean envelope, waived count, per-rule map, hash)``: each
#: a report a hand edit or a truncation could produce, and what it must read as.
_DAMAGED = [
    ({"provenance": {"waivers": _PIN}}, 0, {}, WAIVERS_HASH),
    (_COUNTED, 3, _COUNTS, None),
    ({**_COUNTED, "provenance": {"waivers": "x"}}, 3, _COUNTS, None),
    ({**_COUNTED, "provenance": {"waivers": None}}, 3, _COUNTS, None),
    ({**_COUNTED, "provenance": {"waivers": {"file": "w.json"}}}, 3, _COUNTS, None),
    ({**_COUNTED, "provenance": {"waivers": {"content_hash": 42}}}, 3, _COUNTS, None),
    ({"waived_count": "3", "waived_rule_counts": _COUNTS}, 0, _COUNTS, None),
    ({"waived_count": True, "waived_rule_counts": _COUNTS}, 0, _COUNTS, None),
    ({"waived_count": 3, "waived_rule_counts": ["poly.width.1"]}, 3, {}, None),
]
_DAMAGED_IDS = (
    "pin-only no-provenance pin-not-object pin-null pin-without-hash "
    "hash-not-string count-string count-bool counts-list"
).split()


@pytest.mark.parametrize(
    ("overrides", "count", "counts", "pinned"), _DAMAGED, ids=_DAMAGED_IDS
)
def test_damaged_waiver_fields_are_normalised_not_raised(
    tmp_path, capsys, overrides, count, counts, pinned
):
    """A hand-edited or truncated report degrades to a readable statement:
    no usable count reads `0`, no usable per-rule map `{}`, no usable hash
    `None` -- and the verdict is whatever `status` says, as always."""
    drc = _write(tmp_path, "drc.json", {**DRC_CLEAN_ENVELOPE, **overrides})

    item = _item3(drc)

    assert item["status"] == "met"
    assert item["citation"]["waived"] == {
        "waived_count": count,
        "waived_rule_counts": counts,
        "waivers_content_hash": pinned,
    }
    lines = _text(tmp_path, capsys, drc)
    assert lines[_at(lines, "waived:")].endswith(
        f"waivers_content_hash={pinned or 'unrecorded'}"
    )


def test_a_non_object_provenance_is_read_without_raising():
    """`klt signoff` itself cannot grade an envelope whose `provenance` is
    not an object, so the shape never reaches a citation -- the disclosure
    must still not be the part that raises on one."""
    unhashed = {"waived": {**_COUNTED, "waivers_content_hash": None}}
    assert drc_waiver_disclosure("drc", {**_COUNTED, "provenance": "x"}) == unhashed


def test_cli_manifest_text_prints_waived_under_coverage_under_cite(tmp_path, capsys):
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)

    lines = _text(tmp_path, capsys, drc)

    assert _at(lines, "cite:") < _at(lines, "coverage:") < _at(lines, "waived:")
    assert lines[_at(lines, "waived:")] == WAIVED_LINE


def test_cli_text_prints_waived_without_a_coverage_line(tmp_path, capsys):
    """A waiver run that predates the `coverage` block still gets its line,
    on the item whose `cite:` it qualifies."""
    envelope = {k: v for k, v in DRC_WAIVED_CLEAN_ENVELOPE.items() if k != "coverage"}
    drc = _write(tmp_path, "drc.json", envelope)

    lines = _text(tmp_path, capsys, drc)

    assert not any(line.startswith("coverage:") for line in lines)
    cite, waived = _at(lines, "cite:"), _at(lines, "waived:")
    assert cite < waived
    assert not any(line.startswith("[") for line in lines[cite : waived + 1])
    assert lines[waived] == WAIVED_LINE


def test_ratchet_refusal_echoes_the_waived_line_before_the_refusal(tmp_path, capsys):
    """A `require_coverage_disclosure` refusal prints what a `met` item
    would have -- so the `waived:` statement sits beside the `coverage:` one
    the refusal is about, not only on the passing path."""
    drc = _write(tmp_path, "drc.json", DRC_WAIVED_CLEAN_ENVELOPE)

    lines = _text(tmp_path, capsys, drc, require_coverage_disclosure=True)

    assert (
        _at(lines, "cite:")
        < _at(lines, "coverage:")
        < _at(lines, "waived:")
        < _at(lines, "coverage undisclosed:")
    )
    assert lines[_at(lines, "waived:")] == WAIVED_LINE


def test_crosscheck_projection_discloses_a_waived_curated_side(tmp_path):
    """The projection is `reports.curated` verbatim (issue #5815), so a
    curated side carrying waiver fields discloses through it on both paths,
    beside the cross-check's own block, with the verdict from the envelope's
    top-level `status`."""
    path = _write(
        tmp_path,
        "drc.json",
        {
            "schema_version": 2,
            "mode": "crosscheck",
            "file": "design.gds",
            "status": "clean",
            "identity": None,
            "comparison": {"state": "agree_clean"},
            "reports": {
                "curated": DRC_WAIVED_CLEAN_ENVELOPE,
                "native": DRC_CLEAN_ENVELOPE,
            },
        },
    )

    item = _item3(path)
    detail = build_signoff([path])["checks"][0]["detail"]

    assert item["status"] == "met"
    assert item["citation"]["waived"] == WAIVED
    assert item["citation"]["drc_crosscheck"]["comparison_state"] == "agree_clean"
    assert detail["waived"] == WAIVED
    assert detail["drc_crosscheck"]["engines"]["curated"]["status"] == "clean"


def test_format_waived_shows_four_rules_then_counts_the_rest():
    line = format_waived(
        {
            "waived_count": 21,
            "waived_rule_counts": {f"met{i}.1": i for i in range(1, 7)},
            "waivers_content_hash": WAIVERS_HASH,
        }
    )

    assert line == (
        "waived_count=21, waived_rule_counts=6 "
        "(met1.1=1, met2.1=2, met3.1=3, met4.1=4, +2 more), "
        f"waivers_content_hash={WAIVERS_HASH}"
    )


def test_format_waived_says_unrecorded_rather_than_printing_nothing():
    line = format_waived(
        {"waived_count": 0, "waived_rule_counts": {}, "waivers_content_hash": None}
    )

    assert (
        line == "waived_count=0, waived_rule_counts=0, waivers_content_hash=unrecorded"
    )


def test_citation_lines_carry_coverage_then_waived_whichever_are_present():
    coverage = DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE["coverage"]

    both = drc_citation_lines({"coverage": coverage, "waived": WAIVED})

    assert [line.partition(":")[0] for line in both] == ["coverage", "waived"]
    assert both[1] == WAIVED_LINE
    assert [
        line.partition(":")[0] for line in drc_citation_lines({"coverage": coverage})
    ] == ["coverage"]
    assert drc_citation_lines({"waived": WAIVED}) == [WAIVED_LINE]
    assert drc_citation_lines({"kind": "drc"}) == []


# --------------------------------------------------------------------------- #
# End to end: the real producer meets the real consumer
# --------------------------------------------------------------------------- #


def test_real_waiver_run_grades_met_and_cites_what_it_rests_on(tmp_path):
    """`klt drc --waivers` on a layout with three real `poly.width.1`
    markers, then `klt signoff`. Without the waiver file the same layout is
    `violations`; with it the report is `clean`, item 3 is `met`, and the
    citation now says which count, rule and file that `met` rests on --
    read off the produced report, not restated here."""
    from klayout_tools.drc import run_drc
    from test_drc import _hier_gds, _waiver, _waivers_file

    gds = _hier_gds(tmp_path)
    unwaived = run_drc(gds, "sky130")
    assert unwaived["status"] == "violations"
    assert "waived_count" not in unwaived

    waivers = _waivers_file(tmp_path, [_waiver()])
    report = run_drc(gds, "sky130", waivers_file=waivers)
    drc = _write(tmp_path, "drc.json", report)

    item = _item3(drc)

    assert report["status"] == "clean"
    assert item["status"] == "met"
    assert item["citation"]["waived"] == {
        "waived_count": report["waived_count"],
        "waived_rule_counts": report["waived_rule_counts"],
        "waivers_content_hash": report["provenance"]["waivers"]["content_hash"],
    }
    assert item["citation"]["waived"]["waived_count"] == len(report["waived"]) == 3
