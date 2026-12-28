"""``klt signoff`` attestation text on an ASCII + ``surrogateescape`` stdout:
a claimant's value no ASCII stream can encode used to kill the report with
``UnicodeEncodeError`` (exit 1) instead of printing it, because
``output._printable_stdout`` gives only a *strict* stream a
``backslashreplace`` fallback.

- Issue #9706: the ``--check --format text`` drift report, whose
  ``attestation.description`` values died mid-report where the drift exit 3
  was owed.
- Issue #9708: ``--attest``'s own text report -- the ``description:`` line
  of a *passing* attestation (exit 0 owed), the check lines, notes, skips
  and the pin remedy.

Split out of ``test_signoff_attest_description.py``, whose helpers it reuses, to
keep that file under the per-file size ratchet."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from klayout_tools.cli.output import emit_success
from klayout_tools.cli.signoff_attest_cmd import (
    _print_attestation_check_text,
    _print_attestation_text,
)
from klayout_tools.signoff_attest_pin_remedy import remedy_command
from test_output import _stdout_of
from test_signoff_attest_description import (
    _CHECK,
    _CHECK_FAIL,
    _attest_argv,
    _inventory,
    _klt,
    _repo,
)
from test_signoff_attest_duration import _audit_seconds_masked

#: Drift values that no ASCII stdout can encode, in *both* value positions
#: (issue #9706): a Latin-1 one (``\xNN`` escape) and a Japanese one (``\uXXXX``).
_COMMITTED_NON_ASCII = "révision café"
_FRESH_NON_ASCII = "リビジョン naïve"


def _ascii_env(stdout: str | None = None) -> dict[str, str]:
    """A C locale with UTF-8 mode off and, unless ``stdout`` names one, no
    stdout override: Python's own ASCII stdout whose handler is
    ``surrogateescape`` (not ``strict``)."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
    env.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    if stdout is not None:
        env["PYTHONIOENCODING"] = stdout
    return env


def _klt_ascii(
    repo: Path, *args: str, stdout: str | None = None
) -> subprocess.CompletedProcess:
    """``klt signoff ARGS`` under the ASCII stdout of ``_ascii_env`` (the
    caller-chosen ``stdout`` handler overrides its own); the bytes come back
    undecoded so a test decides how strictly to read them."""
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "signoff", *args],
        cwd=repo,
        env=_ascii_env(stdout),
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


#: Text no ASCII stdout can encode, as the issue #9708 fixtures carry it (a
#: disclosure, an audit check name, a failing command's output).
_NON_ASCII = "café"
_TAIL = "échec"

#: Fails after writing a non-ASCII tail as raw UTF-8 bytes, so the tail does
#: not depend on the child's own stdout encoding.
_TAIL_FAIL = [
    sys.executable,
    "-c",
    "import sys; sys.stdout.buffer.write(b'\\xc3\\xa9chec\\n'); sys.exit(1)",
]

#: The failing sibling of ``test_signoff_attest_duration._AUDIT_SECONDS_RE``:
#: the one timed ``[FAIL] audit <name>:`` line of a failing item-10 fixture.
_FAIL_AUDIT_SECONDS_RE = re.compile(
    r"(?m)^(?P<line>\[FAIL\] audit .*\(exit \d+\) in )[0-9]+\.[0-9]s$"
)


def _fail_audit_seconds_masked(report: str) -> str:
    """``report`` with its one timed failing audit line's seconds masked
    (issue #6868: no two runs share that value)."""
    masked, found = _FAIL_AUDIT_SECONDS_RE.subn(r"\g<line><d>s", report)
    assert found == 1, report
    return masked


def _as_ascii(text: str) -> str:
    """``text`` as an ASCII stdout shows it: unencodable -> ``\\xNN``."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _attest10(repo: Path, *, description: str | None = ..., check: dict) -> list[str]:
    """``--attest 10`` argv for a UTF-8 inventory (``é`` as raw bytes, as the
    issue's reproduction writes it) whose audit check is ``check`` and whose
    disclosure is ``description``, set as for ``_inventory``."""
    inventory = repo / "attest" / "item10.json"
    document = _inventory(10, description)
    document["checks"] = [check]
    inventory.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return ["--attest", "10", "--inventory", str(inventory)]


def test_attest_text_survives_an_ascii_surrogateescape_stdout(tmp_path):
    """Issue #9708: a *passing* ``--attest`` whose disclosure holds a
    character an ASCII stdout cannot encode died with ``UnicodeEncodeError``
    (exit 1) at its ``description:`` line, after the envelope was written.
    The report is now complete with exit 0, and differs from the UTF-8 run
    only by the escaped characters."""
    repo = _repo(tmp_path)
    argv = _attest10(repo, description=_NON_ASCII, check=_CHECK)
    reference = _klt(repo, *argv, encoding="utf-8")
    assert reference.returncode == 0, reference.stderr
    assert f"description: {_NON_ASCII}\n" in reference.stdout

    ascii_run = _klt_ascii(repo, *argv)

    stderr = ascii_run.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert ascii_run.returncode == 0, stderr
    text = ascii_run.stdout.decode("ascii")  # pure ASCII: nothing slipped through
    assert "description: caf\\xe9\n" in text
    # Complete: every line of the UTF-8 report, only escaped -- but for the
    # audit line's own seconds, which no two runs share (issue #6868).
    assert _audit_seconds_masked(text) == _audit_seconds_masked(
        _as_ascii(reference.stdout)
    )


def test_attest_text_survives_a_non_ascii_check_name(tmp_path):
    """The failing sibling from the issue: an audit check *named* with a
    non-ASCII character (no disclosure) died at its ``[FAIL]`` line; it now
    prints the escaped name and keeps the exit 3 it owed."""
    repo = _repo(tmp_path)
    argv = _attest10(repo, check={"name": _NON_ASCII, "argv": _CHECK_FAIL["argv"]})
    reference = _klt(repo, *argv, encoding="utf-8")
    assert reference.returncode == 3, reference.stderr
    assert f"[FAIL] audit {_NON_ASCII}: " in reference.stdout

    ascii_run = _klt_ascii(repo, *argv)

    stderr = ascii_run.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert ascii_run.returncode == 3, stderr
    text = ascii_run.stdout.decode("ascii")
    assert "[FAIL] audit caf\\xe9: " in text
    assert _fail_audit_seconds_masked(text) == _fail_audit_seconds_masked(
        _as_ascii(reference.stdout)
    )


def test_attest_text_survives_a_non_ascii_output_tail(tmp_path):
    """A failing command's output tail is claimant text too: it prints, under
    the check line it belongs to, with the unencodable character escaped."""
    repo = _repo(tmp_path)
    argv = _attest10(repo, check={"name": "ci", "argv": _TAIL_FAIL})
    reference = _klt(repo, *argv, encoding="utf-8")
    assert reference.returncode == 3, reference.stderr
    assert f"    | {_TAIL}\n" in reference.stdout

    ascii_run = _klt_ascii(repo, *argv)

    stderr = ascii_run.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert ascii_run.returncode == 3, stderr
    text = ascii_run.stdout.decode("ascii")
    assert "    | \\xe9chec\n" in text
    assert _fail_audit_seconds_masked(text) == _fail_audit_seconds_masked(
        _as_ascii(reference.stdout)
    )


def test_attest_json_and_envelope_keep_the_original_strings_on_an_ascii_stdout(
    tmp_path,
):
    """The JSON is the contract: under the same ASCII stdout ``--format
    json`` and the ``-o`` envelope both carry the original string, which the
    text fix must not trade away."""
    repo = _repo(tmp_path)
    committed = repo / "attest" / "env.json"
    argv = _attest10(repo, description=_NON_ASCII, check=_CHECK)

    ascii_run = _klt_ascii(repo, *argv, "-o", str(committed), "--format", "json")

    assert ascii_run.returncode == 0, ascii_run.stderr.decode("ascii", "replace")
    report = json.loads(ascii_run.stdout.decode("ascii"))
    assert report["attestation"]["description"] == _NON_ASCII
    envelope = json.loads(committed.read_text(encoding="utf-8"))
    assert envelope["attestation"]["description"] == _NON_ASCII


def test_attest_text_keeps_a_handler_the_caller_chose(tmp_path):
    """``ascii:replace`` is the caller's explicit choice, made on the same C
    locale: the disclosure shows as ``caf?``, and the report keeps its layout
    and its exit status."""
    repo = _repo(tmp_path)
    argv = _attest10(repo, description=_NON_ASCII, check=_CHECK)
    reference = _klt(repo, *argv, encoding="utf-8")
    assert reference.returncode == 0, reference.stderr

    replaced = _klt_ascii(repo, *argv, stdout="ascii:replace")

    stderr = replaced.stderr.decode("ascii", "replace")
    assert "Traceback" not in stderr, stderr
    assert replaced.returncode == 0, stderr
    text = replaced.stdout.decode("ascii")
    assert "description: caf?\n" in text
    assert _audit_seconds_masked(text) == _audit_seconds_masked(
        reference.stdout.encode("ascii", "replace").decode("ascii")
    )


def _claimant_result() -> dict:
    """An attestation result carrying text no ASCII stdout can encode on
    every claimant line its two text renderers print besides the drift values
    (#9706): the bound input's path, the disclosure, a failing audit check's
    name and output tail, a note, a carried ``local_only`` check's ``argv``
    and documented suffix, and the pin remedy."""
    failed = {
        "check": "command",
        "role": "audit",
        "name": _NON_ASCII,
        "argv": [sys.executable, "-c", f"print('{_TAIL}')"],
        "cwd": ".",
        "exit_status": 1,
        "passed": False,
        "output_tail": _TAIL,
    }
    inventory = f"attest/{_TAIL}.json"
    return {
        "t1_item": 10,
        "status": "fail",
        "report": "attest/env.json",
        "drift": [],
        "fresh_status": "fail",
        "build_drift": {"state": "current"},
        "provenance": {
            "input": {"path": {"path": inventory}, "content_hash": "sha256:x"}
        },
        "attestation": {
            "check_count": 2,
            "passed_count": 1,
            "checks": [
                {
                    "check": "present",
                    "role": "hygiene",
                    "path": "README.md",
                    "passed": True,
                },
                failed,
            ],
            "description": _NON_ASCII,
        },
        "notes": [{"path": f"{_TAIL}.yml", "note": f"raw bytes differ; {_NON_ASCII}"}],
        "fresh": {"attestation": {"checks": [failed]}},
        "skipped_checks": [
            {
                "role": "cold_start",
                "name": "tb",
                "argv": [sys.executable, "-c", f"print('{_TAIL}')"],
                "cwd": ".",
                "passed": True,
                "documented_argv": ["klt", "netlist", f"{_TAIL}.spice"],
            }
        ],
        "pin_remedy": {
            "tool": "klt",
            "pinned": f"0.10.0+{_TAIL}",
            "running": "0.11.0",
            "installable": None,
            "checked": False,
            "inventories": [inventory],
            "pin_owners": {"attest/pins.json": {"key": "klt", "from": f"{_TAIL}.toml"}},
            "commands": [remedy_command(inventory, update_pin=True)],
        },
    }


def _rendered(
    monkeypatch, encoding: str, renderer: Callable[[dict], None], result: dict
) -> str:
    """``result`` through ``emit_success`` on a stdout of ``encoding`` with
    the ``surrogateescape`` handler."""
    raw = _stdout_of(monkeypatch, encoding, "surrogateescape")

    emit_success(result, "text", renderer)

    return raw.getvalue().decode(encoding)


#: Lines of ``_claimant_result()`` that both renderers print: a failing
#: check's name and output tail, a carried ``local_only`` check, the pin
#: remedy's version, inventory path, owner file and command.
_SHARED_LINES = [
    f"[FAIL] audit {_NON_ASCII}: {sys.executable} -c print('{_TAIL}') (exit 1)",
    f"    | {_TAIL}",
    (
        f"[SKIP] cold_start tb: {sys.executable} -c print('{_TAIL}') "
        "(local_only, not run; committed outcome: pass) "
        f"(validates only; documented: klt netlist {_TAIL}.spice)"
    ),
    f"pin klt 0.10.0+{_TAIL}: installability was not checked (--offline)",
    f"  attest/{_TAIL}.json",
    f"  Before re-minting attest/pins.json, set klt in {_TAIL}.toml to 0.11.0.",
    f"  {remedy_command(f'attest/{_TAIL}.json', update_pin=True)}",
]


@pytest.mark.parametrize(
    ("renderer", "own_lines"),
    [
        (
            _print_attestation_text,
            [
                f"inventory: attest/{_TAIL}.json (sha256:x)",
                f"description: {_NON_ASCII}",
            ],
        ),
        (
            _print_attestation_check_text,
            [f"[NOTE] {_TAIL}.yml: raw bytes differ; {_NON_ASCII}"],
        ),
    ],
    ids=["attest", "check"],
)
def test_every_claimant_line_is_fitted_to_an_ascii_surrogateescape_stdout(
    monkeypatch, renderer, own_lines
):
    """Issue #9708: the other lines of both ``--attest`` text renders that a
    claimant's text reaches -- the input disclosure, a failing check's name
    and output tail, a note, a carried ``local_only`` check, the pin remedy
    -- are fitted like the drift values are (#9706). The ASCII report is the
    UTF-8 one with only the unencodable characters escaped, the UTF-8 report
    keeps them readable, and the payload itself is never rewritten."""
    result = _claimant_result()
    before = json.dumps(result, ensure_ascii=False)

    reference = _rendered(monkeypatch, "utf-8", renderer, result)
    text = _rendered(monkeypatch, "ascii", renderer, result)

    for line in [*own_lines, *_SHARED_LINES]:
        assert line in reference.splitlines()
        assert _as_ascii(line) in text.splitlines()
    assert text == _as_ascii(reference)
    assert json.dumps(result, ensure_ascii=False) == before
