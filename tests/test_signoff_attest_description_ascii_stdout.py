"""``klt signoff --check --format text`` on an ASCII + ``surrogateescape`` stdout
(issue #9706): a drifted ``attestation.description`` value that no ASCII stream
can encode used to kill the report with ``UnicodeEncodeError`` (exit 1) instead
of printing it and exiting with the drift status (3).

Split out of ``test_signoff_attest_description.py``, whose helpers it reuses, to
keep that file under the per-file size ratchet."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from test_signoff_attest_description import _attest_argv, _klt, _repo

#: Drift values that no ASCII stdout can encode, in *both* value positions
#: (issue #9706): a Latin-1 one (``\xNN`` escape) and a Japanese one (``\uXXXX``).
_COMMITTED_NON_ASCII = "révision café"
_FRESH_NON_ASCII = "リビジョン naïve"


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
