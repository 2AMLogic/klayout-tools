"""Paths git excludes, and a `.git`-less copy under an unrelated repository.

`klt sim` anchors every `{path, scope}` field on the nearest `.git` above
the request. For a sandbox copy staged at `<repo>/loom-nt/<id>/<run>/`
`baseline/` -- no `.git` of its own, beneath a repository that excludes it
-- that is the unrelated repository, so each field carried the sandbox
prefix under `scope: "repo"` and named nothing in the checkout the report
is committed into (#9454). `env_provenance.find_checkout_root` asks git
(`check-ignore`) about each path, and an excluded one reports `external`,
identity staying in `sha256`. The decision is per path (#9460): a tracked
file the same run includes from outside the excluded directory keeps
`scope: "repo"`. Real repositories throughout: the bare `.git`-marked
fixture directories the other suites use exercise no index.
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


def _scratch_repo(path: Path) -> Path:
    """The #9460 layout: `scratch/` ignored, `design/dut.spice` committed, and
    an untracked `scratch/top.spice` that includes it."""
    repo = _repo(path, gitignore="scratch/\n")
    (repo / "design").mkdir()
    (repo / "design" / "dut.spice").write_text("R1 a b 1k\n")
    _git("-C", str(repo), "add", "design/dut.spice")
    _git("-C", str(repo), "commit", "-qm", "design")
    (repo / "scratch").mkdir()
    (repo / "scratch" / "top.spice").write_text(".include ../design/dut.spice\n")
    return repo


def _scratch_request(
    repo: Path, includes: tuple[str, ...] | list[str] = ("../design/dut.spice",)
) -> Path:
    """A request in `scratch/` over a top netlist `.include`-ing `includes`."""
    (repo / "scratch" / "top.spice").write_text(
        "".join(f".include {name}\n" for name in includes)
    )
    request = repo / "scratch" / "request.json"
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


def test_excluded_path_is_external_and_its_anchor_withdraws_outputs(tmp_path):
    """The root is kept (it is the nearest repository); git's verdict is
    asked per path, and an *output* follows the anchor instead."""
    repo, baseline = _relocated(tmp_path)
    (baseline / "top.spice").write_text("R1 a b 1k\n")
    (repo / "sim.spice").write_text("R1 a b 1k\n")

    root = env_provenance.find_checkout_root(baseline)

    assert root == str(repo.resolve())
    assert env_provenance.repo_relative_path(
        baseline / "top.spice", repo_root=root
    ) == {"path": None, "scope": "external"}
    assert env_provenance.repo_relative_path(repo / "sim.spice", repo_root=root) == {
        "path": "sim.spice",
        "scope": "repo",
    }
    assert env_provenance_repo.output_root(root) is env_provenance_repo.NO_REPO_ROOT


def test_output_root_keeps_an_ignored_artifacts_directory_in_a_plain_checkout(
    tmp_path,
):
    """`.klt/` -- the default artifacts directory -- is ignored by convention.
    An input there is `external`, but the run's own `outdir` / checkpoint keep
    their handle: the anchor, not the output's own ignore status, decides."""
    repo = _repo(tmp_path / "repo", gitignore=".klt/\n")
    (repo / "sim" / ".klt" / "sim").mkdir(parents=True)
    root = env_provenance.find_checkout_root(repo / "sim")
    artifacts = repo / "sim" / ".klt" / "sim"

    assert env_provenance.repo_relative_path(artifacts, repo_root=root) == {
        "path": None,
        "scope": "external",
    }
    outputs = env_provenance_repo.output_root(root)
    assert outputs == str(repo.resolve())
    assert env_provenance.repo_relative_path(artifacts, repo_root=outputs) == {
        "path": "sim/.klt/sim",
        "scope": "repo",
    }
    assert env_provenance_repo.output_root(None) is None
    assert env_provenance_repo.output_root("/plain") == "/plain"


def test_tracked_file_beside_an_ignored_request_keeps_scope_repo(tmp_path):
    """The #9460 repro, at the primitive: `scratch/` is ignored, `design/` is
    committed. Each path gets its own answer under one root."""
    repo = _scratch_repo(tmp_path / "repo")
    root = env_provenance.find_checkout_root(repo / "scratch")

    assert env_provenance.repo_relative_path(
        repo / "design" / "dut.spice", repo_root=root
    ) == {"path": "design/dut.spice", "scope": "repo"}
    assert env_provenance.repo_relative_path(
        repo / "scratch" / "top.spice", repo_root=root
    ) == {"path": None, "scope": "external"}


def test_run_sim_reports_each_closure_entry_by_its_own_exclusion(tmp_path, monkeypatch):
    """The issue's repro end to end: the ignored request and the netlist it
    runs are `external`; the committed file it `.include`s from outside the
    ignored directory is still a `repo` path, with its own `sha256`."""
    repo = _scratch_repo(tmp_path / "repo")
    request = _scratch_request(repo)
    _stub_subprocess_run(monkeypatch)

    report = sim.run_sim(str(request))

    assert report["netlist"] == {"path": None, "scope": "external"}
    closure = report["environment"]["netlist_closure"]
    assert [(e["scope"], e["path"]) for e in closure] == [
        ("external", None),
        ("repo", "design/dut.spice"),
    ]
    assert closure[1]["sha256"] == hashlib.sha256(b"R1 a b 1k\n").hexdigest()


def test_force_added_file_under_an_ignored_directory_is_a_repo_path(tmp_path):
    """git never names tracked content "ignored", so a force-added file
    beneath the ignored prefix is that repository's own file."""
    repo = _scratch_repo(tmp_path / "repo")
    (repo / "scratch" / "pinned.spice").write_text("R2 a b 1k\n")
    _git("-C", str(repo), "add", "-f", "scratch/pinned.spice")
    root = env_provenance.find_checkout_root(repo / "scratch")

    assert env_provenance.repo_relative_path(
        repo / "scratch" / "pinned.spice", repo_root=root
    ) == {"path": "scratch/pinned.spice", "scope": "repo"}
    assert env_provenance.repo_relative_path(
        repo / "scratch" / "top.spice", repo_root=root
    ) == {"path": None, "scope": "external"}


def test_tracked_request_directory_keeps_its_ignored_siblings_external(tmp_path):
    """The request directory is tracked, yet an ignored file beside the
    request is still `external`: the verdict is the path's, not the anchor's."""
    repo = _repo(tmp_path / "repo", gitignore="*.gen.spice\n")
    (repo / "tb.spice").write_text("R1 a b 1k\n")
    (repo / "tb.gen.spice").write_text("R2 a b 1k\n")
    _git("-C", str(repo), "add", "tb.spice")
    root = env_provenance.find_checkout_root(repo)

    assert env_provenance.repo_relative_path(repo / "tb.spice", repo_root=root) == {
        "path": "tb.spice",
        "scope": "repo",
    }
    assert env_provenance.repo_relative_path(repo / "tb.gen.spice", repo_root=root) == {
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
    repository's own checkout -- outputs there keep the root too."""
    repo = _repo(tmp_path / "repo")
    gen = repo / "loom-nt" / "gen"
    gen.mkdir(parents=True)
    (gen / "tb.json").write_text("{}")
    _git("-C", str(repo), "add", "-f", "loom-nt/gen/tb.json")
    root = env_provenance.find_checkout_root(gen)

    assert root == str(repo.resolve())
    assert env_provenance_repo.output_root(root) == str(repo.resolve())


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
    """Fail open: with no git, nothing is excluded -- paths and outputs keep
    the root -- and the missing binary is asked about once, not per path."""
    repo, baseline = _relocated(tmp_path)
    attempts: list[object] = []

    def no_git(cmd, *args, **kwargs):
        attempts.append(cmd)
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", no_git)
    root = env_provenance.find_checkout_root(baseline)

    assert root == str(repo.resolve())
    assert env_provenance_repo.output_root(root) == str(repo.resolve())
    for name in ("a.spice", "b.spice"):
        assert env_provenance.repo_relative_path(baseline / name, repo_root=root) == {
            "path": f"loom-nt/h/run/baseline/{name}",
            "scope": "repo",
        }
    assert len(attempts) == 1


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
        env_provenance_repo.output_root(
            env_provenance.find_checkout_root(worktree / "loom-nt" / "b")
        )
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
