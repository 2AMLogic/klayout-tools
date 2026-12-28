"""`klt signoff --manifest` never grades a Git-ignored include (issue #10246).

A `klt sim --closure-ignored-paths` report names an include Git ignores as
`{path, scope: "repo-ignored", sha256}`. The path makes the gap attributable;
it must not make the bytes gradeable. A grade is a function of the commit,
and the report itself records that the commit does not carry this file -- so
the include is `unverifiable` (`reason: "ignored"`) wherever the grade runs:
on the host that still has the file, after it was edited, in a clone that
never had it, and over a tree with no git to ask.

The closure under test comes from the real writer
(`sim_staging.netlist_closure` under the opt-in) over a real repository.
"""

from __future__ import annotations

import shutil

import pytest

from klayout_tools import env_provenance, sim_staging
from klayout_tools.signoff_sim_closure import check_sim_closure
from klayout_tools.sim_closure_paths import SCOPE_REPO_IGNORED, recording_ignored_paths
from test_signoff_input_index_basis import _git, _git_checkout
from test_signoff_sim_closure import _cited, _grade, _sim_report

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")

_SUB = ".subckt divider in out\nR1 in out 1k\nR2 out 0 1k\n.ends\n"
_ROW = {"path": "generated/sub.spice", "reason": "ignored"}


def _checkout(tmp_path):
    """A committed `deck.spice` including `generated/sub.spice`, which the
    repository ignores, plus the closure an opted-in run records for it."""
    repo = _git_checkout(tmp_path, gitignore="generated/\n")
    (repo / "deck.spice").write_text(".include generated/sub.spice\nV1 in 0 1.8\n")
    _git(repo, "add", "deck.spice")
    _git(repo, "commit", "-qm", "deck")
    (repo / "generated").mkdir()
    (repo / "generated" / "sub.spice").write_text(_SUB)
    with recording_ignored_paths(True):
        closure = sim_staging.netlist_closure(
            {},
            str(repo / "deck.spice"),
            repo_root=env_provenance.find_checkout_root(repo),
        )
    assert [(e["path"], e["scope"]) for e in closure] == [
        ("deck.spice", "repo"),
        ("generated/sub.spice", SCOPE_REPO_IGNORED),
    ]
    return repo, closure


def _block(repo, closure):
    return _cited(_grade(_sim_report(repo, closure=closure), repo))["sim_closure"]


def test_present_ignored_include_is_named_and_never_verified(tmp_path):
    """The file is there with exactly the recorded bytes -- on the producing
    host. It is still not `verified`: the row names it and says why."""
    repo, closure = _checkout(tmp_path)

    item = _grade(_sim_report(repo, closure=closure), repo)

    citation = _cited(item)
    assert citation["input_verified"] is True  # the tracked top deck re-hashed
    assert citation["sim_closure"] == {
        "status": "partial",
        "includes": 1,
        "stale": [],
        "unverifiable": [_ROW],
    }


def test_the_grade_is_the_same_whatever_the_working_tree_holds(tmp_path):
    """Edited, or absent as in a fresh clone: the ignored bytes are never
    read, so they can turn the include neither `stale` nor `verified`."""
    repo, closure = _checkout(tmp_path)
    present = _block(repo, closure)

    (repo / "generated" / "sub.spice").write_text(_SUB.replace("1k", "2k"))
    edited = _block(repo, closure)
    shutil.rmtree(repo / "generated")
    absent = _block(repo, closure)

    assert present == edited == absent
    assert absent["unverifiable"] == [_ROW] and absent["stale"] == []


def test_a_tree_with_no_git_does_not_fall_back_to_hashing_the_file(tmp_path):
    """Without an index to ask, signoff keeps its filesystem-presence
    behaviour for an ordinary include -- and would hash this one too. The
    recorded scope decides first, so the bytes are still not counted."""
    repo, closure = _checkout(tmp_path)
    plain = tmp_path / "plain"
    shutil.copytree(repo, plain, ignore=shutil.ignore_patterns(".git"))
    envelope = {"environment": {"netlist_closure": closure}}

    block = check_sim_closure(envelope, str(plain / "sim.json"), plain)

    assert block["status"] == "partial"
    assert block["unverifiable"] == [_ROW]
    # The control: the same bytes recorded as an ordinary `repo` include are
    # hashed and verified there, so the scope is what withheld the verdict.
    as_repo = [closure[0], {**closure[1], "scope": "repo"}]
    control = check_sim_closure(
        {"environment": {"netlist_closure": as_repo}}, str(plain / "sim.json"), plain
    )
    assert control["status"] == "verified"
