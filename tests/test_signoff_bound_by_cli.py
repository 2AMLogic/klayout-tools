"""The ``klt signoff --bound-by`` CLI mode: rendering, refusals, errors (issue #10832).

The third of the ``--bound-by`` modules. The lookup is tested in
``test_signoff_bound_by.py`` and what it makes of the checkout in
``test_signoff_bound_by_scan.py``; this one holds what belongs to the mode
rather than the lookup -- the ``--format text`` courtesy, the proof that a
query writes nothing, and every way the invocation is refused or cannot run.
Exit codes: ``0`` for any completed query, ``2`` for a usage error the mode
detects itself, ``1`` when nothing could be scanned.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools.cli import main
from test_signoff_bound_by import (
    ITEM10,
    REPRO,
    _checkout,
    _found,
    _git,
    _inventory,
    _query,
)
from test_signoff_bound_by_scan import UNREADABLE, _unreadable_tree

BOUND_BY = ["signoff", "--bound-by", "helper.sh", "--format", "json"]


def _error(capsys) -> dict:
    """The documented error envelope of a failed ``--format json`` run, having
    checked that nothing reached stdout."""
    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)["error"]


# --------------------------------------------------------------------------- #
# Text rendering
# --------------------------------------------------------------------------- #


def test_text_names_each_binding_with_its_item_list_and_mode(
    tmp_path, monkeypatch, capsys
):
    _checkout(tmp_path, monkeypatch, REPRO)

    assert _query(capsys, "helper.sh", format="text") == (
        0,
        "helper.sh is bound by 2 inventories:\n"
        "  inv.json   item 10  hygiene  content\n"
        "  inv1.json  item 1   sources  content\n",
    )
    assert _query(capsys, "helper.sh", "notes.md", format="text") == (
        0,
        "helper.sh is bound by 2 inventories:\n"
        "  inv.json   item 10  hygiene  content\n"
        "  inv1.json  item 1   sources  content\n"
        "notes.md is bound by no git-tracked inventory (not a git-tracked file; "
        "paths start at the repository root)\n",
    )
    assert _query(capsys, "other.txt", "rev.txt", "inv.json", format="text")[0] == 0


def test_text_says_a_tracked_unbound_path_plainly(tmp_path, monkeypatch, capsys):
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10, "notes.md": "n\n"})

    assert _query(capsys, "notes.md", format="text") == (
        0,
        "notes.md is bound by no git-tracked inventory\n",
    )


def test_text_escapes_control_characters_in_names(tmp_path, monkeypatch, capsys):
    """A name holding a newline must not print a line that reads as an answer
    of its own."""
    forged = "e\x1b[2J\ninv.json is bound by no inventory"
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "i\nv.json": {
                "schema_version": 2,
                "kind": "t1-attestation-inventory",
                "t1_item": 10,
                "hygiene": [{"path": "a.yml", "attest": "yaml", "select": "j\x1b[2J"}],
            },
            "b\nad.json": '{"kind": "t1-attestation-inventory"',
        },
    )

    exit_code, out = _query(capsys, forged, "a.yml", format="text")

    assert exit_code == 0
    assert "\x1b" not in out
    lines = out.splitlines()
    assert lines[0].startswith("e\\x1b[2J\\ninv.json is bound by no inventory is ")
    assert lines[1:3] == [
        "a.yml is bound by 1 inventory:",
        "  i\\nv.json  item 10  hygiene  yaml j\\x1b[2J",
    ]
    assert lines[4].startswith("  b\\nad.json: is not valid JSON: ")
    assert len(lines) == 5


def test_a_text_refusal_escapes_the_path_it_names(tmp_path, monkeypatch, capsys):
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    assert main(["signoff", "--bound-by", "/a\x1b[2J\nb"]) == 2

    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert "'/a\\x1b[2J\\nb' is absolute" in err


def test_text_shows_the_mode_and_a_yaml_select(tmp_path, monkeypatch, capsys):
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": {
                "schema_version": 2,
                "kind": "t1-attestation-inventory",
                "t1_item": 10,
                "hygiene": [
                    {"path": "a.yml", "attest": "presence"},
                    {"path": "b.yml", "attest": "yaml", "select": "jobs.signoff"},
                    {"path": "c.yml", "attest": "yaml"},
                ],
            }
        },
    )

    assert _query(capsys, "a.yml", "b.yml", "c.yml", format="text") == (
        0,
        "a.yml is bound by 1 inventory:\n"
        "  inv.json  item 10  hygiene  presence\n"
        "b.yml is bound by 1 inventory:\n"
        "  inv.json  item 10  hygiene  yaml jobs.signoff\n"
        "c.yml is bound by 1 inventory:\n"
        "  inv.json  item 10  hygiene  yaml\n",
    )


def test_text_names_the_inventories_it_could_not_read(tmp_path, monkeypatch, capsys):
    """AC: unreadable inventories are named in the text output too -- after
    every path's answer, as a caveat on all of them."""
    _checkout(tmp_path, monkeypatch, _unreadable_tree())

    exit_code, payload = _query(capsys, "helper.sh")
    assert exit_code == 0
    conflicted = payload["unreadable"][0]
    assert conflicted["inventory"] == "conflicted.json"

    assert _query(capsys, "helper.sh", format="text") == (
        0,
        "helper.sh is bound by 1 inventory:\n"
        "  inv.json  item 10  hygiene  content\n"
        "5 tracked inventories could not be read and may bind any of these paths:\n"
        + "".join(
            f"  {entry['inventory']}: {entry['reason']}\n"
            for entry in [conflicted, *UNREADABLE]
        ),
    )


def test_text_survives_an_ascii_surrogateescape_stdout(tmp_path, monkeypatch):
    """A subprocess, so the stream's own error handler is the one that runs."""
    _checkout(
        tmp_path,
        monkeypatch,
        {
            "caf\u00e9.json": _inventory(10, hygiene=["caf\u00e9.txt"]),
            "\u00fcbel.json": '{"kind": "t1-attestation-inventory"',
        },
    )

    completed = subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "signoff", "--bound-by"]
        + ["caf\u00e9.txt", "na\u00efve.txt"],
        env={**os.environ, "PYTHONIOENCODING": "ascii:surrogateescape"},
        capture_output=True,
    )

    assert completed.returncode == 0, completed.stderr
    out = completed.stdout.decode("ascii")
    assert "caf\\xe9.txt is bound by 1 inventory:" in out
    assert "  caf\\xe9.json  item 10  hygiene  content" in out
    assert "na\\xefve.txt is bound by no git-tracked inventory" in out
    assert "  \\xfcbel.json: is not valid JSON" in out


def test_the_documented_hook_sees_a_rename_source_and_an_option_like_name(
    tmp_path, monkeypatch
):
    """The pre-commit line of ``docs/cli/signoff.md``, run as written."""
    docs = Path(__file__).parents[1] / "docs" / "cli" / "signoff.md"
    (hook,) = [
        line
        for line in docs.read_text(encoding="utf-8").splitlines()
        if line.startswith("git diff --cached") and "--bound-by" in line
    ]
    repo = _checkout(
        tmp_path,
        monkeypatch,
        {
            "inv.json": _inventory(10, hygiene=["board.txt", "-notes.md"]),
            "board.txt": "board\n",
        },
    )
    _git(repo, "mv", "board.txt", "new-board.txt")
    (repo / "-notes.md").write_text("notes\n")
    _git(repo, "add", "--", "-notes.md")
    shim = tmp_path / "bin" / "klt"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m klayout_tools.cli "$@"\n')
    shim.chmod(0o755)

    completed = subprocess.run(
        ["sh", "-c", hook],
        env={**os.environ, "PATH": f"{shim.parent}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
    )

    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert _found(payload, "path") == [("-notes.md",), ("board.txt",)]


# --------------------------------------------------------------------------- #
# Read-only
# --------------------------------------------------------------------------- #


def _tree_state(repo) -> dict:
    """Every file's bytes and mtime outside ``.git``: what a write changes."""
    return {
        str(path.relative_to(repo)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(repo.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(repo).parts
    }


def _git_status(repo) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
    ).stdout


def test_querying_leaves_every_inventory_and_envelope_unchanged(
    tmp_path, monkeypatch, capsys
):
    """AC: read-only -- no envelope is minted or changed. The envelopes are
    minted first by ``--attest`` itself, then the tree is compared around the
    query."""
    repo = _checkout(tmp_path, monkeypatch, REPRO)
    assert (
        main(["signoff", "--attest", "10", "--inventory", "inv.json", "-o", "att.json"])
        == 0
    )
    assert (
        main(
            ["signoff", "--attest", "1", "--inventory", "inv1.json", "-o", "att1.json"]
        )
        == 0
    )
    capsys.readouterr()
    before, status = _tree_state(repo), _git_status(repo)

    assert _query(capsys, "helper.sh", "rev.txt", "missing.txt")[0] == 0

    assert _tree_state(repo) == before
    assert _git_status(repo) == status


# --------------------------------------------------------------------------- #
# Flag combinations
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("flags", "refused"),
    [
        (["--manifest", "m.json"], "--manifest"),
        (["--fleet", "f.json"], "--fleet"),
        (["--attest", "10", "--inventory", "inv.json"], "--attest/--inventory"),
        (["--check", "att.json"], "--check"),
        (["--describe-grader"], "--describe-grader"),
        (["--repo-root", "."], "--repo-root"),
        (["--tiers-doc", "t.md"], "--tiers-doc"),
        (["--record-run", "--", "true"], "--record-run"),
        (["--offline"], "--offline only applies to --attest"),
        (["--cwd", "."], "--cwd"),
        (["-o", "out.json"], "-o/--output"),
        (["envelope.json"], "positional envelope <file> arguments"),
    ],
)
def test_bound_by_refuses_every_other_mode_flag(
    tmp_path, monkeypatch, capsys, flags, refused
):
    """A flag the mode would silently drop is refused by name, exit ``2``,
    with the documented error envelope on stderr and nothing on stdout."""
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    assert main([*BOUND_BY, *flags]) == 2

    error = _error(capsys)
    assert error["command"] == "signoff"
    assert refused in error["message"]


def test_the_modes_dispatched_earlier_refuse_bound_by_in_turn(
    tmp_path, monkeypatch, capsys
):
    """``--diff-reports`` and ``--repin`` are dispatched ahead of ``--bound-by``
    and refuse it by their own tables -- with their own exit codes, so no
    mode ever silently ignores another's flag."""
    _checkout(tmp_path, monkeypatch, {"a.json": ITEM10, "b.json": ITEM10})

    argv = ["signoff", "--diff-reports", "a.json", "b.json", "--format", "json"]
    assert main([*argv, "--bound-by", "helper.sh"]) == 1
    assert "--bound-by" in _error(capsys)["message"]

    argv = ["signoff", "--repin", "--manifest", "a.json", "--format", "json"]
    assert main([*argv, "--bound-by", "helper.sh"]) == 2
    assert "--bound-by" in _error(capsys)["message"]


def test_an_absolute_or_escaping_queried_path_is_refused(tmp_path, monkeypatch, capsys):
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    for path, refused in (
        (str(tmp_path / "helper.sh"), "is absolute"),
        ("../elsewhere.txt", "outside the repository"),
        (".", "names the repository root"),
    ):
        assert main(["signoff", "--bound-by", path, "--format", "json"]) == 2

        message = _error(capsys)["message"]
        assert path in message
        assert refused in message


# --------------------------------------------------------------------------- #
# Environment errors: nothing could be scanned
# --------------------------------------------------------------------------- #


def test_outside_a_git_checkout_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert main(BOUND_BY) == 1

    assert "is not inside a git repository" in _error(capsys)["message"]


def test_a_git_that_cannot_list_the_tracked_files_is_an_error(
    tmp_path, monkeypatch, capsys
):
    """A failed scan must never read as "bound by nothing"."""
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    def refuse(*args, **kwargs):
        raise OSError("git: No such file or directory")

    monkeypatch.setattr(subprocess, "run", refuse)

    assert main(BOUND_BY) == 1

    assert "could not list the git-tracked files" in _error(capsys)["message"]


def test_a_git_that_fails_is_an_error_not_an_empty_answer(
    tmp_path, monkeypatch, capsys
):
    """A git that runs and refuses (not a repository after all, a corrupt
    index) is the same failure: its own stderr is the reason."""
    _checkout(tmp_path, monkeypatch, {"inv.json": ITEM10})

    def refuse(*args, **kwargs):
        return subprocess.CompletedProcess(
            args, 128, b"", b"fatal: not a git repository\n"
        )

    monkeypatch.setattr(subprocess, "run", refuse)

    assert main(BOUND_BY) == 1

    message = _error(capsys)["message"]
    assert message.startswith("--bound-by could not list the git-tracked files of ")
    assert message.endswith("': fatal: not a git repository")
