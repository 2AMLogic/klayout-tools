"""``klt signoff --attest``: which inventories share a failed klt pin, and
the remedy under ``--check`` (issue #9158).

The second half of ``test_signoff_attest_pin_remedy.py``, split for the
per-file size ratchet. The PyPI lookup is stubbed there, so nothing here
reaches an index."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from helpers.signoff_item9 import make_repo
from klayout_tools import signoff_attest_pin_remedy as remedy
from klayout_tools.cli import main
from test_signoff_attest_item9_klt_pin import _attest_args, _set_version
from test_signoff_attest_pin_remedy import PIN, RUNNING, _command, _lookup

# --------------------------------------------------------------------------- #
# Inventories sharing the pin
# --------------------------------------------------------------------------- #


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=test",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def _checkout(tmp_path) -> Path:
    """``make_repo``'s tree as a real checkout, so ``git ls-files`` answers."""
    repo = make_repo(tmp_path)
    (repo / ".git").rmdir()
    _git(repo, "init", "-q")
    return repo


def _write(repo: Path, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def _ref(path: str, key: str) -> str:
    return json.dumps({"pins": {"tools": {"klt": {"from": path, "key": key}}}})


def test_every_tracked_inventory_sharing_the_pin_is_listed_and_nothing_else(
    tmp_path, capsys, monkeypatch
):
    _set_version(monkeypatch, RUNNING)
    repo = _checkout(tmp_path)
    args = _attest_args(repo, PIN)  # the failing inventory: attest/item9.json
    same = json.dumps({"pins": {"tools": {"klt": PIN}}})
    _write(repo, "blocks/b/attest/item9.json", same)
    _write(
        repo,
        "blocks/c/attest/item9.json",
        json.dumps({"pins": {"tools": {"klt": "0.9.0"}}}),
    )
    _write(repo, "blocks/d/toolchain.json", json.dumps({"tools": {"klt": PIN}}))
    _write(
        repo, "blocks/d/attest/item9.json", _ref("blocks/d/toolchain.json", "tools.klt")
    )
    _write(
        repo, "blocks/e/attest/item9.json", _ref("blocks/d/toolchain.json", "absent")
    )
    _write(repo, "notes.json", "not json {")
    _write(repo, "plain.json", json.dumps({"schema_version": 1}))
    _write(repo, "pins-list.json", json.dumps({"pins": []}))
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "inventories")
    _write(repo, "attest/untracked.json", same)  # never `git add`ed
    _lookup(monkeypatch, False)

    assert main([*args, "--format", "json"]) == 3

    inventories = [
        "attest/item9.json",
        "blocks/b/attest/item9.json",
        "blocks/d/attest/item9.json",
    ]
    remedy_object = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert remedy_object["inventories"] == inventories
    assert remedy_object["commands"] == [_command(path) for path in inventories]

    assert main(args) == 3

    text = capsys.readouterr().out
    assert "inventories sharing the pin (3):" in text
    assert "\n".join(f"  {path}" for path in inventories) in text
    assert "\n".join(f"  {_command(path)}" for path in inventories) in text


def test_the_failing_inventory_is_listed_without_a_git_index(
    tmp_path, capsys, monkeypatch
):
    """``make_repo``'s ``.git`` is an empty directory: nothing is tracked, and
    the scan neither raises nor reaches for the filesystem."""
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    _write(repo, "other.json", json.dumps({"pins": {"tools": {"klt": PIN}}}))
    _lookup(monkeypatch, False)

    assert main([*_attest_args(repo, PIN), "--format", "json"]) == 3

    assert json.loads(capsys.readouterr().out)["pin_remedy"]["inventories"] == [
        "attest/item9.json"
    ]


def test_inventories_sharing_pin_without_a_root_names_only_the_failing_one():
    assert remedy.inventories_sharing_pin(None, PIN, "a.json") == ["a.json"]


def test_a_reference_form_pin_gets_the_remedy_too(tmp_path, capsys, monkeypatch):
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    _write(repo, "tools.json", json.dumps({"versions": {"klt": PIN}}))
    _lookup(monkeypatch, False)

    args = _attest_args(repo, {"from": "tools.json", "key": "versions.klt"})

    assert main([*args, "--format", "json"]) == 3

    remedy_object = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert remedy_object["pinned"] == PIN
    assert remedy_object["inventories"] == ["attest/item9.json"]


# --------------------------------------------------------------------------- #
# --check
# --------------------------------------------------------------------------- #


def test_check_carries_the_remedy_beside_the_failed_fresh_check(
    tmp_path, capsys, monkeypatch
):
    repo = make_repo(tmp_path)
    args = _attest_args(repo, "0.9.0")
    committed = repo / "item9.json"
    _set_version(monkeypatch, "0.9.0")
    assert main([*args, "-o", str(committed)]) == 0
    capsys.readouterr()
    committed_bytes = committed.read_bytes()

    _set_version(monkeypatch, "0.9.1")
    asked = _lookup(monkeypatch, False)
    check_args = [*args, "--check", str(committed)]

    assert main([*check_args, "--format", "json"]) == 3

    report = json.loads(capsys.readouterr().out)
    assert asked == ["0.9.0"]
    assert report["status"] == "drifted"
    assert report["fresh_status"] == "fail"
    assert report["pin_remedy"] == {
        "tool": "klt",
        "pinned": "0.9.0",
        "running": "0.9.1",
        "installable": False,
        "checked": True,
        "inventories": ["attest/item9.json"],
        "commands": [_command("attest/item9.json")],
    }
    assert "pin_remedy" not in report["fresh"]
    assert committed.read_bytes() == committed_bytes

    assert main(check_args) == 3

    text = capsys.readouterr().out
    assert "[FAIL] pin klt 0.9.0 (running 0.9.1)" in text
    assert "pin klt 0.9.0 cannot be installed" in text
    assert f"\n  {_command('attest/item9.json')}\n" in text
