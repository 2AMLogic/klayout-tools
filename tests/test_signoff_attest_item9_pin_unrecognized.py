"""``klt signoff --attest 9``: a ``pins`` key klt does not interpret is visible
in the output instead of absent from it (issue #9694).

Only ``pins.pdk`` and ``pins.tools`` are read. Any other key -- ``exceptions``
included -- is passthrough: never validated, never compared to cited evidence.
It used to leave no trace, so a green ``[PASS] pin ...`` block sat beside an
object klt had never looked at.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.signoff_item9 import OK_ARGV, PINS, make_inventory, make_repo
from klayout_tools import signoff_attest_command as command_module
from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_text import attestation_check_line

_NG_REF = {"from": "config/toolchain.json", "key": "tools.ngspice.commit"}
_EXCEPTIONS = [{"models_lib_sha256": "ab" * 32}, {"stamp_scoep": "x", "bogus": 1}]


def _inventory(tmp_path, **pins) -> tuple[Path, str]:
    repo = make_repo(tmp_path)
    return repo, make_inventory(
        repo,
        pins={**PINS, **pins},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )


def _pin_roles(envelope: dict) -> list[str]:
    return [c["role"] for c in envelope["attestation"]["checks"] if c["check"] == "pin"]


def _unrecognized(envelope: dict) -> list[dict]:
    return [
        c
        for c in envelope["attestation"]["checks"]
        if c["check"] == "pin" and c["role"] == "unrecognized"
    ]


def test_an_extra_pins_key_emits_exactly_one_unrecognized_check(tmp_path):
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    envelope = build_attestation(9, inventory)

    assert _unrecognized(envelope) == [
        {
            "check": "pin",
            "role": "unrecognized",
            "key": "exceptions",
            "passed": True,
            "ignored": True,
        }
    ]
    # It reports; it never fails the attestation.
    assert envelope["status"] == "pass"


def test_unrecognized_checks_are_sorted_by_key_not_inventory_order(tmp_path):
    _, inventory = _inventory(tmp_path, zeta=1, exceptions=[], alpha={})

    envelope = build_attestation(9, inventory)

    assert [c["key"] for c in _unrecognized(envelope)] == [
        "alpha",
        "exceptions",
        "zeta",
    ]
    assert _pin_roles(envelope) == ["pdk", "tools"] + ["unrecognized"] * 3


def test_a_misspelled_pins_key_is_named_not_swallowed(tmp_path):
    # The shape in the issue: a typo'd key under ``pins`` used to disable the
    # declaration it was written to make while the attestation stayed green.
    _, inventory = _inventory(tmp_path, exceptoins=_EXCEPTIONS)

    envelope = build_attestation(9, inventory)

    assert [c["key"] for c in _unrecognized(envelope)] == ["exceptoins"]


def test_exceptions_as_list_or_object_each_get_one_check(tmp_path):
    for value in (_EXCEPTIONS, {"models_lib_sha256": "ab" * 32}):
        _, inventory = _inventory(
            tmp_path / str(type(value).__name__), exceptions=value
        )

        envelope = build_attestation(9, inventory)

        assert [c["key"] for c in _unrecognized(envelope)] == ["exceptions"]


def test_the_value_is_not_echoed_into_the_envelope(tmp_path):
    # klt did not interpret it, so it must not read as though klt vouched for it.
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    check = _unrecognized(build_attestation(9, inventory))[0]

    assert set(check) == {"check", "role", "key", "passed", "ignored"}


def test_pdk_and_tools_only_pins_add_no_check(tmp_path):
    _, inventory = _inventory(tmp_path)  # the default PINS fixture

    envelope = build_attestation(9, inventory)

    assert _unrecognized(envelope) == []
    assert _pin_roles(envelope) == ["pdk", "tools"]
    assert "unrecognized" not in render_envelope(envelope)
    assert "ignored" not in render_envelope(envelope)


def test_an_extra_key_changes_the_envelope_only_by_its_own_checks(tmp_path):
    plain = build_attestation(9, _inventory(tmp_path / "plain")[1])
    extra = build_attestation(
        9, _inventory(tmp_path / "extra", exceptions=_EXCEPTIONS)[1]
    )

    kept = [c for c in extra["attestation"]["checks"] if c["role"] != "unrecognized"]

    assert kept == plain["attestation"]["checks"]
    assert (
        extra["attestation"]["check_count"] == plain["attestation"]["check_count"] + 1
    )
    assert extra["attestation"]["passed_count"] == (
        plain["attestation"]["passed_count"] + 1
    )


def test_a_non_object_pins_block_is_graded_as_before(tmp_path):
    repo = make_repo(tmp_path)
    inventory = make_inventory(
        repo,
        pins=["exceptions"],
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )

    envelope = build_attestation(9, inventory)

    assert _unrecognized(envelope) == []
    assert envelope["status"] == "fail"
    assert _pin_roles(envelope) == ["pdk", "tools"]


def test_reference_form_pins_keep_their_provenance_beside_an_extra_key(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "config").mkdir()
    (repo / "config" / "toolchain.json").write_text(
        json.dumps({"tools": {"ngspice": {"commit": "a1b2c3d4e5f6"}}})
    )
    inventory = make_inventory(
        repo,
        pins={**PINS, "tools": {"ngspice": _NG_REF}, "exceptions": _EXCEPTIONS},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )

    envelope = build_attestation(9, inventory)

    tools = next(c for c in envelope["attestation"]["checks"] if c["role"] == "tools")
    assert tools["resolved_from"] == {"ngspice": _NG_REF}
    assert tools["value"] == {"ngspice": "a1b2c3d4e5f6"}
    (note,) = _unrecognized(envelope)
    assert "resolved_from" not in note


def test_a_failing_pin_still_fails_beside_an_unrecognized_key(tmp_path):
    _, inventory = _inventory(tmp_path, pdk={"name": "sky130A"}, exceptions=[])

    envelope = build_attestation(9, inventory)

    assert envelope["status"] == "fail"
    assert [
        c["passed"] for c in envelope["attestation"]["checks"] if c["role"] == "pdk"
    ] == [False]
    assert [c["key"] for c in _unrecognized(envelope)] == ["exceptions"]


def test_text_line_is_a_note_not_a_pass():
    check = {
        "check": "pin",
        "role": "unrecognized",
        "key": "exceptions",
        "passed": True,
        "ignored": True,
    }

    assert (
        attestation_check_line(check) == "[NOTE] pin exceptions: not interpreted by klt"
    )


def test_attest_text_output_prints_the_note_and_exits_zero(tmp_path, capsys):
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    code = main(["signoff", "--attest", "9", "--inventory", inventory])

    out = capsys.readouterr().out
    assert code == 0
    assert "[NOTE] pin exceptions: not interpreted by klt" in out
    assert "[PASS] pin exceptions" not in out
    assert "[PASS] pin pdk" in out
    assert "[PASS] pin tools" in out


def test_attest_json_output_carries_the_check(tmp_path, capsys):
    _, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory, "--format", "json"]
    )

    assert code == 0
    assert [c["key"] for c in _unrecognized(json.loads(capsys.readouterr().out))] == [
        "exceptions"
    ]


def test_check_round_trips_an_envelope_that_carries_the_note(tmp_path, capsys):
    repo, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    capsys.readouterr()

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["status"] == "match"


def _write_pre_note_envelope(repo: Path, inventory: str) -> Path:
    """Model an older attestation for the same inventory, with no pin notes."""
    old = build_attestation(9, inventory)
    (note,) = _unrecognized(old)
    attestation = old["attestation"]
    attestation["checks"].remove(note)
    attestation["check_count"] -= 1
    attestation["passed_count"] -= 1
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(old))
    return committed


def test_check_of_an_envelope_minted_before_the_change_reports_drift(tmp_path, capsys):
    # The added check is whole-list drift. Re-attesting clears it.
    repo, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)
    committed = _write_pre_note_envelope(repo, inventory)
    capsys.readouterr()

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 3
    assert report["status"] == "drifted"
    assert report["fresh_status"] == "pass"
    assert "attestation.checks" in {entry["field"] for entry in report["drift"]}

    # Re-attesting is the documented cure.
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


#: Keys a text line must not print raw, and how it shows them. A non-ASCII key
#: crashed the render on an ASCII stdout (UnicodeEncodeError, exit 1 for an
#: inventory that exits 0 on the merge base); a newline turned one check into
#: two physical lines. The JSON keeps the original string either way.
_ODD_KEYS = {
    "r\u00e9vision": "r\\xe9vision",
    "vendor\nmetadata": "vendor\\nmetadata",
    "\u30ec\u30d3\u30e5\u30fc": "\\u30ec\\u30d3\\u30e5\\u30fc",
    "back\\slash": "back\\\\slash",
}


@pytest.mark.parametrize(("key", "shown"), _ODD_KEYS.items())
def test_text_line_shows_the_key_as_one_ascii_line(key, shown):
    check = {
        "check": "pin",
        "role": "unrecognized",
        "key": key,
        "passed": True,
        "ignored": True,
    }

    line = attestation_check_line(check)

    assert line == f"[NOTE] pin {shown}: not interpreted by klt"
    assert line.isascii()
    assert len(line.splitlines()) == 1


class _SteppedClock:
    """Stand-in for the ``time`` module: ``monotonic`` advances ``step`` seconds
    per reading, so a command timed with a start and an end reading lasts
    exactly ``step`` -- a rounded ``duration_s`` that does not depend on the
    host."""

    def __init__(self, step: float) -> None:
        self._now = 0.0
        self._step = step

    def monotonic(self) -> float:
        self._now += self._step
        return self._now


#: The text drift report prints each fresh check as a dict repr, so the rounded
#: cold-start wall time appears as ``'duration_s': 0.1``.
_DURATION_S = re.compile(rb"('duration_s': )\d+(?:\.\d+)?")


def _without_wall_time(report: bytes) -> bytes:
    """``report`` with the numeric ``duration_s`` replaced by a placeholder and
    every other byte untouched. It fails if the field is absent, so the
    comparison cannot pass by the field having disappeared from the report."""
    blanked, count = _DURATION_S.subn(rb"\1<seconds>", report)
    assert count, "the fresh cold-start check carries no duration_s"
    return blanked


def _klt_ascii(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """``klt signoff ARGS`` from ``repo`` under a C-locale, non-UTF-8-mode
    interpreter: stdout is ASCII with the ``surrogateescape`` handler, which
    ``_printable_stdout`` leaves alone (the caller or runtime chose it)."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
    env.update(LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", "signoff", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        check=False,
    )


def test_check_of_old_envelope_with_non_ascii_pin_on_ascii_stdout(
    tmp_path, capsys, monkeypatch
):
    key = "r\u00e9vision"
    repo, inventory = _inventory(tmp_path, **{key: _EXCEPTIONS})
    committed = _write_pre_note_envelope(repo, inventory)
    argv = ["--attest", "9", "--inventory", inventory, "--check", str(committed)]
    capsys.readouterr()
    with monkeypatch.context() as clock:
        clock.setattr(command_module, "time", _SteppedClock(0.7))
        assert main(["signoff", *argv]) == 3
    reference = capsys.readouterr().out
    assert "status: drifted" in reference
    assert "  attestation.checks:" in reference
    assert key in reference

    run = _klt_ascii(repo, *argv)

    assert run.returncode == 3, run.stderr.decode("utf-8", "replace")
    assert b"Traceback" not in run.stderr
    # Compare the complete report, including the nested fresh check list. The
    # cold-start ``duration_s`` is the one measured value in it, and the two
    # runs time their own launch (the reference above reads 0.7 s from the
    # stepped clock), so only that number is blanked on both sides.
    assert _without_wall_time(run.stdout) == _without_wall_time(
        reference.encode("ascii", "backslashreplace")
    )

    json_run = _klt_ascii(repo, *argv, "--format", "json")
    assert json_run.returncode == 3, json_run.stderr.decode("utf-8", "replace")
    report = json.loads(json_run.stdout)
    assert report["status"] == "drifted"
    assert report["fresh_status"] == "pass"
    assert [c["key"] for c in _unrecognized(report["fresh"])] == [key]


@pytest.mark.parametrize(("key", "shown"), _ODD_KEYS.items())
def test_odd_key_text_report_is_complete_on_an_ascii_stdout(tmp_path, key, shown):
    repo, inventory = _inventory(tmp_path, **{key: _EXCEPTIONS})
    envelope_path = repo / "evidence" / "item9.json"
    envelope_path.parent.mkdir()

    run = _klt_ascii(
        repo, "--attest", "9", "--inventory", inventory, "-o", str(envelope_path)
    )

    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")
    assert b"Traceback" not in run.stderr
    out = run.stdout.decode("ascii")  # strict: every byte the stream got is ASCII
    notes = [line for line in out.splitlines() if "not interpreted by klt" in line]
    assert notes == [f"[NOTE] pin {shown}: not interpreted by klt"]
    # Complete: the summary and the checks after the note were still printed.
    passed, total = out.split("checks: ")[1].split(" passed")[0].split("/")
    assert passed == total
    assert "[PASS] pin tools" in out
    # The committed envelope keeps the original key.
    written = json.loads(envelope_path.read_text(encoding="utf-8"))
    assert [c["key"] for c in _unrecognized(written)] == [key]


@pytest.mark.parametrize("key", _ODD_KEYS)
def test_odd_key_json_report_keeps_the_original_key_on_an_ascii_stdout(tmp_path, key):
    repo, inventory = _inventory(tmp_path, **{key: _EXCEPTIONS})

    run = _klt_ascii(
        repo, "--attest", "9", "--inventory", inventory, "--format", "json"
    )

    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")
    assert [c["key"] for c in _unrecognized(json.loads(run.stdout))] == [key]


def test_a_misspelled_key_keeps_the_pin_grade_but_is_drift_for_check(tmp_path, capsys):
    # What docs/cli/signoff.md promises about a typo (issue #9694 review): the
    # grade is unchanged and the attestation passes, yet renaming a key edits
    # the inventory, so ``--check`` against the envelope minted before the
    # edit reports drift at the inventory's hash and at the renamed key.
    repo, inventory = _inventory(tmp_path, exceptions=_EXCEPTIONS)
    committed = repo / "evidence" / "item9.json"
    committed.parent.mkdir()
    committed.write_text(render_envelope(build_attestation(9, inventory)))
    renamed = make_inventory(
        repo,
        pins={**PINS, "exceptoins": _EXCEPTIONS},
        testbenches=["tb/a.spice"],
        cold_start={"argv": OK_ARGV},
    )
    assert renamed == inventory  # the same file, edited in place
    capsys.readouterr()

    code = main(
        ["signoff", "--attest", "9", "--inventory", inventory]
        + ["--check", str(committed), "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    fields = {entry["field"] for entry in report["drift"]}
    assert code == 3
    assert report["status"] == "drifted"
    assert report["fresh_status"] == "pass"  # the pin grade did not change
    assert "provenance.input.content_hash" in fields
    assert any(
        f.startswith("attestation.checks.") and f.endswith(".key") for f in fields
    )
    assert [c["key"] for c in _unrecognized(report["fresh"])] == ["exceptoins"]
