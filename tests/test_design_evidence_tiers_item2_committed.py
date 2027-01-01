"""T1 item 2's "committed" rule (issue #12438).

A block may keep a large layout in the artifact store and commit only the
artifact manifest. ``docs/design-evidence-tiers.md`` states once, for an
analog layout, a routed digital layout and a full-custom digital layout,
when that counts as a committed stream: only with evidence that a
store-backed ``klt artifact verify MANIFEST`` run reported ``ok`` for that
same entry and SHA-256.

The doc is runtime data, so the wording's *shape* is what these tests pin:
item 2 still parses into the two per-kind columns, the rule travels beside
them as kind-independent notes that every ``klt signoff`` report row
carries, and the CLI guides that restate the rule use the same sentence.
Nothing here grades anything -- the rule is claimant-supplied evidence, and
``klt signoff`` reads no ``klt artifact verify`` result.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.design_evidence_tiers import parse_tier_doc
from klayout_tools.signoff import build_tier_report

_DOCS = Path(__file__).resolve().parent.parent / "docs"

#: The rule, as every restatement words it.
_RULE = (
    "store-backed `klt artifact verify MANIFEST` run reported `ok` "
    "for that same entry and SHA-256"
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _item_2() -> dict:
    return next(item for item in parse_tier_doc()["t1_items"] if item["id"] == 2)


def test_item_2_still_parses_into_analog_and_digital_columns():
    item = _item_2()

    assert item["text"] is None
    assert set(item["columns"]) == {"analog", "digital"}
    analog = _flat(item["columns"]["analog"])
    digital = _flat(item["columns"]["digital"])

    assert "committed GDS/OASIS" in analog
    assert "reproducibly generated or with documented provenance" in analog

    assert "committed routed GDS/OASIS from place-and-route" in digital
    assert "reproducibly generated from the gate-level netlist" in digital
    assert "P&R script/flow committed" in digital
    # The full-custom case stays a sub-case of the Digital column.
    assert "full-custom sub-case" in digital
    assert "hand-drawn layout, not P&R output" in digital

    # The rule is stated once, beside the columns, not folded into either.
    assert "klt artifact verify" not in analog + digital


def test_item_2_defines_committed_once_for_all_three_layout_cases():
    item = _item_2()

    assert len(item["notes"]) == 2
    committed = _flat(item["notes"][0])
    assert (
        "an analog layout, a routed digital layout and a full-custom digital layout"
        in committed
    )
    assert "Either the stream is tracked in git" in committed
    assert "an artifact manifest that is tracked in git" in committed
    assert _RULE in committed
    assert "Store-backed means run without `--local`" in committed
    # Claimant-supplied: this build reads no store-verification result.
    assert "not tool-graded" in committed


@pytest.mark.parametrize(
    "excluded",
    [
        # A result that is not an `ok` for this entry and this digest.
        "A result for another entry or another SHA-256",
        "any status other than `ok`",
        "no result at all",
        # What a repository can hold without the store having the bytes.
        "the manifest entry on its own",
        "a manifest that parses or passes schema validation",
        # Both local passes: the layout absent beside a matching summary,
        # and a matching local copy that was never uploaded.
        "a `klt artifact verify --local` result",
        "exits `0` with the layout `absent`",
        "reports `ok` for a matching local copy that was never uploaded",
        "a regenerated file that matches the entry, on its own",
        "a copy of the stream published elsewhere, such as a release asset",
    ],
)
def test_item_2_names_what_is_not_store_verification(excluded):
    assert excluded in _flat(_item_2()["notes"][0])


def test_item_2_keeps_reproducibility_separate_from_store_verification():
    note = _flat(_item_2()["notes"][1])

    assert "checked offline" in note
    assert "compare its SHA-256 with the manifest entry's `sha256`" in note
    assert "It does not show that the store holds them" in note
    assert "a store verification does not show that the stream can be" in note


@pytest.mark.parametrize(
    ("kind", "partitions"),
    [
        ("analog", [None]),
        ("digital", [None]),
        ("mixed-signal", ["analog", "digital"]),
    ],
)
def test_every_item_2_report_row_carries_the_rule(kind, partitions):
    """A report quotes the selected column as ``text`` and the shared notes
    as ``notes``, so the rule reaches a reader of either column."""
    report = build_tier_report({"block": "demo", "kind": kind, "evidence": {}})
    rows = [row for row in report["items"] if row["tier"] == "T1" and row["id"] == 2]

    assert [row["partition"] for row in rows] == partitions
    item = _item_2()
    for row in rows:
        assert row["text"] == item["columns"][row["partition"] or kind]
        assert row["notes"] == item["notes"]
        assert _RULE in _flat(row["notes"][0])
        # Uncited, the row grades exactly as it did before the rule existed.
        assert (row["status"], row["reason"]) == ("unmet", "no_evidence")


def test_checklist_introduction_and_full_custom_scope_point_at_the_rule():
    text = _flat((_DOCS / "design-evidence-tiers.md").read_text(encoding="utf-8"))

    assert (
        "item 2: the committed layout stream — tracked in git, or held in the "
        "artifact store under the store-verification rule item 2 states below"
    ) in text
    assert (
        "covers a full-custom layout exactly as it covers an analog or a routed one"
    ) in text


def test_signoff_guide_restates_the_rule_as_the_checklist_words_it():
    """The binding table and the item-2 attestation guidance both lead to one
    restatement, which says what this build does and does not read."""
    text = _flat((_DOCS / "cli" / "signoff.md").read_text(encoding="utf-8"))

    assert "##### What counts as a committed stream" in text
    assert text.count("(#what-counts-as-a-committed-stream)") >= 3
    assert _RULE in text
    assert "neither reads nor writes a `klt artifact verify` result" in text


def test_artifact_guide_says_a_local_verify_is_not_store_verification():
    text = _flat((_DOCS / "cli" / "artifact.md").read_text(encoding="utf-8"))

    assert "a local verify is not the store verification that T1 item 2" in text
    assert "Only the broker-backed `klt artifact verify MANIFEST` shows" in text
