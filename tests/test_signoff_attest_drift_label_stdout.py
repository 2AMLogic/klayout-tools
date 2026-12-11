"""Verify drifted check labels in text and JSON on ASCII stdout (issue #9718)."""

from __future__ import annotations

import json
from pathlib import Path

from test_signoff_attest_description import (
    _CHECK,
    _attest_argv,
    _inventory,
    _klt,
    _repo,
)
from test_signoff_attest_description_ascii_stdout import _klt_ascii

_RENAMED_CHECK = "café"
_NAME_FIELD = "attestation.checks.2.name"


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

    replaced = _klt_ascii(repo, *check, stdout="ascii:replace")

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
