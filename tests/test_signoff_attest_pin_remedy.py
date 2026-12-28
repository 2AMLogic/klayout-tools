"""``klt signoff --attest``: a klt pin that cannot be installed says so and
prints the bump-and-re-mint path (issue #9158).

The PyPI lookup is stubbed in every test: none of these reaches an index.
The cases follow the issue's verification list one for one; the inventory
scan and ``--check`` are ``test_signoff_attest_pin_remedy_inventories.py``."""

from __future__ import annotations

import http.client
import json
import urllib.error

import pytest

from helpers.signoff_item9 import make_repo
from klayout_tools import signoff_attest_pin_remedy as remedy
from klayout_tools.cli import main
from test_signoff_attest_item9_klt_pin import _attest_args, _set_version

PIN = "0.9.3.dev3782+gabc1234"
RUNNING = "0.9.3.dev3800+gdef5678"


def _command(inventory: str) -> str:
    return (
        f"klt signoff --attest 9 --inventory {inventory} "
        "--update-tool-pin -o <ENVELOPE>"
    )


def _lookup(monkeypatch, answer):
    """Stub the PyPI lookup to return ``answer``, or raise it when it is an
    exception; returns the list of pins it was asked about."""
    asked = []

    def fake(pinned, timeout=remedy.LOOKUP_TIMEOUT_S):
        asked.append(pinned)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(remedy, "pypi_has_release", fake)
    return asked


# --------------------------------------------------------------------------- #
# The lookup
# --------------------------------------------------------------------------- #


class _Response:
    def __init__(self, status: int) -> None:
        self.status = status

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _urlopen(monkeypatch, outcome):
    """Stub ``urllib.request.urlopen`` to return a ``_Response`` with the
    status ``outcome``, or raise it when it is an exception; returns the
    ``(url, timeout)`` pairs it was called with."""
    calls = []

    def fake(request, timeout):
        calls.append((request.full_url, timeout))
        if isinstance(outcome, BaseException):
            raise outcome
        return _Response(outcome)

    monkeypatch.setattr(remedy.urllib.request, "urlopen", fake)
    return calls


def test_pypi_lookup_asks_for_the_exact_pin_with_one_short_timeout(monkeypatch):
    calls = _urlopen(monkeypatch, 200)

    assert remedy.pypi_has_release(PIN) is True

    assert calls == [
        (
            "https://pypi.org/pypi/klayout-tools/0.9.3.dev3782%2Bgabc1234/json",
            remedy.LOOKUP_TIMEOUT_S,
        )
    ]
    assert remedy.LOOKUP_TIMEOUT_S <= 10


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (200, True),
        (urllib.error.HTTPError("u", 404, "Not Found", None, None), False),
        (urllib.error.HTTPError("u", 503, "Service Unavailable", None, None), None),
        (urllib.error.HTTPError("u", 301, "Moved", None, None), None),
        (urllib.error.URLError(TimeoutError("timed out")), None),
        (TimeoutError("timed out"), None),
        (http.client.RemoteDisconnected(), None),
        (ValueError("not a URL"), None),
    ],
)
def test_pypi_lookup_never_raises_for_an_index_that_does_not_answer(
    monkeypatch, outcome, expected
):
    _urlopen(monkeypatch, outcome)

    assert remedy.pypi_has_release(PIN) is expected


# --------------------------------------------------------------------------- #
# Generate mode
# --------------------------------------------------------------------------- #


def test_uninstallable_pin_gets_the_message_the_command_and_the_inventories(
    tmp_path, capsys, monkeypatch
):
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    args = _attest_args(repo, PIN)
    output = repo / "evidence.json"
    asked = _lookup(monkeypatch, False)
    argv = [*args, "-o", str(output)]

    assert main([*argv, "--format", "json"]) == 3

    envelope = json.loads(capsys.readouterr().out)
    assert asked == [PIN]
    assert envelope["pin_remedy"] == {
        "tool": "klt",
        "pinned": PIN,
        "running": RUNNING,
        "installable": False,
        "checked": True,
        "inventories": ["attest/item9.json"],
        "commands": [_command("attest/item9.json")],
    }
    assert not output.exists()

    assert main(argv) == 3

    text = capsys.readouterr().out
    assert f"[FAIL] pin klt {PIN} (running {RUNNING})" in text
    assert (
        f"pin klt {PIN} cannot be installed: PyPI serves no klayout-tools {PIN} release"
    ) in text
    assert "inventories sharing the pin (1):" in text
    assert "\n  attest/item9.json\n" in text
    assert (
        "bump and re-mint each with the current fleet klt "
        f"(the bump pins the running version, {RUNNING}):"
    ) in text
    assert f"\n  {_command('attest/item9.json')}\n" in text
    assert not output.exists()


def test_installable_pin_keeps_the_output_it_always_had(tmp_path, capsys, monkeypatch):
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    args = _attest_args(repo, PIN)
    asked = _lookup(monkeypatch, True)

    assert main([*args, "--format", "json"]) == 3

    envelope = json.loads(capsys.readouterr().out)
    assert asked == [PIN]
    assert "pin_remedy" not in envelope

    assert main(args) == 3

    text = capsys.readouterr().out
    assert text.endswith(f"[FAIL] pin klt {PIN} (running {RUNNING})\n")
    assert "--update-tool-pin" not in text


@pytest.mark.parametrize(
    "failure",
    [
        None,
        TimeoutError("timed out"),
        urllib.error.URLError("no route to host"),
        http.client.RemoteDisconnected(),
    ],
    ids=["no answer", "timeout", "no route", "dropped connection"],
)
def test_an_inconclusive_lookup_only_adds_a_note(
    tmp_path, capsys, monkeypatch, failure
):
    """``None`` is what ``pypi_has_release`` returns for a transport failure
    it recognises; the exceptions stand in for one it does not."""
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    args = _attest_args(repo, PIN)
    output = repo / "evidence.json"
    asked = _lookup(monkeypatch, failure)
    argv = [*args, "-o", str(output)]

    assert main([*argv, "--format", "json"]) == 3

    envelope = json.loads(capsys.readouterr().out)
    assert asked == [PIN]
    assert envelope["pin_remedy"] == {
        "tool": "klt",
        "pinned": PIN,
        "running": RUNNING,
        "installable": None,
        "checked": True,
        "inventories": [],
        "commands": [],
    }

    assert main(argv) == 3

    text = capsys.readouterr().out
    lines = text.splitlines()
    assert lines[-3] == f"[FAIL] pin klt {PIN} (running {RUNNING})"
    assert lines[-2] == ""
    assert lines[-1].startswith(f"pin klt {PIN}: installability unknown")
    assert "--offline" in lines[-1]
    assert "--update-tool-pin" not in text
    assert not output.exists()


def test_a_passing_pin_never_looks_anything_up(tmp_path, capsys, monkeypatch):
    _set_version(monkeypatch, PIN)
    repo = make_repo(tmp_path)
    args = _attest_args(repo, PIN)
    asked = _lookup(monkeypatch, True)

    assert main([*args, "--offline", "--format", "json"]) == 0

    envelope = json.loads(capsys.readouterr().out)
    assert asked == []
    assert "pin_remedy" not in envelope


def test_an_unverifiable_running_build_never_looks_anything_up(
    tmp_path, capsys, monkeypatch
):
    _set_version(monkeypatch, "0.9.0.dev0+unknown")
    repo = make_repo(tmp_path)
    args = _attest_args(repo, PIN)
    asked = _lookup(monkeypatch, False)

    assert main([*args, "--format", "json"]) == 0

    envelope = json.loads(capsys.readouterr().out)
    assert asked == []
    assert "pin_remedy" not in envelope


def test_a_pin_that_is_not_a_version_string_gets_no_remedy(
    tmp_path, capsys, monkeypatch
):
    """An unresolved reference names no version to look up, and its fix is
    in the owner file -- not a bump."""
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    args = _attest_args(repo, {"from": "owner.json", "key": "klt"})
    asked = _lookup(monkeypatch, False)

    assert main([*args, "--format", "json"]) == 3

    envelope = json.loads(capsys.readouterr().out)
    assert asked == []
    assert "pin_remedy" not in envelope


# --------------------------------------------------------------------------- #
# --offline
# --------------------------------------------------------------------------- #


def test_offline_skips_the_lookup_and_still_prints_the_path(
    tmp_path, capsys, monkeypatch
):
    _set_version(monkeypatch, RUNNING)
    repo = make_repo(tmp_path)
    argv = [*_attest_args(repo, PIN), "--offline"]
    asked = _lookup(monkeypatch, True)

    assert main([*argv, "--format", "json"]) == 3

    remedy_object = json.loads(capsys.readouterr().out)["pin_remedy"]
    assert asked == []
    assert remedy_object == {
        "tool": "klt",
        "pinned": PIN,
        "running": RUNNING,
        "installable": None,
        "checked": False,
        "inventories": ["attest/item9.json"],
        "commands": [_command("attest/item9.json")],
    }

    assert main(argv) == 3

    text = capsys.readouterr().out
    assert f"pin klt {PIN}: installability was not checked (--offline)" in text
    assert "\n  attest/item9.json\n" in text
    assert f"\n  {_command('attest/item9.json')}\n" in text
    assert "cannot be installed: " not in text


_NON_ATTEST_MODES = [
    [],
    ["report.json"],
    ["--manifest", "m.json"],
    ["--fleet", "f.json"],
    ["--describe-grader"],
    ["--diff-reports", "a.json", "b.json"],
    ["--repin", "--manifest", "m.json"],
    ["--check", "r.json"],
]


@pytest.mark.parametrize("mode", _NON_ATTEST_MODES, ids=" ".join)
def test_offline_without_attest_is_a_usage_error(capsys, monkeypatch, tmp_path, mode):
    monkeypatch.chdir(tmp_path)

    assert main(["signoff", *mode, "--offline", "--format", "json"]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "--offline" in message
    assert "--attest" in message


@pytest.mark.parametrize(
    "mode",
    [[], ["--attest", "9", "--inventory", "i.json"]],
    ids=["alone", "with --attest"],
)
def test_record_run_refuses_offline_by_name(capsys, monkeypatch, tmp_path, mode):
    monkeypatch.chdir(tmp_path)

    argv = [
        "signoff",
        *mode,
        "--offline",
        "--record-run",
        "--format",
        "json",
        "--",
        "true",
    ]
    assert main(argv) == 2

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--record-run" in message
    assert "--offline" in message
