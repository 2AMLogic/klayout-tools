"""One git call for the closure, and git that will not or cannot answer (#9460).

`CheckoutRoot` asks git about each path a report echoes (see
`test_sim_relocated_checkout.py` for what the answers mean). Here: the closure
is asked about in one batched `check-ignore --stdin` whatever its size; a path
git cannot rule on (a submodule's) does not cost the rest their answer; and a
`.git` marker with no repository, or a repository git refuses outright, costs
no more than one probe -- fail open, nothing excluded. Real repositories
throughout.
"""

from __future__ import annotations

import copy
import pickle
import shutil
import subprocess

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import env_provenance, env_provenance_repo, sim
from test_sim_relocated_checkout import _git, _repo, _scratch_repo, _scratch_request

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")


def _count_check_ignore(monkeypatch) -> list[list[str]]:
    """Record every `git check-ignore` the run spawns (after any stub)."""
    calls: list[list[str]] = []
    previous = subprocess.run

    def counting(cmd, *args, **kwargs):
        if "check-ignore" in cmd:
            calls.append(list(cmd))
        return previous(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting)
    return calls


@pytest.mark.parametrize("includes", [2, 40])
def test_exclusion_lookup_is_batched_whatever_the_closure_size(
    tmp_path, monkeypatch, includes
):
    """One `check-ignore --stdin` for the include closure, not one per
    entry: the call count does not grow with the closure."""
    repo = _scratch_repo(tmp_path / "repo")
    (repo / "design" / "lib").mkdir()
    names = [f"lib/m{n}.spice" for n in range(includes)]
    for name in names:
        (repo / "design" / name).write_text("R1 a b 1k\n")
    request = _scratch_request(
        repo, includes=["../design/dut.spice", *("../design/" + n for n in names)]
    )
    _stub_subprocess_run(monkeypatch)
    calls = _count_check_ignore(monkeypatch)

    report = sim.run_sim(str(request))

    assert len(report["environment"]["netlist_closure"]) == includes + 2
    assert all("--stdin" in call and "-z" in call for call in calls)
    assert len(calls) <= 2, calls


def test_a_path_git_cannot_rule_on_does_not_cost_the_rest_their_answer(tmp_path):
    """A file inside a submodule makes git refuse the whole batch (exit 128).
    The batch is bisected, so the ignored sibling is still `external` and the
    submodule's own file keeps today's `repo` answer."""
    sub = _repo(tmp_path / "sub", gitignore="")
    (sub / "models.spice").write_text("M1 a b c d nmos\n")
    _git("-C", str(sub), "add", "models.spice")
    _git("-C", str(sub), "commit", "-qm", "models")
    repo = _scratch_repo(tmp_path / "repo")
    _git(
        "-C",
        str(repo),
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(sub),
        "vendor/sub",
    )
    root = env_provenance.find_checkout_root(repo / "scratch")
    paths = [
        repo / "design" / "dut.spice",
        repo / "vendor" / "sub" / "models.spice",
        repo / "scratch" / "top.spice",
    ]

    env_provenance_repo.prime_exclusions(root, paths)

    assert [root.excludes(path) for path in paths] == [False, False, True]


def test_bare_git_marker_never_spawns_git(tmp_path, monkeypatch):
    """A `.git` entry with no repository behind it (the fixture shape other
    suites use, often beside a strict `subprocess.run` double) is never put
    to git at all -- and nothing under it is excluded."""
    root_dir = tmp_path / "canary"
    (root_dir / ".git").mkdir(parents=True)
    paths = [root_dir / f"f{n}.spice" for n in range(16)]
    calls = _count_check_ignore(monkeypatch)
    root = env_provenance.find_checkout_root(root_dir)

    env_provenance_repo.prime_exclusions(root, paths)

    assert not any(root.excludes(path) for path in paths)
    assert calls == []


def test_a_repository_git_refuses_outright_costs_one_probe_not_one_per_path(
    tmp_path, monkeypatch
):
    """A repository git will not open at all (a corrupt `HEAD` here; an
    ownership refusal in the field) exits 128 for every batch. That is told
    apart from a path-level refusal by one `rev-parse`, so the paths are not
    bisected into a call each -- and nothing is excluded."""
    repo = _repo(tmp_path / "repo")
    (repo / ".git" / "HEAD").write_text("garbage\n")
    paths = [repo / f"f{n}.spice" for n in range(16)]
    spawned: list[list[str]] = []
    previous = subprocess.run

    def recording(cmd, *args, **kwargs):
        spawned.append(list(cmd))
        return previous(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    root = env_provenance.find_checkout_root(repo)

    env_provenance_repo.prime_exclusions(root, paths)

    assert not any(root.excludes(path) for path in paths)
    assert len(spawned) == 2  # the refused batch, then the `rev-parse` probe


def test_checkout_root_survives_copy_and_pickle(tmp_path):
    """The root is a `str` carrying a lock and a cache; neither may break a
    deep copy or a pickle, and the copy starts with no stale verdicts."""
    repo = _scratch_repo(tmp_path / "repo")
    root = env_provenance.find_checkout_root(repo / "scratch")
    assert root.excludes(repo / "scratch" / "top.spice")

    clone = copy.deepcopy(root)  # the same `__reduce__` a pickle round trip uses

    assert pickle.dumps(root)
    assert clone == root
    assert isinstance(clone, env_provenance_repo.CheckoutRoot)
    assert clone.excludes(repo / "scratch" / "top.spice")
    assert not clone.excludes(repo / "design" / "dut.spice")
