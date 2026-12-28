"""`find_ihp_sg13g2()` finds the shared checkout from any Loom worktree layout.

Regression for issue #7327: the discovery previously gated the
shared-checkout fallback on the worktree's parent directory being named
``worktrees``, so nested Loom layouts (``.loom/worktrees/<repo>/pr-<N>``)
silently lost IHP vendor-comparison coverage, and a relative
``$KLT_IHP_SG13G2_ROOT`` stayed relative. Filesystem-only checks against a
real ``git worktree add`` -- no IHP PDK install or ngspice is needed, and
every assertion names which candidate must win.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.ihp_sg13g2_root import (
    CORNER_MOS_LIB,
    OSDI_MODEL,
    STDCELL_LIB,
    VARIANT,
    find_ihp_sg13g2,
    find_sg13g2_maximal_deck,
)
from helpers.pdk_install_fixtures import scrub_pdk_search_space
from klayout_tools import pdk


@pytest.fixture(autouse=True)
def isolate_host_pdks(monkeypatch):
    monkeypatch.delenv("KLT_IHP_SG13G2_ROOT", raising=False)
    scrub_pdk_search_space(monkeypatch)


def _git(cwd: Path, *args: str) -> None:
    identity = ["-c", "user.name=klt", "-c", "user.email=klt@example.invalid"]
    subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)


def _install(root: Path, *, with_model: bool = True) -> Path:
    """Lay down a fake IHP variant at ``root``; complete unless ``with_model``."""
    (root / STDCELL_LIB).mkdir(parents=True, exist_ok=True)
    corner = root / CORNER_MOS_LIB
    corner.parent.mkdir(parents=True, exist_ok=True)
    corner.touch()
    if with_model:
        model = root / OSDI_MODEL
        model.parent.mkdir(parents=True, exist_ok=True)
        model.touch()
    return root


@pytest.fixture
def main_checkout(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("requires git")
    main_repo = tmp_path / "main"
    main_repo.mkdir()
    _git(main_repo, "init", "-q")
    _git(main_repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "init")
    return main_repo


@pytest.mark.parametrize(
    "layout", [".loom/worktrees/worker", ".loom/worktrees/repo/pr-7327"]
)
def test_discovery_in_a_loom_worktree_finds_the_shared_checkout(main_checkout, layout):
    repo = main_checkout / layout
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _install(main_checkout / VARIANT)
    # The worktree's own pdks/ is absent: only the shared candidate is complete.
    assert find_ihp_sg13g2(repo) == shared


def test_the_worktrees_own_complete_pdks_wins_over_the_shared_one(main_checkout):
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    _install(main_checkout / VARIANT)
    local = _install(repo / VARIANT)
    assert find_ihp_sg13g2(repo) == local


def test_an_incomplete_local_install_falls_back_to_the_shared_one(main_checkout):
    repo = main_checkout / ".loom/worktrees/repo/pr-7327"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _install(main_checkout / VARIANT)
    _install(repo / VARIANT, with_model=False)  # missing psp103.osdi
    assert find_ihp_sg13g2(repo) == shared


def test_an_incomplete_override_falls_through_to_the_other_candidates(
    main_checkout, monkeypatch, tmp_path
):
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _install(main_checkout / VARIANT)
    monkeypatch.setenv("KLT_IHP_SG13G2_ROOT", str(tmp_path / "incomplete"))
    assert find_ihp_sg13g2(repo) == shared


def test_a_relative_override_resolves_against_the_cwd(main_checkout, monkeypatch):
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _install(main_checkout / VARIANT)
    monkeypatch.chdir(main_checkout)
    monkeypatch.setenv("KLT_IHP_SG13G2_ROOT", str(VARIANT))
    found = find_ihp_sg13g2(repo)
    assert found is not None and found.is_absolute()
    assert found == shared


def test_without_git_discovery_uses_the_active_checkout(main_checkout, monkeypatch):
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _install(main_checkout / VARIANT)
    assert find_ihp_sg13g2(repo) == shared

    monkeypatch.setenv("PATH", "")
    assert find_ihp_sg13g2(repo) is None


def test_without_git_discovery_finds_only_an_installed_local_variant(
    tmp_path, monkeypatch
):
    repo = tmp_path / "checkout"
    local = _install(repo / VARIANT)
    monkeypatch.setenv("PATH", "")  # no git: nothing names a shared checkout
    assert find_ihp_sg13g2(repo) == local
    assert find_ihp_sg13g2(tmp_path / "elsewhere") is None


def test_model_only_override_and_incomplete_corner_fall_back(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    vendor = _install(checkout / VARIANT)
    model_only = _install(tmp_path / "models")
    (model_only / STDCELL_LIB).rmdir()
    monkeypatch.setenv("KLT_IHP_SG13G2_ROOT", str(model_only))
    assert find_ihp_sg13g2(checkout) == vendor
    assert find_ihp_sg13g2(checkout, require_stdcell=False) == model_only
    (model_only / CORNER_MOS_LIB).unlink()
    assert find_ihp_sg13g2(checkout, require_stdcell=False) == vendor


def test_model_only_shared_checkout_requires_git_metadata(main_checkout, monkeypatch):
    monkeypatch.delenv("KLT_IHP_SG13G2_ROOT", raising=False)
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _install(main_checkout / VARIANT)
    (shared / STDCELL_LIB).rmdir()
    assert find_ihp_sg13g2(repo, require_stdcell=False) == shared

    monkeypatch.setenv("PATH", "")
    assert find_ihp_sg13g2(repo, require_stdcell=False) is None


def test_shared_prefix_follows_override_and_both_checkouts(
    main_checkout, tmp_path, monkeypatch
):
    repo = tmp_path / "worktree"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    prefix = tmp_path / "share/pdk"
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [str(prefix)])
    monkeypatch.setenv("PDK", "ihp-sg13cmos5l")
    _install(prefix / "ihp-sg13cmos5l")
    host = _install(prefix / "ihp-sg13g2")
    main = _install(main_checkout / VARIANT)
    local = _install(repo / VARIANT)
    override = _install(tmp_path / "override")
    monkeypatch.setenv("KLT_IHP_SG13G2_ROOT", str(override))

    for expected in (override, local, main, host):
        assert find_ihp_sg13g2(repo) == expected
        (expected / OSDI_MODEL).unlink()
    assert find_ihp_sg13g2(repo) is None


def test_maximal_deck_skips_models_only_root_for_deck_only_shared_install(
    tmp_path, monkeypatch
):
    repo = tmp_path / "checkout"
    repo.mkdir()
    models = _install(tmp_path / "models" / "ihp-sg13g2")
    monkeypatch.setenv("PDK_ROOT", str(models))  # Flat install, searched first.
    prefix = tmp_path / "share/pdk"
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [str(prefix)])
    deck_path = Path("libs.tech/klayout/tech/drc/rule_decks/sg13g2_maximal.drc")
    deck = prefix / "ihp-sg13g2" / deck_path
    deck.parent.mkdir(parents=True)
    deck.touch()

    assert find_ihp_sg13g2(repo) == models
    assert find_sg13g2_maximal_deck(repo) == deck

    override = tmp_path / "override"
    override_deck = override / deck_path
    override_deck.parent.mkdir(parents=True)
    override_deck.touch()
    monkeypatch.setenv("KLT_IHP_SG13G2_ROOT", str(override))
    assert find_sg13g2_maximal_deck(repo) == override_deck
    override_deck.unlink()
    assert find_sg13g2_maximal_deck(repo) == deck
    deck.unlink()
    assert find_sg13g2_maximal_deck(repo) is None
