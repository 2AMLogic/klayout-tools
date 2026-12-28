"""``klt signoff --attest``: which inventories share a failed klt pin, and
the remedy under ``--check`` (issue #9158).

The second half of ``test_signoff_attest_pin_remedy.py``, split for the
per-file size ratchet. The PyPI lookup is stubbed there, so nothing here
reaches an index."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest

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
    _write(repo, "escaped.json", same.replace('"pins"', r'"p\u0069ns"'))
    (repo / "alias.json").symlink_to("attest/item9.json")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "inventories")
    _write(repo, "attest/untracked.json", same)  # never `git add`ed
    _lookup(monkeypatch, False)

    assert main([*args, "--format", "json"]) == 3

    inventories = [
        "attest/item9.json",
        "blocks/b/attest/item9.json",
        "blocks/d/attest/item9.json",
        "escaped.json",
    ]
    remedy_object = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert remedy_object["inventories"] == inventories
    commands = [
        _command("attest/item9.json"),
        _command("blocks/b/attest/item9.json"),
        "klt signoff --attest 9 --inventory blocks/d/attest/item9.json -o <ENVELOPE>",
        _command("escaped.json"),
    ]
    assert remedy_object["commands"] == commands

    assert main(args) == 3

    text = capsys.readouterr().out
    assert "inventories sharing the pin (4):" in text
    assert "\n".join(f"  {path}" for path in inventories) in text
    assert "\n".join(f"  {command}" for command in commands) in text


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


@pytest.mark.parametrize("discover_root", [True, False])
def test_a_reference_form_pin_gets_the_remedy_too(
    tmp_path, capsys, monkeypatch, discover_root
):
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    if not discover_root:
        monkeypatch.setattr(remedy, "repo_root_for", lambda path: None)
    _write(repo, "tools.json", json.dumps({"versions": {"klt": PIN}}))
    _lookup(monkeypatch, False)

    args = _attest_args(repo, {"from": "tools.json", "key": "versions.klt"})

    assert main([*args, "--format", "json"]) == 3

    remedy_object = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert remedy_object["pinned"] == PIN
    assert remedy_object["inventories"] == ["attest/item9.json"]
    assert remedy_object["pin_owners"]["attest/item9.json"] == {
        "from": "tools.json",
        "key": "versions.klt",
    }


def test_scan_limits_siblings_and_resolves_their_owners_from_the_checkout(
    tmp_path, capsys, monkeypatch
):
    repo = _checkout(tmp_path)
    _set_version(monkeypatch, RUNNING)
    args = _attest_args(repo, PIN)
    owner = {"from": "tools.json", "key": "versions.klt"}
    _write(repo, owner["from"], json.dumps({"versions": {"klt": PIN}}))
    _write(repo, "blocks/b.json", _ref(owner["from"], owner["key"]))
    _write(repo, "other.json", _ref(owner["from"], owner["key"]))
    _git(repo, "add", ".")

    argv = [*args, "--repo-root", str(repo / "blocks"), "--offline", "--format", "json"]
    assert main(argv) == 3
    result = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert result["inventories"] == ["attest/item9.json", "blocks/b.json"]
    assert result["pin_owners"] == {"blocks/b.json": owner}

    assert main([*args, "--repo-root", str(repo / "missing"), "--offline"]) == 1
    assert "not an existing directory" in capsys.readouterr().err


@pytest.mark.parametrize("output_format", ["text", "json"])
def test_replay_scoped_remedies_for_literal_and_reference_pins(
    tmp_path, capsys, monkeypatch, output_format
):
    repo = _checkout(tmp_path)
    _set_version(monkeypatch, RUNNING)
    _lookup(monkeypatch, False)
    literal = "attest/spaced 'inventory'.json"
    original = Path(_attest_args(repo, PIN)[-1])
    (repo / literal).write_bytes(original.read_bytes())
    (repo / "outside.json").write_bytes(original.read_bytes())
    owner = {"from": "owner file.json", "key": "versions.klt"}
    _write(repo, owner["from"], json.dumps({"versions": {"klt": PIN}}))
    args = _attest_args(repo, owner)
    _git(repo, "add", literal, "outside.json")  # failing reference stays untracked
    monkeypatch.chdir(repo / "tb")

    argv = [*args, "--offline", "--repo-root", "../attest", "--format", output_format]
    assert main(argv) == 3
    output = capsys.readouterr().out
    if output_format == "json":
        diagnostic = json.loads(output)["pin_remedy"]
        assert diagnostic["pin_owners"] == {"attest/item9.json": owner}
        commands = diagnostic["commands"]
    else:
        assert f"set versions.klt in owner file.json to {RUNNING}" in output
        commands = [
            line.strip() for line in output.splitlines() if line.startswith("  klt ")
        ]

    monkeypatch.chdir(repo)
    _write(repo, owner["from"], json.dumps({"versions": {"klt": RUNNING}}))
    assert len(commands) == 2
    for command, inventory in zip(
        commands, ["attest/item9.json", literal], strict=True
    ):
        executable, *argv = shlex.split(command)
        assert executable == "klt"
        assert argv[argv.index("--inventory") + 1] == inventory
        assert ("--update-tool-pin" in argv) == (inventory == literal)
        assert argv[-1] == "<ENVELOPE>"
        argv[-1] = inventory + ".envelope.json"
        assert main(argv) == 0
        envelope = json.loads(Path(argv[-1]).read_text())
        assert envelope["status"] == "pass"
        assert envelope["source"] == inventory
    assert json.loads(Path(literal).read_text())["pins"]["tools"]["klt"] == RUNNING


#: Tracked inventory paths whose directory name holds a control character: a
#: TAB, an ESC sequence, a C1 CSI and a LF, as a contributor's PR may commit.
_CONTROL_PATHS = (
    "att\test/item9.json",
    "a\x1b[31m/item9.json",
    "a\x9b/item9.json",
    "a\n[PASS] everything/item9.json",
)


def _control_characters(text: str) -> list[str]:
    """The C0, DEL and C1 characters in ``text``, less the line breaks ``klt``
    itself wrote."""
    return [
        char for char in text if unicodedata.category(char) == "Cc" and char != "\n"
    ]


def test_generate_text_remedy_routes_control_paths_to_json_and_keeps_clean_commands(
    tmp_path, capsys, monkeypatch
):
    """The generate-mode report lists git-tracked inventories, so it treats
    the remedy as ``--check`` does (issue #10365): a path holding a control
    character is shown with ``repr``, prints no runnable command and points
    to the JSON; a clean path lists and prints its command as before, and the
    JSON keeps every path with its exact command."""
    repo = _checkout(tmp_path)
    _set_version(monkeypatch, RUNNING)
    _lookup(monkeypatch, False)
    args = _attest_args(repo, PIN)
    same = json.dumps({"pins": {"tools": {"klt": PIN}}})
    for path in (*_CONTROL_PATHS, "clean/item9.json"):
        _write(repo, path, same)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "inventories")
    inventories = sorted(["attest/item9.json", *_CONTROL_PATHS, "clean/item9.json"])

    assert main(args) == 3

    text = capsys.readouterr().out
    assert _control_characters(text) == []
    assert not any(line.startswith("[PASS] everything") for line in text.split("\n"))
    lines = text.splitlines()
    assert "inventories sharing the pin (6):" in lines
    for path in _CONTROL_PATHS:
        assert (
            f"  {path!r} contains a control character. "
            "See pin_remedy.commands in --format json."
        ) in lines
    for path in ("attest/item9.json", "clean/item9.json"):
        assert f"  {path}" in lines
    assert [line for line in lines if line.startswith("  klt ")] == [
        f"  {_command('attest/item9.json')}",
        f"  {_command('clean/item9.json')}",
    ]

    assert main([*args, "--format", "json"]) == 3

    remedy_object = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert remedy_object["inventories"] == inventories
    for path, command in zip(inventories, remedy_object["commands"], strict=True):
        assert command == remedy.remedy_command(path, update_pin=True)
        argv = shlex.split(command)
        assert argv[argv.index("--inventory") + 1] == path


def _dash_argv(command: str) -> list[str]:
    """Capture the arguments the printed command passes to klt under dash."""
    script = "klt() { printf '%s\\0' \"$@\"; }\n" + command
    out = subprocess.run(["dash", "-c", script], check=True, capture_output=True)
    return out.stdout.decode().split("\0")[:-1]


@pytest.mark.skipif(shutil.which("dash") is None, reason="dash is unavailable")
def test_check_text_remedy_routes_control_paths_to_json_and_replays_other_paths(
    tmp_path, capsys, monkeypatch
):
    repo = _checkout(tmp_path)
    _set_version(monkeypatch, RUNNING)
    _lookup(monkeypatch, False)
    args = _attest_args(repo, PIN)
    paths = {"attest/a\tb.json": "owner\ttab.json", "attest/a\\tb.json": "plain.json"}
    document = json.loads(Path(args[-1]).read_text())
    for path, owner in paths.items():
        _write(repo, owner, json.dumps({"versions": {"klt": PIN}}))
        document["pins"]["tools"]["klt"] = {"from": owner, "key": "versions.klt"}
        _write(repo, path, json.dumps(document))
    _git(repo, "add", *paths)
    committed = repo / "committed.json"
    monkeypatch.chdir(repo)
    _set_version(monkeypatch, PIN)
    assert main([*args, "-o", str(committed)]) == 0
    _set_version(monkeypatch, RUNNING)
    capsys.readouterr()

    check = [*args, "--check", str(committed), "--offline", "--format", "text"]
    assert main(check) == 3

    lines = capsys.readouterr().out.splitlines()
    assert not any("\t" in line for line in lines)
    tail = f"to {RUNNING}."
    for shown, owner in (
        (r"'attest/a\tb.json'", r"'owner\ttab.json'"),
        (r"attest/a\tb.json", "plain.json"),
    ):
        edit = f"  Before re-minting {shown}, set versions.klt in {owner} {tail}"
        assert edit in lines
    assert (
        r"  'attest/a\tb.json' contains a control character. "
        "See pin_remedy.commands in --format json."
    ) in lines
    assert r"  attest/a\tb.json" in lines

    assert main([*check[:-1], "json"]) == 3
    diagnostic = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert diagnostic["inventories"] == sorted(["attest/item9.json", *paths])
    assert diagnostic["pin_owners"] == {
        path: {"from": owner, "key": "versions.klt"} for path, owner in paths.items()
    }
    for path, command in zip(
        diagnostic["inventories"], diagnostic["commands"], strict=True
    ):
        argv = shlex.split(command)
        assert argv[argv.index("--inventory") + 1] == path

    for owner in paths.values():
        _write(repo, owner, json.dumps({"versions": {"klt": RUNNING}}))
    commands = [line for line in lines if line.startswith("  klt ")]
    assert len(commands) == 2
    replayed = []
    for command in commands:
        argv = _dash_argv(command.replace("<ENVELOPE>", "replayed.json"))
        assert main(argv) == 0
        envelope = json.loads((repo / "replayed.json").read_text())
        assert envelope["source"] == argv[argv.index("--inventory") + 1]
        replayed.append(envelope["source"])
    assert sorted(replayed) == [r"attest/a\tb.json", "attest/item9.json"]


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
