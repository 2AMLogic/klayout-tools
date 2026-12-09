"""A ``drc`` citation's report-only ``deck_drift`` (issue #9550).

``klt signoff --manifest`` verified a cited DRC report's *input* (issue
#2196) but never compared the *deck* it ran against with the one the running
klt ships, so a report produced before a pin bump that moved the deck stayed
``met`` with ``input_verified: true`` while ``klt drc --check`` on the same
file exited ``3``. The citation now carries ``deck_drift`` -- a disclosure
only: the item's verdict never moves, ``--format text`` prints one line for
a stale deck, and ``--check`` leaves the field out of its record comparison.

Every fixture is a hand-built envelope. The "running" deck hash is the real
one this build records for the curated ``sky130`` deck, so ``current`` is a
genuine match and not a hash compared with itself. Cross-check reports, the
row-by-row agreement with ``klt drc --check`` and the ``--check`` record
comparison are covered in ``test_signoff_deck_drift_check.py``, which imports
these fixtures.
"""

from __future__ import annotations

import json
import os

import pytest

import klayout_tools.decks as decks
import klayout_tools.signoff_deck_drift as module
from klayout_tools._deck_hash import source_file_hash
from klayout_tools._provenance import content_hash
from klayout_tools.cli import main
from klayout_tools.coverage_work import build_check_coverage
from klayout_tools.decks import deck_content_hash
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_deck_drift import deck_drift_disclosure

#: What this build records for the curated ``sky130`` deck's rule sources.
RUNNING = deck_content_hash("sky130")
#: A hash no deck of this build has.
OTHER = "sha256:" + "ab" * 32


def _provenance(deck_hash=RUNNING, klt_version="0.8.0", deck_name="sky130") -> dict:
    return {
        "klt_version": klt_version,
        "klayout_version": "0.30.10",
        "pdk": None,
        "deck": {"name": deck_name, "content_hash": deck_hash},
        "input": {"content_hash": "sha256:layoutA", "role": "layout"},
    }


def _drc(provenance=None, **overrides) -> dict:
    """One clean single-engine ``klt drc`` envelope, curated unless overridden."""
    envelope = {
        "schema_version": 1,
        "file": "design.gds",
        "deck": "sky130",
        "dbu_um": 0.001,
        "status": "clean",
        "violation_count": 0,
        "rule_counts": {},
        "violations": [],
        "coverage": {
            "deck_layers": ["65/20"],
            "layers_checked": ["65/20"],
            "layers_in_stream_without_rules": [],
            "rules_skipped": [],
        },
        "provenance": _provenance() if provenance is None else provenance,
    }
    envelope.update(overrides)
    return envelope


def _lvs() -> dict:
    """A passing ``klt lvs`` envelope carrying a deck hash of its own -- the
    control that only ``drc`` citations gain the disclosure."""
    return {
        "schema_version": 1,
        "engine": "klayout",
        "layout": "design.spice",
        "reference": "golden.spice",
        "top": "INV",
        "parameter_tolerance": None,
        "status": "match",
        "mismatch_count": 0,
        "category_counts": {},
        "counts": {},
        "device_classes": [],
        "environment": {"engine": "klayout", "engine_version": "0.30.10"},
        "mismatches": [],
        "provenance": {
            **_provenance(deck_hash=OTHER),
            "input": {"content_hash": "sha256:layoutA"},
        },
    }


def _klayout_deck(tmp_path, name="deck.drc", text="# rule\n"):
    """A deck script on disk plus the ``klayout``-engine report that names it.
    That engine reports under the common coverage contract, so its block is
    the versioned one ``build_check_coverage`` emits -- not the legacy
    shape the curated fixture above carries."""
    deck = tmp_path / name
    deck.write_text(text)
    report = _drc(
        _provenance(deck_hash=content_hash(str(deck)), deck_name=None),
        engine="klayout",
        deck=str(deck),
        coverage=build_check_coverage(checked=["m1.1"]),
    )
    return deck, report


def _write(tmp_path, name, payload) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def _manifest(path, entry=None) -> dict:
    return {
        "block": "demo-block",
        "kind": "analog",
        "evidence": {"3": path if entry is None else {"file": path, **entry}},
    }


def _grade(tmp_path, envelope, name="drc.json", entry=None):
    """Grade ``envelope`` for item 3; returns ``(report, item_3)``."""
    report = build_tier_report(_manifest(_write(tmp_path, name, envelope), entry))
    return report, next(item for item in report["items"] if item["id"] == 3)


def _deck_drift(tmp_path, envelope, **kwargs) -> dict:
    """The ``deck_drift`` of the citation grading ``envelope`` for item 3."""
    _, item = _grade(tmp_path, envelope, **kwargs)
    return item["citation"]["deck_drift"]


def _entry(
    state="current", cited=RUNNING, running=RUNNING, klt_version="0.8.0"
) -> dict:
    """The four-field entry as the JSON spells it."""
    return {
        "state": state,
        "cited_deck_content_hash": cited,
        "running_deck_content_hash": running,
        "cited_klt_version": klt_version,
    }


def _deck_rows(checks) -> dict:
    """The ``provenance.deck.content_hash`` rows of a ``klt drc --check``
    result, by field."""
    return {
        check["field"]: check
        for check in checks
        if check["field"].endswith("provenance.deck.content_hash")
    }


# --------------------------------------------------------------------------- #
# The three states, one single-engine report
# --------------------------------------------------------------------------- #


def test_stale_deck_is_reported_while_the_item_stays_met(tmp_path):
    """The issue's scenario: the cited report's deck hash is not the running
    deck's. The citation says so and the verdict does not move."""
    report, item = _grade(tmp_path, _drc(_provenance(deck_hash=OTHER)))

    assert item["status"] == "met"
    assert item["reason"] is None
    assert item["citation"]["check_status"] == "clean"
    assert item["citation"]["deck_drift"] == _entry("stale", cited=OTHER)
    assert report["t1_met_count"] == 1


def _report_beside_its_layout(tmp_path, name, envelope) -> str:
    """``envelope`` written beside a layout file it names and hashes, so
    ``klt drc --check`` has an input to verify and only the deck can fail."""
    layout = tmp_path / "design.gds"
    layout.write_bytes(b"\x00\x06\x00\x02layout-bytes")
    envelope["file"] = str(layout)
    envelope["provenance"]["input"]["content_hash"] = content_hash(str(layout))
    return _write(tmp_path, name, envelope)


def test_stale_agrees_with_drc_check_on_the_same_file(tmp_path, capsys):
    """The issue's scenario, both halves: ``"stale"`` is ``klt drc --check``
    exiting ``3`` on ``provenance.deck.content_hash`` alone, and
    ``"current"`` is it exiting ``0`` -- the same deck resolver and hashers,
    so the two cannot disagree."""
    stale = _report_beside_its_layout(
        tmp_path, "stale.json", _drc(_provenance(deck_hash=OTHER))
    )
    current = _report_beside_its_layout(tmp_path, "current.json", _drc())

    assert main(["drc", "--check", stale, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert [check["field"] for check in result["checks"] if not check["match"]] == [
        "provenance.deck.content_hash"
    ]
    row = _deck_rows(result["checks"])["provenance.deck.content_hash"]
    assert (row["expected"], row["actual"]) == (OTHER, RUNNING)
    # The same file, cited for item 3: `met`, and the disclosure says what
    # that row says.
    citation = build_tier_report(_manifest(stale))["items"][2]["citation"]
    assert citation["check_status"] == "clean"
    assert citation["deck_drift"] == _entry("stale", cited=OTHER, running=row["actual"])

    assert main(["drc", "--check", current, "--format", "json"]) == 0
    cited = build_tier_report(_manifest(current))["items"][2]
    assert cited["status"] == "met"
    assert cited["citation"]["deck_drift"] == _entry("current")


def test_unverifiable_when_the_report_records_no_deck_hash(tmp_path):
    """Absence of evidence, never drift: nothing was recorded to compare."""
    provenance = _provenance()
    del provenance["deck"]["content_hash"]

    assert _deck_drift(tmp_path, _drc(provenance)) == _entry(
        "unverifiable", cited=None, running=None
    )


@pytest.mark.parametrize("deck_hash", [None, "", 42, ["sha256:"], {"sha256": ""}])
def test_malformed_deck_hash_is_unverifiable_and_never_echoed(tmp_path, deck_hash):
    """A recorded hash that is not a non-empty string is nothing to compare
    -- the value ``klt drc --check`` reports with ``expected: null``. Any
    non-empty string *is* compared as recorded, as there."""
    drift = _deck_drift(tmp_path, _drc(_provenance(deck_hash=deck_hash)), name="m.json")

    assert drift == _entry("unverifiable", cited=None, running=None)


def test_unverifiable_when_no_deck_can_be_placed_on_this_host(tmp_path):
    """A curated deck name this build does not ship: the cited hash is kept,
    the running one is ``None``, and nothing reads as ``stale``."""
    assert _deck_drift(tmp_path, _drc(deck="no_such_deck")) == _entry(
        "unverifiable", running=None
    )


@pytest.mark.parametrize("deck", [{"path": "deck.drc"}, ["deck.drc"], 7])
def test_a_deck_that_is_not_a_string_places_no_deck(tmp_path, deck):
    """The resolver walks a recorded deck with ``os.path``: a report whose
    ``deck`` is malformed names nothing this host can place, and must not
    turn a graded item into an error."""
    report = _drc(
        _provenance(deck_hash=OTHER, deck_name=None),
        engine="klayout",
        coverage=build_check_coverage(checked=["m1.1"]),
        deck=deck,
    )

    assert _deck_drift(tmp_path, report, name="m.json") == _entry(
        "unverifiable", cited=OTHER, running=None
    )


def test_klayout_engine_report_hashes_the_installed_deck_bytes(tmp_path):
    """``--engine klayout``: the deck is a script, hashed whole -- the hash
    ``klt drc --check`` takes with ``content_hash``, not the curated rule
    sources' sibling-aware ``source_file_hash``."""
    deck, report = _klayout_deck(
        tmp_path, "deck.py", 'DRC_RULE_SOURCES = ("s",)\n# r\n'
    )
    assert source_file_hash(str(deck)) != content_hash(str(deck))

    drift = _deck_drift(tmp_path, report)

    assert drift["running_deck_content_hash"] == content_hash(str(deck))
    assert drift["state"] == "current"


def test_klayout_engine_report_with_a_drifted_script_is_stale(tmp_path):
    deck, report = _klayout_deck(tmp_path)
    report["provenance"]["deck"]["content_hash"] = OTHER

    assert _deck_drift(tmp_path, report) == _entry(
        "stale", cited=OTHER, running=content_hash(str(deck))
    )


def test_klayout_engine_falls_back_to_the_packaged_deck_by_basename(tmp_path):
    """Issue #5709's resolver leg: a recorded packaged deck *basename* is
    placed beside the deck modules when the recorded path names no file."""
    packaged = os.path.join(os.path.dirname(decks.__file__), "asap7.drc")
    report = _drc(
        _provenance(deck_hash=OTHER, deck_name="asap7.drc"),
        engine="klayout",
        deck="asap7.drc",
        coverage=build_check_coverage(checked=["m1.1"]),
    )

    assert _deck_drift(tmp_path, report) == _entry(
        "stale", cited=OTHER, running=content_hash(packaged)
    )


def test_pdk_root_token_deck_is_placed_only_when_a_root_holds_it(tmp_path, monkeypatch):
    """A ``$PDK_ROOT/<relative>`` deck token (issue #8493) is placed against
    the host's roots; a token no root can place is ``unverifiable``."""
    deck, report = _klayout_deck(tmp_path, "deck.drc")
    deck.unlink()
    (deck.parent / "sky130A" / "tech").mkdir(parents=True)
    placed = deck.parent / "sky130A" / "tech" / "deck.drc"
    placed.write_text("# rule\n")
    report["deck"] = "$PDK_ROOT/sky130A/tech/deck.drc"
    recorded = report["provenance"]["deck"]["content_hash"]
    assert recorded == content_hash(str(placed))  # the same bytes, relocated

    monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    assert _deck_drift(tmp_path, report) == _entry(
        "current", cited=recorded, running=recorded
    )

    monkeypatch.delenv("PDK_ROOT")
    assert _deck_drift(tmp_path, report, name="b.json") == _entry(
        "unverifiable", cited=recorded, running=None
    )


def test_unreadable_deck_is_unverifiable_not_an_error(tmp_path, monkeypatch):
    """A disclosure must not turn a graded item into an error."""

    def refuse(path):
        raise PermissionError(path)

    monkeypatch.setattr(module, "content_hash", refuse)
    _, report = _klayout_deck(tmp_path)

    assert _deck_drift(tmp_path, report) == _entry(
        "unverifiable", cited=content_hash(str(tmp_path / "deck.drc")), running=None
    )


def test_plus_unknown_build_identity_does_not_decide_the_state(tmp_path):
    """The state comes from the deck hashes; the klt version is only echoed,
    ``+unknown`` or not (unlike ``build_drift``, issue #4223)."""
    drift = _deck_drift(
        tmp_path, _drc(_provenance(deck_hash=OTHER, klt_version="0.8.0.dev0+unknown"))
    )

    assert drift == _entry("stale", cited=OTHER, klt_version="0.8.0.dev0+unknown")


def test_cited_klt_version_absent_is_none(tmp_path):
    provenance = _provenance()
    del provenance["klt_version"]

    assert _deck_drift(tmp_path, _drc(provenance))["cited_klt_version"] is None


# --------------------------------------------------------------------------- #
# Report-only: nothing else moves
# --------------------------------------------------------------------------- #


def test_non_drc_citations_carry_no_deck_drift(tmp_path):
    """An ``lvs`` citation carries a deck hash of its own and still renders
    without the disclosure -- it is ``drc`` citations' alone."""
    path = _write(tmp_path, "lvs.json", _lvs())
    report = build_tier_report(
        {"block": "demo-block", "kind": "analog", "evidence": {"4": path}}
    )

    item = next(entry for entry in report["items"] if entry["id"] == 4)
    assert item["status"] == "met"
    assert "deck_drift" not in item["citation"]
    assert deck_drift_disclosure("lvs", _lvs()) == {}


def test_only_deck_drift_differs_between_the_three_states(tmp_path):
    """The disclosure is additive: pop it and a ``current``, a ``stale`` and
    an ``unverifiable`` citation render the very same report."""
    graded = {}
    for state, provenance in (
        ("current", _provenance()),
        ("stale", _provenance(deck_hash=OTHER)),
        ("unverifiable", _provenance(deck_hash=None)),
    ):
        directory = tmp_path / state
        directory.mkdir()
        _, item = _grade(directory, _drc(provenance))
        assert item["citation"].pop("deck_drift")["state"] == state
        item["citation"]["file"] = "drc.json"  # each state's own directory
        graded[state] = item

    assert graded["current"] == graded["stale"] == graded["unverifiable"]


# --------------------------------------------------------------------------- #
# --format text
# --------------------------------------------------------------------------- #


def _text(tmp_path, envelope, capsys) -> list[str]:
    manifest = _write(
        tmp_path, "manifest.json", _manifest(_write(tmp_path, "drc.json", envelope))
    )
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    return capsys.readouterr().out.splitlines()


def test_text_prints_a_deck_drift_line_for_a_stale_deck(tmp_path, capsys):
    lines = _text(tmp_path, _drc(_provenance(deck_hash=OTHER)), capsys)

    line = next(line for line in lines if line.startswith("        deck_drift: "))
    assert line == (
        "        deck_drift: stale -- the cited report ran against a deck this klt "
        f"does not ship (cited_deck_content_hash={OTHER}, "
        f"running_deck_content_hash={RUNNING}, cited_klt_version=0.8.0)"
    )
    # Beside the `input:` line it qualifies and above the routine `coverage:`
    # line, under the `cite:` line naming the file.
    at = lines.index(line)
    assert lines[at - 2].startswith("        cite: ")
    assert lines[at - 1].startswith("        input: ")
    assert lines[at + 1].startswith("        coverage: ")
    assert lines.count(line) == 1


@pytest.mark.parametrize(
    "envelope",
    [_drc(), _drc(deck="no_such_deck"), _drc(_provenance(deck_hash=None))],
)
def test_text_prints_nothing_extra_for_a_current_or_unverifiable_deck(
    tmp_path, capsys, envelope
):
    lines = _text(tmp_path, envelope, capsys)

    assert not any(line.startswith("        deck_drift: ") for line in lines)
    assert any(line.startswith("        coverage: ") for line in lines)


# --------------------------------------------------------------------------- #
# A list of per-cell reports (item 3, issue #5031): one citation per member
# --------------------------------------------------------------------------- #


def _list_manifest(*paths) -> dict:
    """Item 3 cited as a list -- one ``klt drc`` report per cell."""
    return {"block": "demo-block", "kind": "analog", "evidence": {"3": list(paths)}}


def _graded_list(tmp_path, *envelopes) -> tuple[dict, list[str]]:
    """The tier report and the written paths for ``envelopes`` cited as item 3's
    list members, in order."""
    paths = [
        _write(tmp_path, f"cell{number}.json", envelope)
        for number, envelope in enumerate(envelopes, start=1)
    ]
    return build_tier_report(_list_manifest(*paths)), paths


def _list_text(tmp_path, capsys, *envelopes) -> tuple[list[str], list[str]]:
    _, paths = _graded_list(tmp_path, *envelopes)
    manifest = _write(tmp_path, "manifest.json", _list_manifest(*paths))
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    return capsys.readouterr().out.splitlines(), paths


def _deck_drift_lines(lines) -> list[str]:
    return [line for line in lines if line.startswith("        deck_drift: ")]


def test_every_list_member_carries_its_own_deck_drift(tmp_path):
    """Each member is its own citation, so each reports its own deck -- a
    ``current`` first member says nothing about the second."""
    report, _ = _graded_list(
        tmp_path, _drc(), _drc(_provenance(deck_hash=OTHER)), _drc()
    )

    item = report["items"][2]
    assert item["status"] == "met"
    assert [member["deck_drift"] for member in item["citations"]] == [
        _entry("current"),
        _entry("stale", cited=OTHER),
        _entry("current"),
    ]
    # `citation` is the first member, and the stale one moves nothing.
    assert item["citation"]["deck_drift"] == _entry("current")
    assert report["t1_met_count"] == 1


def test_text_names_a_stale_member_that_is_not_the_first(tmp_path, capsys):
    """The headline failure for the list form: ``klt drc --check`` on the
    second cell's report exits ``3`` and the text report said nothing, because
    only the first member's citation was rendered."""
    lines, paths = _list_text(
        tmp_path, capsys, _drc(), _drc(_provenance(deck_hash=OTHER)), _drc()
    )

    assert _deck_drift_lines(lines) == [
        f"        deck_drift: stale (member 2 of 3: {paths[1]}) -- the cited "
        "report ran against a deck this klt does not ship "
        f"(cited_deck_content_hash={OTHER}, "
        f"running_deck_content_hash={RUNNING}, cited_klt_version=0.8.0)"
    ]
    assert any(line.startswith("        coverage: ") for line in lines)


def test_text_names_every_stale_member_the_first_included(tmp_path, capsys):
    """One line per stale member, each once -- the first is not printed a
    second time from the item's own ``citation``."""
    lines, paths = _list_text(
        tmp_path,
        capsys,
        _drc(_provenance(deck_hash=OTHER)),
        _drc(),
        _drc(_provenance(deck_hash=OTHER)),
    )

    labels = [line.split(" -- ")[0] for line in _deck_drift_lines(lines)]
    assert labels == [
        f"        deck_drift: stale (member 1 of 3: {paths[0]})",
        f"        deck_drift: stale (member 3 of 3: {paths[2]})",
    ]


def test_text_prints_nothing_for_a_list_of_current_or_unverifiable_members(
    tmp_path, capsys
):
    lines, _ = _list_text(
        tmp_path, capsys, _drc(), _drc(_provenance(deck_hash=None)), _drc()
    )

    assert _deck_drift_lines(lines) == []
    assert any(line.startswith("        coverage: ") for line in lines)


def test_text_of_a_single_member_list_keeps_the_unlabeled_line(tmp_path, capsys):
    """A one-element list is not a multi-member item: its line reads exactly
    as a bare citation's does."""
    lines, _ = _list_text(tmp_path, capsys, _drc(_provenance(deck_hash=OTHER)))

    (line,) = _deck_drift_lines(lines)
    assert line.startswith("        deck_drift: stale -- the cited report ran")
