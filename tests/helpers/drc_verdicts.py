"""Verdict assertions shared by tests that generate sky130 geometry.

Issue #10032: the curated sky130 deck does not transcribe the thick-oxide
(`hvi`) or MiM (`capm`/`capm2`) rule families, so a generated layout that
draws one is reported `clean_partial` -- zero findings, with the family
recorded under `coverage.skipped` -- where it used to read `clean`. Tests
whose subject is "the generator drew nothing a transcribed rule flags" ask
that question directly instead of comparing `status` to `clean`.
"""

from __future__ import annotations

from klayout_tools.drc_unmodeled_families import SKIP_REASON_UNMODELED_RULE_FAMILY


def assert_transcribed_rules_pass(report) -> None:
    """Every rule that ran found nothing, and nothing else was skipped.

    Accepts `clean`, and the `clean_partial` whose only skipped records are
    unmodeled families. Any finding, any other skipped work (a rule left out
    of a subset, an unrepresentable grid), or a run that reached no verdict
    fails.
    """
    assert report["status"] in {"clean", "clean_partial"}, report["rule_counts"]
    assert report["violation_count"] == 0, report["violations"]
    skipped = report["coverage"]["skipped"]
    assert all(
        record["reason"] == SKIP_REASON_UNMODELED_RULE_FAMILY for record in skipped
    ), skipped
