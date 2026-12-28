"""Git fixtures for signoff record tests that need real commits."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
    )


def commit_all(repo: Path, message: str) -> None:
    for args in (("add", "-A"), ("commit", "-qm", message)):
        result = git(repo, *args)
        assert result.returncode == 0, result.stderr


def merge_conflicting(repo: Path, theirs: str) -> list[str]:
    """Merge ``theirs`` into the current branch, which must conflict (so the
    merge stays in progress, ``MERGE_HEAD`` set), and return the paths git
    left unmerged."""
    merged = git(repo, "merge", "--no-edit", theirs)
    assert merged.returncode != 0, merged.stdout + merged.stderr
    assert (repo / ".git" / "MERGE_HEAD").exists()
    return git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()


def stage(repo: Path, *paths: str) -> None:
    result = git(repo, "add", "--", *paths)
    assert result.returncode == 0, result.stderr


def init_repo(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the fixture's .git stub and require an explicit Git identity."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
    ):
        monkeypatch.delenv(name, raising=False)

    (repo / ".git").rmdir()
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.useConfigOnly", "true"),
    ):
        result = git(repo, *args)
        assert result.returncode == 0, result.stderr
