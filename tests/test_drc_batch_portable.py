"""``klt drc --backend batch --portable-paths`` (issue #9007): the field is
applied on the caller, never sent to the runner.

The runner's extracted tree has no repository, so a rewrite there could only
collapse a deck to its basename and could not touch the caller's own
``environment.remote.batch_root``. Here the executing fake runner of
``tests/test_drc_batch.py`` shows the runner's ``request.json`` without the
field, while the collected report carries the same portable forms a local
``--portable-paths`` run writes and lints clean. Split from that file, whose
``repo`` / ``fake`` fixtures this shares, so it stays under the 500-line
ratchet.
"""

from __future__ import annotations

import json

import pytest

from helpers.drc_portable_fixtures import lint, scripted_klayout_exe, write_deck
from klayout_tools import env_provenance as ep
from klayout_tools.drc import REQUEST_SCHEMA
from test_drc_batch import _argv, _git, _run
from test_drc_batch import fake as fake
from test_drc_batch import repo as repo
from test_drc_klayout_engine import _EDGE_PAIR_RDB

_DECK = "decks/rules.drc"


def _batch_argv(repo, name: str, *extra: str) -> list[str]:
    return _argv(repo / "layout" / name, "--backend", "batch", *extra)


def _local_argv(repo, name: str, *extra: str) -> list[str]:
    return _argv(repo / "layout" / name, *extra)


def _native(repo, *extra: str) -> list[str]:
    """``--engine klayout --deck-file <a deck tracked in the repo>``."""
    return ["--engine", "klayout", "--deck-file", str(repo / _DECK), *extra]


def _tracked_deck(repo) -> None:
    (repo / "decks").mkdir(exist_ok=True)
    write_deck(repo / "decks" / "rules.drc")
    _git(repo, "add", _DECK)


def _assert_portable_batch_report(fake, capsys, report: dict, out) -> None:
    """Rewritten on the caller, not the runner: the runner's request has no
    such field, ``batch_root`` is the ``{path, scope}`` envelope of the very
    checkout that was uploaded, and neither the report nor its ``-o`` copy
    holds an absolute host path."""
    assert report["portable_paths"] is True
    assert "portable_paths" not in fake.runner_requests[-1]
    assert report["environment"]["remote"]["batch_root"] == {
        "path": ".",
        "scope": "repo",
    }
    assert json.loads(out.read_text(encoding="utf-8")) == report
    assert ep.find_absolute_path_fields(report) == []
    code, linted = lint(capsys, str(out))
    assert code == 0, linted
    assert linted["finding_count"] == 0


@pytest.fixture
def scripted_klayout(tmp_path, monkeypatch) -> str:
    """A runnable stand-in the runner resolves for itself, as a real one
    would: ``klayout_binary`` is refused on the batch path, so the override
    travels as the environment rather than a request field. The real
    ``subprocess.run`` throughout -- the batch path shells out to git."""
    exe = scripted_klayout_exe(tmp_path / "runner-tools" / "klayout", _EDGE_PAIR_RDB)
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", exe)
    return exe


def test_flag_is_applied_on_the_caller_and_the_report_lints_clean(
    repo, fake, capsys, tmp_path
) -> None:
    """The issue's case: curated engine, where ``batch_root`` is the only
    finding a ``--portable-paths`` batch report used to keep."""
    out = tmp_path / "drc.json"

    rc, report = _run(
        capsys,
        _batch_argv(
            repo, "neg-drc.gds", "--portable-paths", "--format", "json", "-o", str(out)
        ),
    )

    assert rc == 3, report  # the negative fixture still reports its violation
    assert report["violation_count"] == 1
    assert fake.runner_requests[-1]["file"] == "layout/neg-drc.gds"
    _assert_portable_batch_report(fake, capsys, report, out)


@pytest.mark.parametrize("form", ["file", "inline"])
def test_request_field_is_applied_on_the_caller_too(
    repo, fake, capsys, tmp_path, form
) -> None:
    layout = repo / "layout" / "neg-drc.gds"
    body = {
        "schema": REQUEST_SCHEMA,
        # A file document resolves its paths against its own directory; the
        # inline form against the cwd, so it names the layout absolutely.
        "file": "layout/neg-drc.gds" if form == "file" else str(layout),
        "deck": "sky130",
        "pdk": "sky130A",
        "portable_paths": True,
        "output": str(tmp_path / "drc.json"),  # the other caller-side field
    }
    if form == "file":
        doc = repo / "drc.json"
        doc.write_text(json.dumps(body), encoding="utf-8")
        target = str(doc)
    else:
        target = json.dumps(body)

    rc, report = _run(capsys, ["drc", target, "--backend", "batch", "--format", "json"])

    assert rc == 3, report
    assert fake.runner_requests[-1]["file"] == "layout/neg-drc.gds"
    assert not {"portable_paths", "output"} & set(fake.runner_requests[-1])
    _assert_portable_batch_report(fake, capsys, report, tmp_path / "drc.json")


def test_portable_deck_is_repo_relative_as_a_local_run_writes_it(
    repo, fake, capsys, tmp_path, scripted_klayout
) -> None:
    """Runner-side, with no repository to anchor on, this deck collapsed to
    its basename; caller-side it is the path a local run writes."""
    _tracked_deck(repo)
    out = tmp_path / "drc.json"

    local_rc, local = _run(
        capsys,
        _local_argv(
            repo,
            "reference.gds",
            *_native(repo, "--portable-paths"),
            "--format",
            "json",
        ),
    )
    batch_rc, batch = _run(
        capsys,
        _batch_argv(
            repo,
            "reference.gds",
            *_native(repo, "--portable-paths", "--format", "json", "-o", str(out)),
        ),
    )

    assert local_rc == batch_rc == 3
    assert fake.runner_requests[-1]["deck_file"] == _DECK  # sent root-relative
    assert local["deck"] == batch["deck"] == _DECK
    assert batch["environment"]["klayout_binary"] == "klayout"
    assert batch["file"] == {"path": None, "scope": "external"}  # every batch report
    _assert_portable_batch_report(fake, capsys, batch, out)


def test_default_batch_report_is_unchanged(
    repo, fake, capsys, scripted_klayout
) -> None:
    """Without the field nothing moves: the runner's report as collected,
    its host paths -- the re-rooted deck, the runner's binary, ``batch_root``
    -- still what the lint reports."""
    _tracked_deck(repo)

    rc, report = _run(
        capsys, _batch_argv(repo, "reference.gds", *_native(repo, "--format", "json"))
    )

    assert rc == 3, report
    assert "portable_paths" not in report
    assert "portable_paths" not in fake.runner_requests[-1]
    batch_root = report["environment"]["remote"]["batch_root"]
    assert batch_root == str(repo)
    assert report["deck"] == f"{batch_root}/{_DECK}"  # re-rooted, not made relative
    assert [finding["field"] for finding in ep.find_absolute_path_fields(report)] == [
        "deck",
        "environment.klayout_binary",
        "environment.remote.batch_root",
    ]
