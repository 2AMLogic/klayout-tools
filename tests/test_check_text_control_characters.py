"""Control characters recorded in a committed report never reach the terminal
raw from a ``--check`` text render (issue #10263).

These tests cover value escaping and its use by the report renderers.
"""

from __future__ import annotations

import io
import json
import sys
import unicodedata

import pytest

from helpers.sim_report_check import _edit_report, _write
from helpers.sim_report_check import tree as tree
from klayout_tools.cli import main, sim_check_cmd
from klayout_tools.cli._stdout_encoding import escaped
from klayout_tools.cli.output import emit_success, render_check_text, render_rerun_drift
from klayout_tools.cli.signoff_attest_cmd import _print_attestation_check_text
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_pin_remedy import remedy_command

#: What a hostile report records: an ANSI colour sequence, ESC ``[`` ``31`` ``m``.
_ESCAPE = "\x1b[31m"
#: What the terminal must receive instead: four visible characters.
_SHOWN = "\\x1b[31m"
#: The sequence that ends the colour, and its shown form.
_RESET = "\x1b[0m"
_RESET_SHOWN = "\\x1b[0m"
#: Every Unicode ``Cc`` character: C0, DEL, then C1.
_CONTROLS = "".join(map(chr, (*range(0x20), 0x7F, *range(0x80, 0xA0))))


def test_escaped_shows_each_control_character_as_a_visible_escape():
    """Issue #10263: a control character a report recorded prints as the escape
    ``repr`` gives it, on any stdout; everything else is left as it is."""
    assert (
        escaped("a\tb\nc\r\x1b[0md\x7f\x85\x9b")
        == "a\\tb\\nc\\r\\x1b[0md\\x7f\\x85\\x9b"
    )
    assert escaped(_CONTROLS) == "".join(repr(char)[1:-1] for char in _CONTROLS)
    assert escaped(_CONTROLS).isascii()
    assert escaped("café.gds 👩\u200d💻") == "café.gds 👩\u200d💻"
    assert escaped("") == ""
    assert escaped(None) == "None"


def _assert_no_control_characters(text: str) -> None:
    """Only the line breaks ``klt`` itself wrote may remain, never a C0, DEL
    or C1 character a report supplied."""
    raw = [char for char in text if unicodedata.category(char) == "Cc" and char != "\n"]
    assert raw == []


def _check_result():
    """A cheap-mode ``--check`` payload with a control character in every
    report-derived value its text render prints."""
    return {
        "report": "reports/r" + _ESCAPE + ".json",
        "status": "drif" + _ESCAPE + "ted",
        "checks": [
            {"field": "provenance.layout", "match": True},
            {
                "field": "provenance.spe" + _ESCAPE,
                "match": False,
                "file": "in" + _ESCAPE + ".gds",
                "expected": "aaa",
                "actual": "b\nc",
            },
            {
                "field": "input.gds",
                "match": False,
                "expected": "ddd",
                "actual": None,
                "input_not_found": {
                    "resolved": "x" + _ESCAPE + ".gds",
                    "found_relative_to_report": "y\rgds",
                    "resolved_repo_root": "/r\x9boot",
                },
            },
            {
                "field": "deck",
                "match": False,
                "expected": "eee",
                "actual": None,
                "deck_not_found": {
                    "resolved": "d" + _ESCAPE + ".lylvs",
                    "name": "n" + _ESCAPE + ".lylvs",
                    "packaged_dir": "/p\x7fkg",
                    "hint": "h\x1bint",
                },
            },
            {
                "field": "bare-deck",
                "match": False,
                "expected": "fff",
                "actual": None,
                "deck_not_found": {
                    "resolved": "b" + _ESCAPE + ".lylvs",
                    "name": None,
                    "packaged_dir": "/pkg",
                    "hint": "i\nnt",
                },
            },
        ],
        "skipped": [{"field": "s" + _ESCAPE + "kip", "reason": "r\neason"}],
        "advisories": [
            {"field": "a" + _ESCAPE + "dv", "report": "r" + _ESCAPE, "current": "c\tur"}
        ],
    }


_CHECK_TEXT = (
    f"report: reports/r{_SHOWN}.json\n"
    f"status: drif{_SHOWN}ted\n"
    "  [OK] provenance.layout\n"
    f"  [DRIFTED] provenance.spe{_SHOWN}\n"
    f"      file:     in{_SHOWN}.gds\n"
    "      expected: aaa\n"
    "      actual:   b\\nc\n"
    "  [DRIFTED] input.gds\n"
    "      expected: ddd\n"
    f"      actual:   None (input not found: x{_SHOWN}.gds)\n"
    "      note:     it exists relative to the report's own directory (y\\rgds); "
    "--check resolves relative paths against the current working directory "
    "-- re-run from there\n"
    "      repo root: /r\\x9boot\n"
    "  [DRIFTED] deck\n"
    "      expected: eee\n"
    f"      actual:   None (deck not found: d{_SHOWN}.lylvs; packaged name "
    f"'n{_SHOWN}.lylvs' not in /p\\x7fkg)\n"
    "      note:     h\\x1bint\n"
    "  [DRIFTED] bare-deck\n"
    "      expected: fff\n"
    f"      actual:   None (deck not found: b{_SHOWN}.lylvs)\n"
    "      note:     i\\nnt\n"
    f"  [SKIPPED] s{_SHOWN}kip: r\\neason\n"
    f"  [DRIFT] a{_SHOWN}dv: r{_SHOWN} (report) vs c\\tur (current)\n"
)


def test_check_text_shows_report_control_characters_as_escapes(capsys):
    render_check_text(_check_result())

    out = capsys.readouterr().out

    assert out == _CHECK_TEXT
    _assert_no_control_characters(out)
    # Twenty-two ``print`` calls still give twenty-two lines: a recorded
    # newline forges none of them.
    assert out.count("\n") == 22


def test_check_text_keeps_clean_output_and_printable_non_ascii(capsys):
    """A report without control characters renders as it always did."""
    result = {
        "report": "reports/café.gds",
        "status": "match",
        "checks": [
            {
                "field": "provenance.layout",
                "match": False,
                "file": "café 👩‍💻.gds",
                "expected": "aaa",
                "actual": "bbb",
            }
        ],
        "skipped": [{"field": "s", "reason": "r"}],
        "advisories": [{"field": "a", "report": "r", "current": "c"}],
    }

    render_check_text(result)

    assert capsys.readouterr().out == (
        "report: reports/café.gds\n"
        "status: match\n"
        "  [DRIFTED] provenance.layout\n"
        "      file:     café 👩‍💻.gds\n"
        "      expected: aaa\n"
        "      actual:   bbb\n"
        "  [SKIPPED] s: r\n"
        "  [DRIFT] a: r (report) vs c (current)\n"
    )


def _drift_result():
    """A ``--rerun`` / ``signoff --check`` payload with a control character in
    every report-derived value its text render prints."""
    return {
        "report": "env" + _ESCAPE + ".json",
        "status": "drifted",
        "doc_drift": True,
        "shape_mismatch": {
            "field": "prov" + _ESCAPE + ".input",
            "keys_committed": ["a" + _ESCAPE, "b\n"],
            "keys_fresh": ["c\r"],
            "note": "n" + _ESCAPE + "ote",
        },
        "drift": [
            {"field": "attestation.x", "committed": "c" + _ESCAPE, "fresh": ["f\n"]},
            {
                "field": "attestation.checks.2.name",
                "committed": "ci",
                "fresh": "caf" + _ESCAPE + "é",
                "check": {
                    "role": "au" + _ESCAPE + "dit",
                    "check": "command",
                    "name": "caf" + _ESCAPE + "é",
                },
            },
        ],
        "not_compared": [{"field": "prov" + _ESCAPE + ".gds_sha256", "committed": "z"}],
        "build_skew": {
            "state": "build_only",
            "fields": [{"field": "build" + _ESCAPE + ".x"}],
        },
        "doc_drift_fields": [{"field": "doc" + _ESCAPE + ".x"}],
    }


#: The drift render of :func:`_drift_result`; ``{escape}`` is the shown control
#: character and ``{e}`` the shown ``é``, which depends on the stdout.
_DRIFT_TEXT = (
    "report: env{escape}.json\n"
    "status: drifted\n"
    "doc_drift: true\n"
    "shape_mismatch: prov{escape}.input binds a{escape}, b\\n committed vs "
    "c\\r fresh across releases. n{escape}ote\n"
    "\n"
    "drift:\n"
    "  attestation.x:\n"
    "      committed: 'c{escape}'\n"
    "      fresh:     ['f\\n']\n"
    "  attestation.checks.2.name  [au{escape}dit command caf{escape}{e}]:\n"
    "      committed: 'ci'\n"
    "      fresh:     'caf{escape}{e}'\n"
    "\n"
    "not compared (provenance fields absent from the fresh report):\n"
    "  prov{escape}.gds_sha256\n"
    "build_skew: rendered by a different klt build (grading ruleset unchanged) "
    "-- excluded from the verdict: build{escape}.x\n"
    "\n"
    "doc drift (checklist wording -- excluded from the verdict):\n"
    "  doc{escape}.x\n"
)


def test_rerun_drift_shows_report_control_characters_as_escapes(capsys):
    render_rerun_drift(_drift_result())

    out = capsys.readouterr().out

    assert out == _DRIFT_TEXT.format(escape=_SHOWN, e="é")
    _assert_no_control_characters(out)


def test_rerun_drift_keeps_clean_output_and_printable_non_ascii(capsys):
    """A report without control characters renders as it always did."""
    result = {
        "report": "env.json",
        "status": "drifted",
        "drift": [
            {
                "field": "attestation.checks.2.name",
                "committed": "ci",
                "fresh": "café",
                "check": {"role": "audit", "check": "command", "name": "café"},
            }
        ],
    }

    render_rerun_drift(result)

    assert capsys.readouterr().out == (
        "report: env.json\n"
        "status: drifted\n"
        "\n"
        "drift:\n"
        "  attestation.checks.2.name  [audit command café]:\n"
        "      committed: 'ci'\n"
        "      fresh:     'café'\n"
    )


def test_rerun_drift_build_skew_line_without_field_names_is_unchanged(capsys):
    """The one ``build_skew:`` line with no names to escape renders as before."""
    result = {
        "report": "env.json",
        "status": "drifted",
        "drift": [],
        "build_skew": {"state": "unverifiable", "fields": []},
    }

    render_rerun_drift(result)

    assert capsys.readouterr().out == (
        "report: env.json\n"
        "status: drifted\n"
        "build_skew: build identity unverifiable (a +unknown install records "
        "no git facts) -- excluded from the verdict\n"
    )


def _stdout_of(monkeypatch, encoding, errors):
    """Swap in a stdout of ``encoding`` with the given handler; return its bytes."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding=encoding, errors=errors, write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    return raw


@pytest.mark.parametrize(
    ("encoding", "errors", "shown"),
    [
        ("utf-8", "strict", "é"),
        ("cp1252", "strict", "é"),
        ("ascii", "surrogateescape", "\\xe9"),
    ],
)
def test_renderers_escape_on_every_stdout_handler(monkeypatch, encoding, errors, shown):
    """The escapes are ASCII, so they survive a strict legacy stdout and the
    C-locale one, where the ``é`` beside them is fitted by
    ``encodable_on_stdout`` exactly as before (issue #9706)."""
    raw = _stdout_of(monkeypatch, encoding, errors)

    render_check_text(_check_result())
    render_rerun_drift(_drift_result())

    out = raw.getvalue().decode(encoding)
    _assert_no_control_characters(out)
    assert out == _CHECK_TEXT + _DRIFT_TEXT.format(escape=_SHOWN, e=shown)
    assert sys.stdout.errors == errors


def test_sim_check_text_escapes_error_diagnosis_and_note(capsys):
    """The lines ``klt sim --check`` adds after the shared check list."""
    sim_check_cmd._render(
        {
            "report": "sim.json",
            "status": "drifted",
            "checks": [
                {
                    "field": "environment.netlist_closure[0].sha256",
                    "match": False,
                    "expected": "aaa",
                    "actual": None,
                    "error": "closure file not found: red" + _ESCAPE + ".gds\n",
                }
            ],
            "diagnosis": "in" + _ESCAPE + "determinate",
            "note": "n\x9bote",
        }
    )

    out = capsys.readouterr().out

    assert out == (
        "report: sim.json\n"
        "status: drifted\n"
        "  [DRIFTED] environment.netlist_closure[0].sha256\n"
        "      expected: aaa\n"
        "      actual:   None\n"
        f"      error: closure file not found: red{_SHOWN}.gds\\n\n"
        f"diagnosis: in{_SHOWN}determinate\n"
        "note: n\\x9bote\n"
    )
    _assert_no_control_characters(out)


def test_sim_check_cli_keeps_a_recorded_escape_off_the_terminal(tree, capsys):
    """End to end: the exit codes are the ones owed before, the text render
    shows the escape, and ``--format json`` still carries the recorded path."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc)
    recorded = _ESCAPE + "RED" + _RESET + ".gds"
    _edit_report(report, lambda env: env["netlist_closure"][0].update(path=recorded))

    assert main(["sim", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    _assert_no_control_characters(out)
    shown = tmp / (_SHOWN + "RED" + _RESET_SHOWN + ".gds")
    assert f"error: closure file not found: {shown}" in out

    assert main(["sim", "--check", report, "--format", "json"]) == 3
    wire = capsys.readouterr().out
    assert _ESCAPE not in wire
    envelope = json.loads(wire)
    expected = f"closure file not found: {tmp / recorded}"
    assert envelope["checks"][0]["error"] == expected


def test_attest_check_cli_keeps_carried_values_off_the_terminal(tmp_path, capsys):
    """``signoff --attest --check`` composes its own ``[FAIL]`` and ``[SKIP]``
    lines from a carried ``local_only`` check, after the shared drift render:
    the committed error, output tail and arguments are escaped there too."""
    for name in (".git", "tb", "attest"):
        (tmp_path / name).mkdir()
    (tmp_path / "tb" / "a.spice").write_text("* a\n")
    argv = [str(tmp_path / "no-such-tool"), _ESCAPE + "arg\n"]
    document = {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 9,
        "pins": {
            "pdk": {"name": "sky130A", "revision": "0fe599b2" * 5},
            "tools": {"ngspice": "42"},
        },
        "testbenches": [
            {"path": "tb/a.spice", "cold_start": {"argv": argv, "local_only": True}}
        ],
    }
    inventory = tmp_path / "attest" / "item9.json"
    inventory.write_text(json.dumps(document))
    envelope = build_attestation(9, str(inventory))
    checks = envelope["attestation"]["checks"]
    [command] = [check for check in checks if check["check"] == "command"]
    command["error"] = "gone " + _ESCAPE + "\n[PASS] forged"
    # VT and NEL are values to show, not row breaks; the last row is empty.
    command["output_tail"] = "row " + _ESCAPE + "\nrow\x0btwo\x85three\n\n"
    committed = tmp_path / "attest" / "env.json"
    committed.write_text(render_envelope(envelope))

    args = ["signoff", "--attest", "9", "--inventory", str(inventory)]
    assert main([*args, "--check", str(committed), "--format", "text"]) == 3

    out = capsys.readouterr().out
    _assert_no_control_characters(out)
    lines = out.splitlines()
    ran = f"cold_start tb/a.spice: {argv[0]} {_SHOWN}arg\\n"
    assert f"[FAIL] {ran} (gone {_SHOWN}\\n[PASS] forged)" in lines
    start = lines.index(f"    | row {_SHOWN}")
    assert lines[start + 1 : start + 3] == ["    | row\\x0btwo\\x85three", "    | "]
    assert not lines[start + 3].startswith("    |")
    skipped = ran.replace("tb/a.spice", "cold_start")  # No testbench is kept.
    assert f"[SKIP] {skipped} (local_only, not run; committed outcome: fail)" in lines


def test_attest_check_text_escapes_notes_and_pin_remedy(capsys):
    """The other lines the attestation renderer adds: a note's path (from the
    inventory) and the pin remedy's recorded version and inventory paths."""
    result = {
        "report": "env.json",
        "status": "match",
        "drift": [],
        "fresh_status": "fail",
        "build_drift": {"state": "current"},
        "notes": [{"path": "n" + _ESCAPE + ".yml", "note": "raw bytes differ"}],
        "fresh": {"attestation": {"checks": []}},
        "pin_remedy": {
            "tool": "klt",
            "pinned": "1.0" + _ESCAPE,
            "running": "1.1",
            "installable": None,
            "checked": False,
            "inventories": ["i\n.json"],
            "commands": [remedy_command("i\n.json", update_pin=True)],
        },
    }
    before = json.dumps(result)

    _print_attestation_check_text(result)

    out = capsys.readouterr().out
    _assert_no_control_characters(out)
    lines = out.splitlines()
    assert f"[NOTE] n{_SHOWN}.yml: raw bytes differ" in lines
    assert f"pin klt 1.0{_SHOWN}: installability was not checked (--offline)" in lines
    assert (
        r"  'i\n.json' contains a control character. "
        "See pin_remedy.commands in --format json."
    ) in lines
    assert not any(line.startswith("  klt ") for line in lines)
    assert json.dumps(result) == before


@pytest.mark.parametrize("renderer", [render_check_text, render_rerun_drift])
def test_json_output_and_payload_are_untouched(capsys, renderer):
    """``--format json`` is the contract and does not change: it escapes on the
    wire, and a text render never rewrites the payload it was given."""
    result = _check_result() if renderer is render_check_text else _drift_result()
    before = json.dumps(result)

    emit_success(result, "json", text_renderer=renderer)

    wire = capsys.readouterr().out
    assert _ESCAPE not in wire
    assert json.loads(wire) == result
    emit_success(result, "text", text_renderer=renderer)
    _assert_no_control_characters(capsys.readouterr().out)
    assert json.dumps(result) == before
