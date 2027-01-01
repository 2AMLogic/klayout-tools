"""Item 7's reports for manifests that declare no row set, pinned.

Issue #9559 gave T1 item 7 a ``spec_rows`` key of its own (a declared gap
beside its ``pex`` citations -- see ``test_signoff_item7_rows.py``), on the
condition that a manifest declaring none renders exactly as before, so
``klt signoff --check`` sees no drift on a committed report. This file pins
that across the change rather than within one build:
``tests/data/signoff_item7_pre_9559.json`` holds item 7's row(s) for one
manifest per evidence shape, rendered by the build *before* the change
(``main`` at a99b09954, the PR's merge base) from :func:`_pre_9559_cases`,
and the test below re-grades every case and demands an empty diff.

A pinned row carries the same exclusions ``--check`` applies to its drift
verdict -- the volatile ``build`` block, the checklist quotation and the
``unverified_inputs`` summary that restates citation fields (issue #12416) --
and nothing else, so a change to any graded field of those rows fails here. To
re-pin after an intentional change: with the build whose output is to be
pinned first on ``sys.path``, write :func:`_write_evidence` into an empty
directory, ``chdir`` there, and map :func:`_pre_9559_cases` through
``build_tier_report`` and :func:`_graded_item7_rows`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from klayout_tools._report_verify import strip_path_patterns
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_fleet_check import (
    DOC_PROSE_REPORT_PATHS,
    VOLATILE_REPORT_PATHS,
)
from klayout_tools.signoff_unverified_inputs import UNVERIFIED_INPUTS_REPORT_PATHS
from test_signoff import (
    FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
    FUNCTIONAL_VERIFICATION_SDF_ENVELOPE,
    PEX_FAIL_ENVELOPE,
    PEX_NOTHING_CHECKED_ENVELOPE,
    PEX_PASS_ENVELOPE,
    SIM_PASS_ENVELOPE,
    _manifest,
    _mixed_signal_manifest,
)
from test_signoff_corner_box import CORNERS
from test_signoff_corner_box import report as box_report
from test_signoff_corner_box import row as box_row

#: Item 7's row(s), for one manifest per evidence shape that declares no
#: ``spec_rows`` key of item 7's, as the build before issue #9559 rendered
#: them -- generated from :func:`_pre_9559_cases` by that build (``main`` at
#: a99b09954), so the shape those manifests grade to is pinned across the
#: change that gave item 7 a row set of its own.
GOLDEN = Path(__file__).parent / "data" / "signoff_item7_pre_9559.json"


def _item5_justified_gap() -> dict:
    text = "# Decision\n\nNo liberty file ships at ss/125C.\n"
    return {
        "id": "pvt_ss_125c",
        "gap": {
            "reason": "no liberty file ships for this PVT point",
            "rationale": {
                "file": "gaps/pvt.md",
                "content_hash": f"sha256:{hashlib.sha256(text.encode()).hexdigest()}",
            },
            "issue": "#5858",
        },
    }


def _write_evidence(directory: Path) -> None:
    """The envelopes the pinned cases cite, by relative name."""
    for name, payload in {
        "pex.json": PEX_PASS_ENVELOPE,
        "pex2.json": PEX_PASS_ENVELOPE,
        "pex_fail.json": PEX_FAIL_ENVELOPE,
        "pex_nothing.json": PEX_NOTHING_CHECKED_ENVELOPE,
        "sim.json": SIM_PASS_ENVELOPE,
        "fv.json": FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
        "fv_sdf.json": FUNCTIONAL_VERIFICATION_SDF_ENVELOPE,
    }.items():
        (directory / name).write_text(json.dumps(payload))
    both = [box_row(corner) for corner in CORNERS]
    box_report(directory, "box_full.json", both)
    box_report(directory, "box_one.json", both[:1])
    box_report(directory, "box_fail.json", [box_row(CORNERS[0], "fail")])
    (directory / "gaps").mkdir()
    (directory / "gaps" / "pvt.md").write_text(
        "# Decision\n\nNo liberty file ships at ss/125C.\n"
    )


def _pre_9559_cases() -> dict[str, dict]:
    """``{case: manifest}`` -- one per item-7 evidence shape, none declaring
    a ``spec_rows`` key of item 7's. Evidence is cited by relative name, so
    a report depends only on the manifest and not on where it was built."""

    def analog(evidence, **extra) -> dict:
        return _manifest(evidence=evidence, **extra)

    pinned = "sha256:extractedpex"
    stale = {"file": "pex2.json", "content_hash": "0" * 64}
    return {
        "single_bare": analog({"7": "pex.json"}),
        "single_pinned": analog({"7": {"file": "pex.json", "content_hash": pinned}}),
        "single_stale": analog({"7": {"file": "pex.json", "content_hash": "0" * 64}}),
        "single_wrong_kind": analog({"7": "sim.json"}),
        "single_nothing_checked": analog({"7": "pex_nothing.json"}),
        "single_check_failed": analog({"7": "pex_fail.json"}),
        "single_malformed": analog({"7": {"pointer": "/x"}}),
        "single_covers_ignored": analog(
            {"7": {"file": "pex.json", "covers": {"g": ["a"]}}}
        ),
        "list_pass": analog({"7": ["pex.json", "pex2.json"]}),
        "list_failing_member": analog({"7": ["pex.json", "pex_fail.json"]}),
        "list_stale_member": analog({"7": ["pex.json", stale]}),
        "list_wrong_kind_member": analog({"7": ["pex.json", "sim.json"]}),
        "list_malformed_member": analog({"7": ["pex.json", 42]}),
        "list_empty": analog({"7": []}),
        "list_rows_ignored": analog({"7": [{"file": "pex.json", "rows": ["gain_db"]}]}),
        "digital_fv_unannotated": analog({"7": "fv.json"}, kind="digital"),
        "digital_fv_annotated": analog({"7": "fv_sdf.json"}, kind="digital"),
        "digital_mixed_list": analog({"7": ["pex.json", "fv.json"]}, kind="digital"),
        "mixed_signal": _mixed_signal_manifest(
            evidence={"7.analog": ["pex.json", "pex2.json"], "7.digital": "fv_sdf.json"}
        ),
        "box_satisfied": analog({"7": "box_full.json"}, corner_box={"7": CORNERS}),
        "box_partial": analog({"7": "box_one.json"}, corner_box={"7": CORNERS}),
        "box_nothing_cited": analog({}, corner_box={"7": CORNERS}),
        "box_malformed": analog({"7": "pex.json"}, corner_box={"7": []}),
        "box_failing_member": analog(
            {"7": ["box_fail.json", "box_full.json"]}, corner_box={"7": CORNERS}
        ),
        "other_items_rows": analog(
            {"5": [{"file": "sim.json", "rows": ["t_dec"]}], "7": "pex.json"},
            spec_rows={"5": [{"id": "t_dec"}, _item5_justified_gap()]},
        ),
        "rows_not_an_object": analog({"7": "pex.json"}, spec_rows=[]),
        "other_item_bad_suffix": analog(
            {"7": "pex.json"}, spec_rows={"5.adc": [{"id": "x"}]}
        ),
    }


def _graded_item7_rows(report: dict) -> list[dict]:
    """Item 7's row(s) as ``klt signoff --check`` compares a report: with the
    paths ``--check`` itself excludes from its drift verdict stripped -- the
    volatile ``build`` block, the checklist quotation, and the item-level
    ``unverified_inputs`` summary (issue #12416), which postdates the pin and
    only restates the citation fields pinned here."""
    excluded = (
        VOLATILE_REPORT_PATHS | DOC_PROSE_REPORT_PATHS | UNVERIFIED_INPUTS_REPORT_PATHS
    )
    graded = strip_path_patterns(report, excluded)
    return [item for item in graded["items"] if item["id"] == 7]


def test_item7_without_a_declared_row_set_matches_the_pre_9559_reports(
    tmp_path, monkeypatch
):
    """AC: a manifest that declares no row set for item 7 renders its item 7
    row exactly as before issue #9559 -- an empty diff, so ``--check`` sees
    no drift on a committed report."""
    _write_evidence(tmp_path)
    monkeypatch.chdir(tmp_path)
    golden = json.loads(GOLDEN.read_text())
    cases = _pre_9559_cases()

    assert sorted(golden) == sorted(cases)
    for name, manifest in cases.items():
        assert _graded_item7_rows(build_tier_report(manifest)) == golden[name], name
