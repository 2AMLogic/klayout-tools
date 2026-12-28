"""``deck_drift`` against ``klt drc --check``, on cross-check reports, and
under ``klt signoff --check`` (issue #9550).

Three properties the per-state cases in ``test_signoff_deck_drift.py`` do not
pin:

- the state *is* the one ``klt drc --check`` reports, row for row -- the
  same deck resolver and hashers, so the two cannot drift apart;
- a cross-check (``--engine both``) report carries two decks, and both are
  compared: a current curated deck never masks a native deck that moved;
- ``klt signoff --check`` leaves the report-only field out of its record
  comparison, so a report committed before the field existed still
  reproduces, and a deck that moved since is not graded through the back door.

Fixtures are imported from ``test_signoff_deck_drift`` (the same cross-module
pattern ``test_signoff_coverage_disclosure`` uses with ``test_signoff``).
"""

from __future__ import annotations

import json

from klayout_tools._report_verify_exclude import LIST_ITEM
from klayout_tools.drc_report_check import report_checks
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_deck_drift import deck_drift_disclosure
from klayout_tools.signoff_drc_crosscheck import (
    _SOURCE_KEY,
    crosscheck_native_report,
    crosscheck_project,
)
from klayout_tools.signoff_fleet_check import DECK_DRIFT_REPORT_PATHS
from test_signoff_deck_drift import (
    OTHER,
    RUNNING,
    _deck_drift,
    _deck_rows,
    _drc,
    _entry,
    _graded_list,
    _klayout_deck,
    _manifest,
    _provenance,
    _write,
)

#: A second hash no deck of this build has.
ANOTHER = "sha256:" + "cd" * 32


def _violating() -> dict:
    return {
        **_drc(_provenance(deck_hash=OTHER)),
        "status": "violations",
        "violation_count": 1,
        "rule_counts": {"poly.width.1": 1},
        "violations": [
            {
                "rule": "poly.width.1",
                "bbox": {"left": 0, "bottom": 0, "right": 1, "top": 1},
            }
        ],
    }


def _disclosure(envelope) -> dict:
    """The same entry, computed on what ``_citation`` is handed: the
    cross-check projection when there is one, the envelope itself otherwise."""
    return deck_drift_disclosure("drc", crosscheck_project(envelope) or envelope)[
        "deck_drift"
    ]


# --------------------------------------------------------------------------- #
# Cross-check (``--engine both``) citations
# --------------------------------------------------------------------------- #


def _side(provenance=None, **overrides) -> dict:
    """One embedded per-engine report: a complete ``klt drc`` envelope."""
    return _drc(_provenance() if provenance is None else provenance, **overrides)


def _crosscheck(curated, native, status="clean") -> dict:
    return {
        "schema_version": 2,
        "mode": "crosscheck",
        "file": "design.gds",
        "status": status,
        "comparison": {"state": "agree_clean", "groups": []},
        "reports": {"curated": curated, "native": native},
    }


def test_crosscheck_reports_each_engine_and_the_drifted_side_decides(tmp_path):
    """``klt drc --check`` compares both embedded decks, so a native deck
    that drifted is the citation's own state -- a ``current`` curated side
    never reads as "the deck is fine"."""
    drift = _deck_drift(
        tmp_path, _crosscheck(_side(), _side(_provenance(deck_hash=OTHER)))
    )

    assert drift["state"] == "stale"
    assert drift["cited_deck_content_hash"] == OTHER
    assert drift["engines"] == {
        "curated": _entry("current"),
        "native": _entry("stale", cited=OTHER),
    }


def test_crosscheck_with_the_curated_side_drifted_names_it(tmp_path):
    drift = _deck_drift(
        tmp_path, _crosscheck(_side(_provenance(deck_hash=OTHER)), _side())
    )

    assert drift["state"] == "stale"
    assert drift["cited_deck_content_hash"] == OTHER
    assert drift["engines"] == {
        "curated": _entry("stale", cited=OTHER),
        "native": _entry("current"),
    }


def test_crosscheck_with_both_sides_current_is_current(tmp_path):
    drift = _deck_drift(tmp_path, _crosscheck(_side(), _side()))

    assert {key: drift[key] for key in _entry()} == _entry("current")
    assert drift["engines"] == {
        "curated": _entry("current"),
        "native": _entry("current"),
    }


def test_crosscheck_ties_read_the_curated_side(tmp_path):
    """Both sides drifted: the top-level fields are the curated side's -- the
    ``provenance`` the citation already grades on."""
    drift = _deck_drift(
        tmp_path,
        _crosscheck(
            _side(_provenance(deck_hash=OTHER)), _side(_provenance(deck_hash=ANOTHER))
        ),
    )

    assert drift["state"] == "stale"
    assert drift["cited_deck_content_hash"] == OTHER
    assert drift["engines"] == {
        "curated": _entry("stale", cited=OTHER),
        "native": _entry("stale", cited=ANOTHER),
    }


def test_crosscheck_unverifiable_side_outranks_a_current_one(tmp_path):
    drift = _deck_drift(tmp_path, _crosscheck(_side(), _side(deck="no_such_deck")))

    assert drift["state"] == "unverifiable"
    assert drift["cited_deck_content_hash"] == RUNNING
    assert drift["running_deck_content_hash"] is None
    assert drift["engines"]["curated"] == _entry("current")


def test_crosscheck_without_a_native_side_reads_as_single_engine(tmp_path):
    """``reports.native: null`` leaves one deck to compare, so the entry has
    the single-engine shape: no ``engines`` block."""
    drift = _disclosure(
        _crosscheck(_side(_provenance(deck_hash=OTHER)), None, "not_checked")
    )

    assert drift == _entry("stale", cited=OTHER)


def test_pointer_citation_of_one_side_reads_as_single_engine(tmp_path):
    """``pointer: /reports/curated`` grades that side as a standalone
    envelope; the native deck it never graded is not reported."""
    path = _write(
        tmp_path,
        "cross.json",
        _crosscheck(_side(), _side(_provenance(deck_hash=OTHER))),
    )
    report = build_tier_report(_manifest(path, {"pointer": "/reports/curated"}))
    citation = next(item for item in report["items"] if item["id"] == 3)["citation"]

    assert citation["deck_drift"] == _entry("current")
    assert "engines" not in citation["deck_drift"]


def test_crosscheck_states_agree_with_drc_check_per_engine(tmp_path):
    """The differential: for every cross-check shape, each side's state is
    what its own ``reports.<engine>.provenance.deck.content_hash`` row says."""
    shapes = (
        _crosscheck(_side(), _side()),
        _crosscheck(_side(), _side(_provenance(deck_hash=OTHER))),
        _crosscheck(_side(deck="no_such_deck"), _side()),
        _crosscheck(_side(_provenance(deck_hash=OTHER)), None, "not_checked"),
    )
    for index, envelope in enumerate(shapes):
        drift = _disclosure(envelope)
        rows = _deck_rows(
            report_checks(
                envelope,
                report_path=_write(tmp_path, f"cross-{index}.json", envelope),
                input_path=None,
                deck_path=None,
            )
        )
        sides = drift.get("engines") or {"curated": drift}
        assert set(rows) == {
            f"reports.{engine}.provenance.deck.content_hash" for engine in sides
        }
        for engine, entry in sides.items():
            row = rows[f"reports.{engine}.provenance.deck.content_hash"]
            drifted = not row["match"] and None not in (row["expected"], row["actual"])
            assert (entry["state"] == "stale") is drifted, (index, engine)


def test_single_engine_states_agree_with_drc_check(tmp_path):
    """The same differential on single-engine reports, both engines."""
    _, klayout = _klayout_deck(tmp_path)
    for index, envelope in enumerate(
        (_drc(), _drc(_provenance(deck_hash=OTHER)), _drc(deck="no_such_deck"), klayout)
    ):
        drift = _disclosure(envelope)
        row = _deck_rows(
            report_checks(
                envelope,
                report_path=_write(tmp_path, f"single-{index}.json", envelope),
                input_path=None,
                deck_path=None,
            )
        )["provenance.deck.content_hash"]
        drifted = not row["match"] and None not in (row["expected"], row["actual"])
        assert (drift["state"] == "stale") is drifted, index
        assert (drift["state"] == "unverifiable") is (
            None in (row["expected"], row["actual"])
        )


def test_native_report_accessor_reads_only_a_drc_shaped_native_side():
    """``crosscheck_native_report`` never hands back something that is not a
    report: no projection, no ``reports`` mapping, or a malformed side."""
    assert crosscheck_native_report("not an envelope") is None
    assert crosscheck_native_report(_side()) is None
    assert crosscheck_native_report(_crosscheck(_side(), _side())) is None
    absent = crosscheck_project(_crosscheck(_side(), None, "not_checked"))
    assert crosscheck_native_report(absent) is None
    malformed = crosscheck_project(_crosscheck(_side(), {"violations": []}))
    assert crosscheck_native_report(malformed) is None
    assert crosscheck_native_report({**_side(), _SOURCE_KEY: {"reports": None}}) is None
    both = crosscheck_project(_crosscheck(_side(), _side(_provenance(deck_hash=OTHER))))
    assert crosscheck_native_report(both)["provenance"]["deck"]["content_hash"] == OTHER


# --------------------------------------------------------------------------- #
# --check: the field is not part of the record comparison
# --------------------------------------------------------------------------- #


def _without_deck_drift(report) -> dict:
    """``report`` as a build before issue #9550 would have committed it."""
    committed = json.loads(json.dumps(report))
    for item in committed["items"]:
        detail = item.get("detail") or {}
        for citation in (
            item.get("citation"),
            detail.get("cited_evidence"),
            *(item.get("citations") or []),
        ):
            if citation:
                citation.pop("deck_drift", None)
    return committed


def _deck_drift_paths(value, path=()) -> set[tuple[str, ...]]:
    """Every path a ``deck_drift`` key sits at in ``value``, in the
    ``LIST_ITEM`` spelling the exclusion constants use."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "deck_drift":
                found.add((*path, key))
            found |= _deck_drift_paths(item, (*path, key))
    elif isinstance(value, list):
        for item in value:
            found |= _deck_drift_paths(item, (*path, LIST_ITEM))
    return found


def test_check_exclusion_covers_every_deck_drift_in_a_built_report(tmp_path):
    """The sites are read off reports the grader actually builds, one per
    shape a ``drc`` citation is embedded in -- not restated from the constant,
    which is how a third site (``citations[]``, item 3 as a list) was missed
    while a test asserting the constant equalled itself stayed green."""
    stale = _drc(_provenance(deck_hash=OTHER))
    shapes = {
        "met, one report": [stale],
        "unmet, one report": [_violating()],
        "met, a list": [_drc(), stale, _drc()],
        "unmet, a list": [_drc(), _violating()],
    }
    sites = set()
    for name, envelopes in shapes.items():
        directory = tmp_path / name.replace(" ", "-").replace(",", "")
        directory.mkdir()
        report = (
            build_tier_report(_manifest(_write(directory, "d.json", envelopes[0])))
            if len(envelopes) == 1
            else _graded_list(directory, *envelopes)[0]
        )
        sites |= _deck_drift_paths(report)

    # The shapes reach all three sites, or this test would pass vacuously.
    assert sites == {
        ("items", LIST_ITEM, "citation", "deck_drift"),
        ("items", LIST_ITEM, "detail", "cited_evidence", "deck_drift"),
        ("items", LIST_ITEM, "citations", LIST_ITEM, "deck_drift"),
    }
    # And `--check` compares none of them.
    assert sites <= DECK_DRIFT_REPORT_PATHS


def test_check_matches_a_record_committed_before_the_field_existed(tmp_path):
    """The hard requirement: the added key alone never reads ``drifted``."""
    manifest = _manifest(
        _write(tmp_path, "drc.json", _drc(_provenance(deck_hash=OTHER)))
    )
    fresh = build_tier_report(manifest)
    assert fresh["items"][2]["citation"]["deck_drift"]["state"] == "stale"

    result = check_tier_report(
        _write(tmp_path, "committed.json", _without_deck_drift(fresh)), manifest
    )

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["doc_drift"] is False
    assert result["doc_drift_fields"] == []
    # Excluded from the comparison, never from the response.
    assert result["fresh"]["items"][2]["citation"]["deck_drift"] == _entry(
        "stale", cited=OTHER
    )


def test_check_matches_an_unmet_items_cited_evidence_without_the_field(tmp_path):
    """An ``unmet`` item names what it read in ``detail.cited_evidence`` --
    a citation verbatim, so a stale deck is disclosed there too."""
    manifest = _manifest(_write(tmp_path, "drc.json", _violating()))
    fresh = build_tier_report(manifest)
    assert (
        fresh["items"][2]["detail"]["cited_evidence"]["deck_drift"]["state"] == "stale"
    )

    result = check_tier_report(
        _write(tmp_path, "committed.json", _without_deck_drift(fresh)), manifest
    )

    assert result["status"] == "match"
    assert result["drift"] == []


def test_check_does_not_grade_a_deck_that_moved_after_the_record_was_committed(
    tmp_path,
):
    """Grading it would be the opt-in ratchet issue #9550 left out, through
    the back door: the record said ``current``, the deck moved, and
    ``--check`` stays a freshness gate on the *evidence*."""
    manifest = _manifest(_write(tmp_path, "drc.json", _drc()))
    committed = json.loads(json.dumps(build_tier_report(manifest)))
    committed["items"][2]["citation"]["deck_drift"] = _entry("stale", cited=OTHER)

    result = check_tier_report(_write(tmp_path, "committed.json", committed), manifest)

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["items"][2]["citation"]["deck_drift"] == _entry("current")


def test_check_exclusion_is_path_keyed_not_name_keyed(tmp_path):
    """A ``deck_drift`` key anywhere else in the report is still compared:
    the exclusion names the two places a citation lives, not a key name."""
    manifest = _manifest(_write(tmp_path, "drc.json", _drc()))
    tampered = {**build_tier_report(manifest), "deck_drift": "tampered"}

    result = check_tier_report(_write(tmp_path, "committed.json", tampered), manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["deck_drift"]


# --------------------------------------------------------------------------- #
# --check on a list of per-cell reports (item 3, issue #5031)
# --------------------------------------------------------------------------- #


def test_check_matches_a_list_record_committed_before_the_field_existed(tmp_path):
    """The hard requirement, for the list form: each member is a full citation
    under ``items[].citations[]``, and the added key alone never reads
    ``drifted`` there either -- the single-report control matched while this
    shape reported one ``drifted`` row per member."""
    fresh, paths = _graded_list(tmp_path, _drc(), _drc(_provenance(deck_hash=OTHER)))
    manifest = {
        "block": "demo-block",
        "kind": "analog",
        "evidence": {"3": paths},
    }
    assert [c["deck_drift"]["state"] for c in fresh["items"][2]["citations"]] == [
        "current",
        "stale",
    ]

    result = check_tier_report(
        _write(tmp_path, "committed.json", _without_deck_drift(fresh)), manifest
    )

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["doc_drift"] is False
    assert result["doc_drift_fields"] == []
    # Excluded from the comparison, never from the response.
    assert result["fresh"]["items"][2]["citations"][1]["deck_drift"] == _entry(
        "stale", cited=OTHER
    )


def test_check_does_not_grade_a_list_member_whose_deck_moved_since_commit(tmp_path):
    """A record committed while every member's deck matched, verified under a
    klt whose deck moved for one of them, must not read ``drifted`` -- that is
    grading the deck through the back door, which ``--check`` does not do."""
    fresh, paths = _graded_list(tmp_path, _drc(), _drc(_provenance(deck_hash=OTHER)))
    manifest = {
        "block": "demo-block",
        "kind": "analog",
        "evidence": {"3": paths},
    }
    committed = json.loads(json.dumps(fresh))
    for member in committed["items"][2]["citations"]:
        member["deck_drift"] = _entry("current")

    result = check_tier_report(_write(tmp_path, "committed.json", committed), manifest)

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["items"][2]["citations"][1]["deck_drift"]["state"] == (
        "stale"
    )


def test_check_still_compares_the_rest_of_a_list_member(tmp_path):
    """Only ``deck_drift`` is excluded under ``citations[]``: a member's graded
    content moving is still ``drifted``, and the row names that member."""
    fresh, paths = _graded_list(tmp_path, _drc(), _drc())
    manifest = {
        "block": "demo-block",
        "kind": "analog",
        "evidence": {"3": paths},
    }
    committed = json.loads(json.dumps(fresh))
    committed["items"][2]["citations"][1]["content_hash"] = "sha256:other"

    result = check_tier_report(_write(tmp_path, "committed.json", committed), manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        "items.2.citations.1.content_hash"
    ]
