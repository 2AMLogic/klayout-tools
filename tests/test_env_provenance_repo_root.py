"""`klt env-provenance emit --repo-root`: the checkout `--path` entries are
scoped to (issue #8854).

The root decides which resolved paths count as `repo`. By default it is
discovered automatically (from the cwd, else from each path), which can
scope a record to the wrong checkout, or to several at once. These tests pin
the override, the unchanged default in both cases, and that relative `--path`
values stay anchored to the caller's cwd.

Lives beside `tests/test_env_provenance.py` because that file is at its
per-file size ceiling (scripts/check_file_size_baseline.py, issue #2766).
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.parser import create_parser


def _sibling_checkouts(tmp_path):
    """Checkouts A and B, each marked by a `.git` entry and holding `file`;
    B also holds `design/input`."""
    a, b = tmp_path / "A", tmp_path / "B"
    for checkout in (a, b):
        (checkout / ".git").mkdir(parents=True)
        (checkout / "file").write_text("placeholder\n")
    (b / "design").mkdir()
    (b / "design" / "input").write_text("placeholder\n")
    return a, b


def _emit_paths(capsys, *argv):
    """`paths` from one `emit --format json` run, plus the raw stdout."""
    assert main(["env-provenance", "emit", "--format", "json", *argv]) == 0
    out = capsys.readouterr().out
    return json.loads(out)["paths"], out


def test_repo_root_defaults_to_none():
    assert create_parser().parse_args(["env-provenance", "emit"]).repo_root is None


def test_repo_root_scopes_paths_to_the_selected_checkout(tmp_path, capsys, monkeypatch):
    a, b = _sibling_checkouts(tmp_path)
    monkeypatch.chdir(a)

    paths, out = _emit_paths(
        capsys,
        "--repo-root",
        str(b),
        "--path",
        f"input={b / 'design' / 'input'}",
        "--path",
        f"other={a / 'file'}",
    )

    assert paths["input"] == {"path": "design/input", "scope": "repo"}
    assert paths["other"] == {"path": None, "scope": "external"}
    assert str(a) not in out
    assert str(b) not in out


@pytest.mark.parametrize("select_cwd_checkout", [False, True])
def test_repo_root_does_not_rebase_relative_paths(
    tmp_path, capsys, monkeypatch, select_cwd_checkout
):
    """A relative `--path` resolves from the caller's cwd whatever root is
    selected: from A, `file` is A's, so selecting B must not read it as
    `B/file`."""
    a, b = _sibling_checkouts(tmp_path)
    monkeypatch.chdir(a)

    paths, _ = _emit_paths(
        capsys,
        "--repo-root",
        str(a if select_cwd_checkout else b),
        "--path",
        "other=file",
    )

    if select_cwd_checkout:
        assert paths["other"] == {"path": "file", "scope": "repo"}
    else:
        assert paths["other"] == {"path": None, "scope": "external"}


def test_omitting_repo_root_keeps_discovery_from_the_cwd(tmp_path, capsys, monkeypatch):
    a, b = _sibling_checkouts(tmp_path)
    monkeypatch.chdir(a)

    paths, _ = _emit_paths(
        capsys,
        "--path",
        f"input={b / 'design' / 'input'}",
        "--path",
        f"other={a / 'file'}",
    )

    assert paths["input"] == {"path": None, "scope": "external"}
    assert paths["other"] == {"path": "file", "scope": "repo"}


def test_omitting_repo_root_outside_any_checkout_scopes_each_path_to_its_own(
    tmp_path, capsys, monkeypatch
):
    """With the cwd in no checkout, discovery falls back to each path's own
    directory: both inputs are `repo`-scoped, each relative to its own root.
    This is the other half of the default `--repo-root` replaces."""
    a, b = _sibling_checkouts(tmp_path)
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "loose").write_text("placeholder\n")
    monkeypatch.chdir(tmp_path / "outside")

    paths, _ = _emit_paths(
        capsys,
        "--path",
        f"input={b / 'design' / 'input'}",
        "--path",
        f"other={a / 'file'}",
        "--path",
        f"loose={tmp_path / 'outside' / 'loose'}",
    )

    assert paths["input"] == {"path": "design/input", "scope": "repo"}
    assert paths["other"] == {"path": "file", "scope": "repo"}
    assert paths["loose"] == {"path": None, "scope": "external"}


def test_emit_help_lists_the_repo_root_option(capsys):
    with pytest.raises(SystemExit) as excinfo:
        create_parser().parse_args(["env-provenance", "emit", "--help"])
    assert excinfo.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "--repo-root PATH" in out
