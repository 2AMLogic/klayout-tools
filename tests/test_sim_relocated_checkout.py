"""A `.git`-less copy of a checkout under an unrelated repository (#9454).

`klt sim` anchors every `{path, scope}` field on the nearest `.git` above
the request. For a sandbox copy staged at `<repo>/loom-nt/<id>/<run>/`
`baseline/` -- no `.git` of its own, beneath a repository that excludes it
-- that is the unrelated repository, so each field carried the sandbox
prefix under `scope: "repo"` and named nothing in the checkout the report
is committed into. `env_provenance.find_checkout_root` withdraws the root
there (git's own `check-ignore` answer) and the fields report `external`,
identity staying in `sha256`. Real repositories throughout: the bare
`.git`-marked fixture directories the other suites use exercise no index.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import env_provenance, env_provenance_repo, sim
from klayout_tools.sim_list_report import scope_list_outdir

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")

#: The sandbox prefix the issue reports, beneath the unrelated repository.
_SANDBOX = ("loom-nt", "h", "run", "baseline")


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True, timeout=60)


def _repo(path: Path, *, gitignore: str = "loom-nt/\n") -> Path:
    """A real repository with its `.gitignore` committed, so a linked
    worktree of it carries the same rules."""
    path.mkdir()
    _git("-C", str(path), "init", "-q")
    _git("-C", str(path), "config", "user.email", "test@example.com")
    _git("-C", str(path), "config", "user.name", "Test")
    (path / ".gitignore").write_text(gitignore)
    _git("-C", str(path), "add", ".gitignore")
    _git("-C", str(path), "commit", "-qm", "init")
    return path


def _bench(directory: Path) -> Path:
    """A top netlist including one file, and the request that runs it."""
    (directory / "shared.spice").write_text("R1 a b 1k\n")
    (directory / "top.spice").write_text(".include shared.spice\n")
    request = directory / "request.json"
    request.write_text(
        json.dumps(
            {"netlist": "top.spice", "analysis": {"kind": "tran", "args": "1n 1u"}}
        )
    )
    return request


def _relocated(tmp_path: Path) -> tuple[Path, Path]:
    """`(enclosing repo, copy)`: the sandbox layout the issue reports."""
    repo = _repo(tmp_path / "outer")
    baseline = repo.joinpath(*_SANDBOX)
    baseline.mkdir(parents=True)
    return repo, baseline


def test_env_provenance_reexports_the_moved_normalizer():
    """The split-out (`env_provenance_repo.py`) is a move, not a second
    normalizer: every importer of `env_provenance` gets the same object."""
    assert env_provenance.find_repo_root is env_provenance_repo.find_repo_root
    assert env_provenance.repo_root_for is env_provenance_repo.repo_root_for
    assert env_provenance.repo_relative_path is env_provenance_repo.repo_relative_path


def test_relocated_checkout_repo_root_is_the_enclosing_repo(tmp_path):
    """The measured mechanism behind #9454, pinned at the primitive: the
    nearest `.git` is the unrelated repository above the copy, and a path
    rebased on it keeps the sandbox prefix under `scope: "repo"`."""
    repo, baseline = _relocated(tmp_path)
    request = _bench(baseline)

    root = env_provenance.find_repo_root(request.parent)

    assert root == str(repo.resolve())
    assert env_provenance.repo_relative_path(
        baseline / "top.spice", repo_root=root
    ) == {"path": "loom-nt/h/run/baseline/top.spice", "scope": "repo"}


def test_run_sim_report_is_external_from_a_relocated_checkout(tmp_path, monkeypatch):
    """The report is committed into the real checkout, where `loom-nt/...`
    names nothing, so no field may claim `scope: "repo"`. Identity survives:
    each closure entry keeps the `sha256` of the bytes it hashed."""
    _repo_, baseline = _relocated(tmp_path)
    request = _bench(baseline)
    _stub_subprocess_run(monkeypatch)

    report = sim.run_sim(str(request))

    closure = report["environment"]["netlist_closure"]
    assert [(e["scope"], e["path"]) for e in closure] == [("external", None)] * 2
    assert closure[0]["sha256"] == report["environment"]["netlist_sha256"]
    assert closure[1]["sha256"] == hashlib.sha256(b"R1 a b 1k\n").hexdigest()
    assert report["netlist"] == {"path": None, "scope": "external"}


def test_run_sim_report_is_unchanged_in_a_plain_checkout(tmp_path, monkeypatch):
    """The guard must not fire on an ordinary checkout: an untracked,
    un-ignored request (a testbench just written) keeps today's unprefixed
    `scope: "repo"` fields byte for byte."""
    repo = _repo(tmp_path / "repo")
    request = _bench(repo)
    _stub_subprocess_run(monkeypatch)

    report = sim.run_sim(str(request))

    assert report["netlist"] == {"path": "top.spice", "scope": "repo"}
    assert [
        (e["scope"], e["path"]) for e in report["environment"]["netlist_closure"]
    ] == [
        ("repo", "top.spice"),
        ("repo", "shared.spice"),
    ]


def test_excluded_anchor_withdraws_the_root(tmp_path):
    _repo_, baseline = _relocated(tmp_path)

    root = env_provenance.find_checkout_root(baseline)

    assert root is env_provenance_repo.NO_REPO_ROOT
    assert env_provenance.repo_relative_path(
        baseline / "top.spice", repo_root=root
    ) == {
        "path": None,
        "scope": "external",
    }


def test_unexcluded_anchor_keeps_the_root(tmp_path):
    repo = _repo(tmp_path / "repo")
    (repo / "sim").mkdir()

    assert env_provenance.find_checkout_root(repo / "sim") == str(repo.resolve())
    assert env_provenance.find_checkout_root(repo) == str(repo.resolve())


def test_tracked_content_under_an_ignored_prefix_keeps_the_root(tmp_path):
    """git does not name a directory as ignored once it holds tracked
    content, so a forced add beneath the sandbox prefix is still that
    repository's own checkout."""
    repo = _repo(tmp_path / "repo")
    gen = repo / "loom-nt" / "gen"
    gen.mkdir(parents=True)
    (gen / "tb.json").write_text("{}")
    _git("-C", str(repo), "add", "-f", "loom-nt/gen/tb.json")

    assert env_provenance.find_checkout_root(gen) == str(repo.resolve())


def test_no_git_ancestry_is_none_so_paths_still_derive_their_own_root(tmp_path):
    """``None`` -- not the sentinel -- when no repository is found at all,
    so a netlist inside some repository keeps its own ``scope: "repo"`` path
    exactly as before."""
    plain = tmp_path / "plain"
    plain.mkdir()
    repo = _repo(tmp_path / "repo")

    root = env_provenance.find_checkout_root(plain)

    assert root is None
    assert env_provenance.repo_relative_path(repo / "top.spice", repo_root=root) == {
        "path": "top.spice",
        "scope": "repo",
    }


def test_bare_git_directory_keeps_the_root(tmp_path):
    """A `.git` entry with no repository behind it: git cannot answer, so
    nothing changes -- the fixture shape every other suite relies on."""
    root = tmp_path / "canary"
    (root / ".git").mkdir(parents=True)

    assert env_provenance.find_checkout_root(root) == str(root.resolve())


def test_git_unavailable_keeps_the_root(tmp_path, monkeypatch):
    repo, baseline = _relocated(tmp_path)
    monkeypatch.setattr(env_provenance_repo, "_git_stdout", lambda cwd, *args: None)

    assert env_provenance.find_checkout_root(baseline) == str(repo.resolve())


def test_linked_worktree_is_its_own_checkout(tmp_path):
    repo = _repo(tmp_path / "repo")
    worktree = tmp_path / "wt"
    _git("-C", str(repo), "worktree", "add", "-q", str(worktree), "-b", "wt")
    (worktree / "sim").mkdir()
    (worktree / "loom-nt" / "b").mkdir(parents=True)

    assert env_provenance.find_checkout_root(worktree / "sim") == str(
        worktree.resolve()
    )
    assert (
        env_provenance.find_checkout_root(worktree / "loom-nt" / "b")
        is env_provenance_repo.NO_REPO_ROOT
    )


def test_scope_list_outdir_follows_the_same_root(tmp_path):
    """The deck-list / command-list report's `outdir` is normalised against
    the same checkout (#9226), so a relocated request withdraws its
    `scope: "repo"` too."""
    repo, baseline = _relocated(tmp_path)
    (repo / "sim").mkdir()

    def scoped(request_dir: Path) -> dict[str, object]:
        outdir = request_dir / ".klt" / "sim"
        return scope_list_outdir(
            {"outdir": str(outdir)}, str(outdir), str(request_dir)
        )["outdir"]

    assert scoped(repo / "sim") == {"path": "sim/.klt/sim", "scope": "repo"}
    assert scoped(baseline) == {"path": None, "scope": "external"}
