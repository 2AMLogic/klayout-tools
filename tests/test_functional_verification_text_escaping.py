"""Control characters in a test name never forge a result line in the
``klt functional-verification`` text report (issue #10813).

The per-test rows print each test's ``name``, the ``testbench:`` line the
testbench module or Verilog top, and a mutation row its ``killed by`` test:
values a request names and, under #10802, a caller's own command supplies.
The text renderer printed them raw, so a name holding a line break added a
line that read as a real result -- an extra ``[passed]`` row -- and an escape
code reached the terminal. Each value now goes through
:func:`cli._stdout_encoding.escaped` on its own. The assertion message keeps
its own line breaks, and the JSON report and the exit status do not change.

Hermetic: every report is a hand-built dict -- no simulator needed.

``_RAW`` is a hostile test name as a request or a caller's command may
supply it: ESC, CR, LF, BEL, BS, NUL (C0), DEL and a C1 CSI, each between
printable characters, with a ``[passed]`` row forged after the line
break. ``_SHOWN`` is the same value as the text report shows it, on one
line. The ``_CLEAN_*`` names are ordinary ones, printable non-ASCII
included.
"""

from __future__ import annotations

import copy
import json
import unicodedata

import pytest

from klayout_tools.cli import functional_verification_cmd as fv_cmd
from klayout_tools.cli import main
from klayout_tools.cli.functional_verification_cmd import (
    EXIT_PASS,
    EXIT_TESTS_FAILED,
    _print_text,
)

_RAW = "tA\x1b[31mB\rC\n[passed] fD\x07E\x08F\x00G\x7fH\x9bI"
_SHOWN = "tA\\x1b[31mB\\rC\\n[passed] fD\\x07E\\x08F\\x00G\\x7fH\\x9bI"
_CLEAN_TESTBENCH = "test_café"
_CLEAN_NAME = "test_待ち ⏱"
_CLEAN_KILLER = "test_résumé 👩‍💻"


def _mutations(killing_test: str, survivors: int = 0) -> dict:
    """The mutation block of a run with one valid proposal: killed by
    ``killing_test``, or a survivor when ``survivors`` is 1."""
    return {
        "proposal_count": 1,
        "valid_count": 1,
        "killed_count": 1 - survivors,
        "survived_count": survivors,
        "rejected_count": 0,
        "mutation_score": 1.0 - survivors,
        "results": [
            {
                "status": "survived" if survivors else "killed",
                "index": 1,
                "category": "operator",
                "file": "gcd.v",
                "line": 12,
                "first_killing_test": None if survivors else killing_test,
            }
        ],
    }


def _report(
    testbench: str, name: str, mutations: dict | None = None, *, passed: bool = False
) -> dict:
    """A serialised report for ``testbench`` with two tests, ``test_gcd`` and
    ``name``, which failed with a two-line assertion message unless
    ``passed``; ``mutations`` is its mutation block, if any."""
    report = {
        "engine": "icarus",
        "environment": {"engine_version": "13.0"},
        "hdl_toplevel": "gcd",
        "testbench": testbench,
        "status": "pass" if passed else "fail",
        "test_count": 2,
        "passed_count": 2 if passed else 1,
        "failed_count": 0 if passed else 1,
        "skipped_count": 0,
        "tests": [
            {"name": "test_gcd", "status": "passed", "sim_time_ns": 10.0},
            (
                {"name": name, "status": "passed", "sim_time_ns": 10.0}
                if passed
                else {
                    "name": name,
                    "status": "failed",
                    "error_type": "AssertionError",
                    "error_message": "first line\ncontinued",
                }
            ),
        ],
        "coverage": None,
    }
    if mutations is not None:
        report["mutation_testing"] = mutations
    return report


def _text(testbench: str, name: str, killing_test: str) -> str:
    """The text report of a failing run whose one proposal ``killing_test``
    killed, with each of the three values shown as given."""
    return (
        "engine: icarus 13.0\n"
        "hdl_toplevel: gcd\n"
        f"testbench: {testbench}\n"
        "status: fail\n"
        "tests: 2  passed: 1  failed: 1  skipped: 0\n"
        "\n"
        "[passed] test_gcd  10.0 ns\n"
        f"[failed] {name}\n"
        "    AssertionError: first line\n"
        "continued\n"
        "\n"
        "\n"
        "mutations: 1 proposed  1 valid  1 killed  0 survived  0 rejected  "
        "score: 1.00\n"
        f"  [killed] #1 operator gcd.v:12  (killed by {killing_test})\n"
    )


def _assert_no_control_characters(text: str) -> None:
    """Only the line breaks ``klt`` itself wrote may remain, never a C0, DEL
    or C1 character a test name supplied."""
    raw = [
        char for char in text if unicodedata.category(char) == "Cc" and char not in "\n"
    ]
    assert raw == []


def test_text_shows_control_characters_in_test_names_as_visible_escapes(capsys):
    """Issue #10813: the ``[failed]`` row, the ``testbench:`` line and the
    ``killed by`` name printed the test name's ESC, CR, BEL, BS, NUL, DEL and
    C1 raw, and its LF as a line of its own -- one that reads ``[passed]``.
    Each now shows as the escape ``repr`` gives it, on the line it belongs
    to, so the report has one ``[passed]`` row, the real one. The two-line
    assertion message keeps its own line break, so thirteen ``print`` calls
    still give fourteen lines: a newline in a test name forges none of
    them."""
    _print_text(_report(_RAW, _RAW, _mutations(_RAW)))

    out = capsys.readouterr().out

    assert out == _text(_SHOWN, _SHOWN, _SHOWN)
    assert sum(line.startswith("[passed]") for line in out.split("\n")) == 1
    assert out.count("\n") == 14
    _assert_no_control_characters(out)


def test_text_prints_ordinary_names_unchanged(capsys):
    """A report whose names hold no control character renders as it always
    did, printable non-ASCII included."""
    _print_text(_report(_CLEAN_TESTBENCH, _CLEAN_NAME, _mutations(_CLEAN_KILLER)))

    assert capsys.readouterr().out == _text(
        _CLEAN_TESTBENCH, _CLEAN_NAME, _CLEAN_KILLER
    )


def test_text_render_rewrites_nothing():
    """The renderer fits the values it prints and leaves the report as it
    was given."""
    report = _report(_RAW, _RAW, _mutations(_RAW))
    before = copy.deepcopy(report)

    _print_text(report)

    assert report == before


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(
    "passed, survivors, expected_exit",
    [
        (False, None, EXIT_TESTS_FAILED),
        (True, None, EXIT_PASS),
        (True, 0, EXIT_PASS),
        (True, 1, EXIT_TESTS_FAILED),
    ],
    ids=["failed", "passed", "all killed", "a survivor"],
)
def test_exit_status_and_json_do_not_depend_on_the_name(
    fmt, passed, survivors, expected_exit, capsys, monkeypatch
):
    """``survivors`` is ``None`` for a plain regression, else the number of
    proposals that survived a ``--mutations`` run. A report naming the
    hostile test in all three places gets the exit status of its verdict
    alone, in either format, and the JSON contract reports each value as it
    was given."""
    report = _report(
        _RAW,
        _RAW,
        None if survivors is None else _mutations(_RAW, survivors),
        passed=passed,
    )
    monkeypatch.setattr(fv_cmd, "run_functional_verification", lambda *_, **__: report)
    monkeypatch.setattr(
        fv_cmd, "run_functional_verification_with_mutations", lambda *_, **__: report
    )
    argv = ["functional-verification", "request.json", "--format", fmt]
    if survivors is not None:
        argv += ["--mutations", "proposals.json"]

    assert main(argv) == expected_exit

    out = capsys.readouterr().out
    if fmt == "json":
        payload = json.loads(out)
        assert payload["testbench"] == _RAW
        assert payload["tests"][1]["name"] == _RAW
    else:
        row = f"[passed] {_SHOWN}  10.0 ns" if passed else f"[failed] {_SHOWN}"
        assert f"{row}\n" in out
        _assert_no_control_characters(out)
