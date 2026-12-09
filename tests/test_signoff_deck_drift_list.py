"""A list of per-cell reports cited for item 3: one ``deck_drift`` per member
(issues #9550, #5031).

Item 3 may cite a list -- one ``klt drc`` report per cell -- and each member is
its own citation, so each carries its own ``deck_drift``. The tier report's
``citation`` is only the first member's, so the text report has to reach the
members for a stale deck on any other cell to be named at all (``klt drc
--check`` on that cell's report exits ``3``). The per-state cases for a single
report are in ``test_signoff_deck_drift.py``, whose fixtures these cases import
(the same cross-module pattern ``test_signoff_deck_drift_check.py`` uses);
how ``klt signoff --check`` treats the list form is covered in that module.
"""

from __future__ import annotations

from klayout_tools.cli import main
from test_signoff_deck_drift import (
    OTHER,
    RUNNING,
    _drc,
    _entry,
    _graded_list,
    _list_manifest,
    _provenance,
    _write,
)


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
