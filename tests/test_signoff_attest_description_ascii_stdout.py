"""``klt signoff --check --format text`` on an ASCII + ``surrogateescape`` stdout
(issue #9706): a drifted ``attestation.description`` value that no ASCII stream
can encode used to kill the report with ``UnicodeEncodeError`` (exit 1) instead
of printing it and exiting with the drift status (3). Issue #9718 is the same
failure one line further up, on a drifted check *identity*: the ``[audit
command ...]`` label of an audit check renamed to a non-ASCII name.

Split out of ``test_signoff_attest_description.py``, whose helpers it reuses, to
keep that file under the per-file size ratchet."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from test_signoff_attest_description import (
    _CHECK,
    _attest_argv,
    _inventory,
    _klt,
    _repo,
)

#: Drift values that no ASCII stdout can encode, in *both* value positions
#: (issue #9706): a Latin-1 one (``\xNN`` escape) and a Japanese one (``\uXXXX``).
_COMMITTED_NON_ASCII = "révision café"
_FRESH_NON_ASCII = "リビジョン naïve"
_RENAMED_CHECK = "café"
_NAME_FIELD = "attestation.checks.2.name"


def _ascii_env() -> dict[str, str]:
    """A C locale with UTF-8 mode off and no stdout override: Python's own
    ASCII stdout whose handler is ``surrogateescape`` (not ``strict``)."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
    env.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    return env


def _klt_ascii(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """``klt signoff ARGS`` under the ASCII + ``surrogateescape`` stdout; the
    bytes come back undecoded so a test decides how strictly to read them."""
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "signoff", *args],
        cwd=repo,
        env=_ascii_env(),
        capture_output=True,
        check=False,
    )


def _drifted_description(tmp_path) -> tuple[Path, list[str]]:
    """A repo whose committed item-10 envelope carries ``_COMMITTED_NON_ASCII``
    and whose inventory now says ``_FRESH_NON_ASCII``; returns the repo and the
    ``--check`` argv (``--attest`` itself runs under UTF-8: its own text
    output prints the disclosure, which is a separate path)."""
    repo = _repo(tmp_path)
    committed = repo / "attest" / "env.json"
    commit = _attest_argv(repo, 10, _COMMITTED_NON_ASCII)
    assert _klt(repo, *commit, "-o", str(committed), encoding="utf-8").returncode == 0
    return repo, [*_attest_argv(repo, 10, _FRESH_NON_ASCII), "--check", str(committed)]


def _renamed_check(tmp_path) -> tuple[Path, list[str]]:
    """A repo whose committed item-10 envelope names its passing audit check
    ``ci`` and whose inventory now names it ``_RENAMED_CHECK`` (same ``argv``,
    no ``description``); returns the repo and the ``--check`` argv. The rename
    is the ``_NAME_FIELD`` drift entry: the inventory's two hygiene checks sort
    ahead of its audit check. The renamed check is a copy of ``_CHECK`` --
    edited in place, the shared dict would rename the check for every envelope
    built afterwards."""
    repo = _repo(tmp_path)
    committed = repo / "attest" / "env.json"
    attest = _attest_argv(repo, 10, None)
    assert _klt(repo, *attest, "-o", str(committed), encoding="utf-8").returncode == 0
    inventory = _inventory(10)
    inventory["checks"] = [{**_CHECK, "name": _RENAMED_CHECK}]
    (repo / "attest" / "item10.json").write_text(json.dumps(inventory))
    return repo, [*attest, "--check", str(committed)]


def _klt_ascii_replace(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """``klt signoff ARGS`` on an ASCII stdout whose handler the caller chose
    (``replace``): the renderer must leave the escaping to ``print``."""
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "signoff", *args],
        cwd=repo,
        env={**_ascii_env(), "PYTHONIOENCODING": "ascii:replace"},
        capture_output=True,
        check=False,
    )


def test_ascii_surrogateescape_harness_is_what_it_claims():
    """The regression below only means something on an ASCII stdout whose
    handler is ``surrogateescape``; fail here, loudly, if this interpreter's C
    locale does not give one (a check that cannot run must not look passed)."""
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; print(sys.stdout.encoding, sys.stdout.errors)",
        ],
        env=_ascii_env(),
        capture_output=True,
        text=True,
        check=True,
    )

    assert probe.stdout.split() == ["ascii", "surrogateescape"]


def test_check_drift_text_survives_an_ascii_surrogateescape_stdout(tmp_path):
    """Issue #9706: a drifted value with a character an ASCII stdout cannot
    encode used to die with ``UnicodeEncodeError`` mid-report (exit 1) because
    ``_printable_stdout`` leaves ``surrogateescape`` alone. The report is now
    complete with the drift exit status, and differs from the UTF-8 run only
    by the escaped characters."""
    repo, check = _drifted_description(tmp_path)
    reference = _klt(repo, *check, encoding="utf-8")
    assert reference.returncode == 3, reference.stderr
    assert f"committed: {_COMMITTED_NON_ASCII!r}" in reference.stdout
    assert f"fresh:     {_FRESH_NON_ASCII!r}" in reference.stdout

    ascii_run = _klt_ascii(repo, *check)

    stderr = ascii_run.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert ascii_run.returncode == 3, stderr
    text = ascii_run.stdout.decode("ascii")  # pure ASCII: nothing slipped through
    assert "committed: 'r\\xe9vision caf\\xe9'" in text
    assert "fresh:     '\\u30ea\\u30d3\\u30b8\\u30e7\\u30f3 na\\xefve'" in text
    assert text == reference.stdout.encode("ascii", "backslashreplace").decode("ascii")


def test_check_drift_json_keeps_the_original_strings_on_an_ascii_stdout(tmp_path):
    """The JSON is the contract: the same run under ``--format json`` carries
    the original (un-escaped) strings and the same drift exit status."""
    repo, check = _drifted_description(tmp_path)

    ascii_run = _klt_ascii(repo, *check, "--format", "json")

    assert ascii_run.returncode == 3, ascii_run.stderr.decode("ascii", "replace")
    report = json.loads(ascii_run.stdout.decode("ascii"))
    named = {entry["field"]: entry for entry in report["drift"]}
    assert named["attestation.description"]["committed"] == _COMMITTED_NON_ASCII
    assert named["attestation.description"]["fresh"] == _FRESH_NON_ASCII


def test_check_drift_text_survives_a_non_ascii_check_name_on_an_ascii_stdout(
    tmp_path,
):
    """Issue #9718: a drifted check *identity* -- the audit check renamed to
    ``café`` -- reaches the heading through the entry's ``[audit command ...]``
    label, which #9706 left raw, so the report died there with
    ``UnicodeEncodeError`` (exit 1) ahead of the fitted value lines. It is now
    complete with the drift exit status, and differs from the UTF-8 run only
    by the escaped characters."""
    repo, check = _renamed_check(tmp_path)
    reference = _klt(repo, *check, encoding="utf-8")
    assert reference.returncode == 3, reference.stderr
    assert (
        f"  {_NAME_FIELD}  [audit command {_RENAMED_CHECK}]:\n"
        "      committed: 'ci'\n"
        f"      fresh:     '{_RENAMED_CHECK}'\n"
    ) in reference.stdout

    ascii_run = _klt_ascii(repo, *check)

    stderr = ascii_run.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert ascii_run.returncode == 3, stderr
    text = ascii_run.stdout.decode("ascii")
    assert (
        f"  {_NAME_FIELD}  [audit command caf\\xe9]:\n"
        "      committed: 'ci'\n"
        "      fresh:     'caf\\xe9'\n"
    ) in text
    assert text == reference.stdout.encode("ascii", "backslashreplace").decode("ascii")


def test_check_drift_label_keeps_a_replace_handler_the_caller_chose(tmp_path):
    """``PYTHONIOENCODING=ascii:replace`` is the caller's explicit choice: the
    label's ``é`` becomes ``?`` exactly as the value's does, in the same
    layout, and the drift exit status is kept."""
    repo, check = _renamed_check(tmp_path)
    reference = _klt(repo, *check, encoding="utf-8")
    assert reference.returncode == 3, reference.stderr

    replaced = _klt_ascii_replace(repo, *check)

    stderr = replaced.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert replaced.returncode == 3, stderr
    text = replaced.stdout.decode("ascii")
    assert (
        f"  {_NAME_FIELD}  [audit command caf?]:\n"
        "      committed: 'ci'\n"
        "      fresh:     'caf?'\n"
    ) in text
    assert text == reference.stdout.encode("ascii", "replace").decode("ascii")


def test_check_drift_json_keeps_a_renamed_check_on_an_ascii_stdout(tmp_path):
    """The JSON is the contract: the same run under ``--format json`` carries
    the original name -- in the entry's value and in its ``check`` identity --
    with the same drift exit status."""
    repo, check = _renamed_check(tmp_path)

    ascii_run = _klt_ascii(repo, *check, "--format", "json")

    assert ascii_run.returncode == 3, ascii_run.stderr.decode("ascii", "replace")
    report = json.loads(ascii_run.stdout.decode("ascii"))
    named = {entry["field"]: entry for entry in report["drift"]}
    assert named[_NAME_FIELD]["committed"] == "ci"
    assert named[_NAME_FIELD]["fresh"] == _RENAMED_CHECK
    assert named[_NAME_FIELD]["check"]["name"] == _RENAMED_CHECK
