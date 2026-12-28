"""``klt drc --check`` / ``--check --rerun`` of a ``portable_paths`` report
(issue #8986).

A committed portable report must still verify. Cheap mode resolves its deck
by name (the #5709 fallback) wherever the package is installed; full mode
replays a ``{path, scope}`` negative control or waivers file against the
committed report's own repository and compares the fresh report in the
committed report's path convention, so rewritten fields are not false drift.
The rewrite itself is covered in ``tests/test_drc_portable_paths.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import klayout_tools.drc_report_check as drc_report_check
from helpers.drc_portable_fixtures import (
    PACKAGED_DECK,
    PACKAGED_REFERENCE,
    deck_check,
    drc_argv,
    run,
    run_json,
    setup,
    write_gds,
)
from klayout_tools._provenance import content_hash
from klayout_tools.decks import asap7_rules
from test_drc import _hier_gds, _waiver
from test_drc_klayout_engine import (
    _EDGE_PAIR_RDB,
    _stub_klayout_drc_subprocess,
    _stub_versioned_klayout,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so ``tmp_path`` is the run's repo root (the
    ``tests/test_drc.py`` convention): a ``scope: "repo"`` path in a report
    committed here resolves against it."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    return tmp_path


def _portable_report(tmp_path, monkeypatch, capsys) -> str:
    """A committed portable report over the packaged deck: its ``deck`` is
    ``klayout_tools/decks/asap7.drc``, which names no path on any host."""
    layout, _, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    out = tmp_path / "drc.json"
    _, report = run_json(
        capsys, drc_argv(layout, PACKAGED_DECK, exe, "--portable-paths", "-o", str(out))
    )
    assert report["deck"] == PACKAGED_REFERENCE
    return str(out)


def test_check_matches_a_portable_report_from_another_install(
    tmp_path, monkeypatch, capsys
):
    """The #5709 case: ``--check`` runs where the recorded ``deck`` resolves
    to nothing -- not from the cwd, and not from this install -- so it falls
    back to the packaged deck ``provenance.deck.name`` names, and matches."""
    out = _portable_report(tmp_path, monkeypatch, capsys)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # no ``klayout_tools/decks/`` from here
    relocated = tmp_path / "other-install" / "decks" / "asap7.drc"
    relocated.parent.mkdir(parents=True)
    shutil.copyfile(asap7_rules.DECK_PATH, relocated)
    monkeypatch.setattr(
        drc_report_check, "__file__", str(tmp_path / "other-install" / "rc.py")
    )

    code, result = run_json(capsys, ["drc", "--check", out])

    assert (code, result["status"]) == (0, "match")
    check = deck_check(result)
    assert check["actual"] == content_hash(str(relocated))
    assert "deck_not_found" not in check


def test_rerun_matches_a_portable_report(tmp_path, monkeypatch, capsys):
    """Full mode compares in the committed report's path convention -- the
    fresh report is rewritten the same way, so ``deck`` is not false drift."""
    out = _portable_report(tmp_path, monkeypatch, capsys)

    code, result = run_json(capsys, ["drc", "--check", out, "--rerun"])

    assert (code, result["status"]) == (0, "match")
    assert result["drift"] == []
    assert result["fresh"]["deck"] == PACKAGED_REFERENCE
    assert result["fresh"]["portable_paths"] is True


def test_rerun_of_a_default_report_still_compares_raw_paths(
    tmp_path, monkeypatch, capsys
):
    """Only a portable committed report switches the fresh side's convention."""
    layout, _, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    out = tmp_path / "drc.json"
    _, committed = run_json(
        capsys, drc_argv(layout, PACKAGED_DECK, exe, "-o", str(out))
    )
    assert committed["deck"] == PACKAGED_DECK

    code, result = run_json(capsys, ["drc", "--check", str(out), "--rerun"])

    assert (code, result["status"]) == (0, "match")
    assert result["fresh"]["deck"] == PACKAGED_DECK
    assert "portable_paths" not in result["fresh"]


def test_rerun_places_a_repo_relative_deck_like_any_relative_path(
    tmp_path, monkeypatch, capsys
):
    """A deck inside the layout's repo is recorded repo-relative -- the
    spelling a relative ``--deck-file`` always echoed. ``--check`` anchors a
    relative deck to the cwd, so full mode places it from the repository
    root and needs ``--deck-file`` from anywhere else."""
    layout, deck, exe = setup(tmp_path)
    _stub_versioned_klayout(monkeypatch)
    out = tmp_path / "drc.json"
    _, committed = run_json(
        capsys, drc_argv(layout, deck, exe, "--portable-paths", "-o", str(out))
    )
    assert committed["deck"] == "decks/rules.drc"

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    code, printed = run(capsys, ["drc", "--check", str(out), "--rerun"])
    assert code == 1
    assert "deck not found" in printed
    code, result = run_json(
        capsys, ["drc", "--check", str(out), "--rerun", "--deck-file", deck]
    )
    assert (code, result["status"]) == (0, "match")
    assert result["fresh"]["deck"] == "decks/rules.drc"

    monkeypatch.chdir(tmp_path)  # the repository root places the deck itself
    code, result = run_json(capsys, ["drc", "--check", str(out), "--rerun"])
    assert (code, result["status"]) == (0, "match")


def _portable_negative_control_report(
    tmp_path, monkeypatch, capsys, control: str
) -> str:
    """A committed portable report whose negative control is ``control``."""
    layout, deck, exe = setup(tmp_path)
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EDGE_PAIR_RDB)
    out = tmp_path / "drc.json"
    run_json(
        capsys,
        drc_argv(
            layout,
            deck,
            exe,
            "--portable-paths",
            "--negative-control",
            control,
            "-o",
            str(out),
        ),
    )
    return str(out)


def test_rerun_replays_a_portable_negative_control(tmp_path, monkeypatch, capsys):
    """A ``{path, scope}`` control resolves against the committed report's
    own repo, the way ``file`` does, so full mode still replays it."""
    control = write_gds(tmp_path / "bad.gds")
    out = _portable_negative_control_report(tmp_path, monkeypatch, capsys, control)
    monkeypatch.chdir(tmp_path)  # the design repo's root places the deck below

    code, result = run_json(capsys, ["drc", "--check", out, "--rerun"])

    assert (code, result["status"]) == (0, "match")
    assert result["fresh"]["negative_control"]["file"] == {
        "path": "bad.gds",
        "scope": "repo",
    }


def test_rerun_names_an_external_negative_control(tmp_path, monkeypatch, capsys):
    """``scope: "external"`` records no locatable path: ``--rerun`` refuses
    it by name instead of guessing a file."""
    external = tmp_path.parent / f"{tmp_path.name}-external" / "bad.gds"
    out = _portable_negative_control_report(
        tmp_path, monkeypatch, capsys, write_gds(external)
    )

    code, printed = run(capsys, ["drc", "--check", out, "--rerun"])

    assert code == 1
    assert "which names no path on this host" in printed


# --------------------------------------------------------------------------- #
# A waived curated report (issue #3483)
# --------------------------------------------------------------------------- #


def _waivers(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"waivers": [_waiver()]}), encoding="utf-8")
    return str(path)


def _portable_waived_report(tmp_path, capsys, waivers: str) -> str:
    """A committed portable curated report whose three markers are waived."""
    out = tmp_path / "waived.drc.json"
    _, report = run_json(
        capsys,
        [
            "drc",
            _hier_gds(tmp_path),
            "--deck",
            "sky130",
            "--waivers",
            waivers,
            "--portable-paths",
            "-o",
            str(out),
        ],
    )
    assert (report["status"], report["waived_count"]) == ("clean", 3)
    return str(out)


def _waivers_check(result: dict) -> dict:
    return next(
        check
        for check in result["checks"]
        if check["field"] == "provenance.waivers.content_hash"
    )


def test_check_and_rerun_replay_a_portable_waivers_file(tmp_path, monkeypatch, capsys):
    """``provenance.waivers.file`` is the ``{path, scope}`` envelope, resolved
    against the committed report's own repository the way ``file`` is -- so
    both modes verify it from a directory that is neither the repo root nor
    the producing host's layout."""
    waivers = _waivers(tmp_path / "review" / "waivers.json")
    out = _portable_waived_report(tmp_path, capsys, waivers)
    recorded = {"path": "review/waivers.json", "scope": "repo"}
    committed = json.loads(Path(out).read_text(encoding="utf-8"))
    assert committed["provenance"]["waivers"]["file"] == recorded
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    code, result = run_json(capsys, ["drc", "--check", out])

    assert (code, result["status"]) == (0, "match")
    check = _waivers_check(result)
    assert check["match"] is True
    assert check["actual"] == committed["provenance"]["waivers"]["content_hash"]

    code, result = run_json(capsys, ["drc", "--check", out, "--rerun"])

    assert (code, result["status"]) == (0, "match")
    assert result["fresh"]["waived_count"] == 3
    assert result["fresh"]["provenance"]["waivers"]["file"] == recorded


def test_check_still_rehashes_a_portable_waivers_file(tmp_path, capsys):
    """The envelope resolves to a real file, so an edited waiver is drift and
    never a silently skipped check."""
    waivers = _waivers(tmp_path / "waivers.json")
    out = _portable_waived_report(tmp_path, capsys, waivers)
    Path(waivers).write_text(
        json.dumps({"waivers": [_waiver(justification="edited after sign-off")]}),
        encoding="utf-8",
    )

    code, result = run_json(capsys, ["drc", "--check", out])

    assert (code, result["status"]) == (3, "drifted")
    assert [check["field"] for check in result["checks"] if not check["match"]] == [
        "provenance.waivers.content_hash"
    ]


def test_an_external_waivers_file_is_named_not_guessed(tmp_path, capsys):
    """``scope: "external"`` records no locatable path: cheap mode reports the
    pin it cannot re-hash as drift, full mode refuses it by name instead of
    replaying the run without its waivers."""
    sibling = tmp_path.parent / f"{tmp_path.name}-external" / "waivers.json"
    out = _portable_waived_report(tmp_path, capsys, _waivers(sibling))
    committed = json.loads(Path(out).read_text(encoding="utf-8"))
    assert committed["provenance"]["waivers"]["file"] == {
        "path": None,
        "scope": "external",
    }

    code, result = run_json(capsys, ["drc", "--check", out])

    assert (code, result["status"]) == (3, "drifted")
    check = _waivers_check(result)
    assert (check["actual"], check["match"]) == (None, False)

    code, printed = run(capsys, ["drc", "--check", out, "--rerun"])

    assert code == 1
    assert "recorded provenance.waivers.file names no path on this host" in printed
