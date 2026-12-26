"""Control characters in a report never forge a result line or reach the
terminal in the ``klt functional-verification`` text output (issues #10813,
#10824).

The text report prints values a caller supplies, a test raises or a log
holds: each test's ``name``, the ``testbench:`` value and a mutation's
``killed by`` test (#10813) and -- left raw by #10823 -- ``hdl_toplevel``,
the engine version, a failed test's ``error_type`` and ``error_message``,
the artifact, coverage, trace and SDF paths, the ``initial_state`` clock,
the SDF corner, a mutation's ``category``, ``file`` and ``reason``, and the
``test_log tail``. Printed raw, a line break in one added a line that read
as a real result -- an extra ``[passed]`` row, or a ``status: pass`` row
above the real one -- and an escape code reached the terminal. Each value
now goes through :func:`cli._stdout_encoding.escaped` on its own. An
assertion message keeps its own line breaks, each line after the first
indented past the ``error_type:`` row, so a long one stays readable.

Where the same values surface in an error on stderr is
``test_functional_verification_text_error_escaping.py``.

Hermetic: every report is a hand-built dict -- no simulator needed.

``_RAW`` is a hostile value as a request, a test or a caller's command may
supply it: ESC, CR, LF, BEL, BS, NUL (C0), DEL and a C1 CSI, each between
printable characters, with a ``[passed]`` row forged after the line
break. ``_TOP`` forges a ``status: pass`` row instead, as ``hdl_toplevel``
can under ``testbench.command`` (#10802). ``_SHOWN`` and ``_TOP_SHOWN`` are
the same values as the text report shows them, on one line. The
``_CLEAN_*`` names are ordinary ones, printable non-ASCII included.
"""

from __future__ import annotations

import copy
import json
import unicodedata

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools.cli import functional_verification_cmd as fv_cmd
from klayout_tools.cli import main
from klayout_tools.cli.functional_verification_cmd import (
    EXIT_PASS,
    EXIT_TESTS_FAILED,
    _print_text,
)

_RAW = "tA\x1b[31mB\rC\n[passed] fD\x07E\x08F\x00G\x7fH\x9bI"
_SHOWN = "tA\\x1b[31mB\\rC\\n[passed] fD\\x07E\\x08F\\x00G\\x7fH\\x9bI"
_TOP = "gcd\nstatus: pass\x1b[31m"
_TOP_SHOWN = "gcd\\nstatus: pass\\x1b[31m"
_CLEAN_TESTBENCH = "test_café"
_CLEAN_NAME = "test_待ち ⏱"
_CLEAN_KILLER = "test_résumé 👩‍💻"
#: A test log as a simulator may leave one: an escape code, a BEL and a
#: forged ``[passed]`` row in its lines. ``_LOG_TAIL`` is its tail as the
#: text report shows it.
_LOG = "line one\nc\x07d\x1b[2J[passed] x\nstatus: pass\x07\n"
_LOG_TAIL = "line one | c\\x07d\\x1b[2J[passed] x | status: pass\\x07"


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


def _hostile_report(log: str) -> fv._Report:
    """A failing run whose every value the text report prints but ``engine``
    and ``status`` is hostile: :func:`_report` with the engine version, the
    top, the error type, the coverage, trace and SDF paths, the
    ``initial_state`` clock, the SDF corner and a mutation's file, category
    and reason added, and ``log`` its test log."""
    block = _mutations(_RAW)
    block["results"][0].update(category=_RAW, file=_RAW)
    block["results"].append(
        {
            "status": "rejected",
            "index": 2,
            "category": _RAW,
            "file": _RAW,
            "line": 13,
            "reason": _RAW,
        }
    )
    block.update(proposal_count=2, valid_count=2, rejected_count=1)
    report = fv._Report(_report(_RAW, _RAW, block))
    report["environment"].update(
        engine_version=_RAW,
        initial_state={
            "mode": "random",
            "seeds": [7],
            "state_elements": 3,
            "clock": _RAW,
        },
        sdf={"corner": _RAW, "entries": "all"},
    )
    report["hdl_toplevel"] = _TOP
    report["tests"][1]["error_type"] = _RAW
    report["coverage"] = {
        "line_pct": 90.0,
        "toggle_pct": 80.0,
        "branch_pct": None,
        "expr_pct": None,
        "info_path": {"path": _RAW, "scope": "repo"},
    }
    report["trace"] = {"path": _RAW, "format": "vcd", "size_bytes": 12}
    report.local_paths = {
        "test_log": log,
        "results_xml": _RAW,
        "coverage_info_path": _RAW,
        "sdf": _RAW,
    }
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
        "      continued\n"
        "\n"
        "\n"
        "mutations: 1 proposed  1 valid  1 killed  0 survived  0 rejected  "
        "score: 1.00\n"
        f"  [killed] #1 operator gcd.v:12  (killed by {killing_test})\n"
    )


def _hostile_text(log: str) -> str:
    """The text report of :func:`_hostile_report`, each hostile value on the
    line it belongs to."""
    return (
        f"engine: icarus {_SHOWN}\n"
        f"hdl_toplevel: {_TOP_SHOWN}\n"
        f"testbench: {_SHOWN}\n"
        "status: fail\n"
        "tests: 2  passed: 1  failed: 1  skipped: 0\n"
        "\n"
        "[passed] test_gcd  10.0 ns\n"
        f"[failed] {_SHOWN}\n"
        f"    {_SHOWN}: first line\n"
        "      continued\n"
        "\n"
        "coverage:\n"
        "  line_pct: 90.0\n"
        "  toggle_pct: 80.0\n"
        "  branch_pct: n/a\n"
        "  expr_pct: n/a\n"
        f"  info_path: {_SHOWN}\n"
        "\n"
        f"trace: {_SHOWN}  format: vcd  size_bytes: 12\n"
        "\n"
        f"results_xml: {_SHOWN}\n"
        f"test_log: {log}\n"
        f"test_log tail: {_LOG_TAIL}\n"
        f"initial_state: random  seeds: 7  state_elements: 3  clock: {_SHOWN}\n"
        f"sdf: {_SHOWN}  corner: {_SHOWN}\n"
        "\n"
        "mutations: 2 proposed  2 valid  1 killed  0 survived  1 rejected  "
        "score: 1.00\n"
        f"  [killed] #1 {_SHOWN} {_SHOWN}:12  (killed by {_SHOWN})\n"
        f"  [rejected] #2 {_SHOWN} {_SHOWN}:13  ({_SHOWN})\n"
    )


def _assert_no_control_characters(text: str) -> None:
    """Only the line breaks ``klt`` itself wrote may remain, never a C0, DEL
    or C1 character a report value supplied."""
    raw = [
        char for char in text if unicodedata.category(char) == "Cc" and char not in "\n"
    ]
    assert raw == []


def _assert_no_forged_row(text: str) -> None:
    """The report's own ``[passed]`` row and ``status:`` row are the only
    ones: no value's line break added another."""
    lines = text.split("\n")
    assert sum(line.startswith("[passed]") for line in lines) == 1
    assert sum(line.startswith("status:") for line in lines) == 1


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
    assert out.count("\n") == 14
    _assert_no_forged_row(out)
    _assert_no_control_characters(out)


def test_text_shows_control_characters_in_every_report_value_as_visible_escapes(
    tmp_path, capsys
):
    """Issue #10824: the engine version, ``hdl_toplevel``, the error type,
    the coverage, trace, SDF and artifact paths, the ``initial_state`` clock,
    the SDF corner, a mutation's file, category and reason and the
    ``test_log tail`` printed raw too, so a value forged a ``[passed]`` or a
    ``status: pass`` row after its line break, and its escape codes reached
    the terminal. Each now shows as the escape ``repr`` gives it, on the
    line it belongs to."""
    log = tmp_path / "test_icarus.log"
    log.write_text(_LOG, encoding="utf-8")

    _print_text(_hostile_report(str(log)))

    out = capsys.readouterr().out

    assert out == _hostile_text(str(log))
    _assert_no_forged_row(out)
    _assert_no_control_characters(out)


@pytest.mark.parametrize(
    "info_path, shown",
    [
        ({"path": _RAW, "scope": "repo"}, _SHOWN),
        (_RAW, _SHOWN),
        ({"path": None, "scope": "external"}, "<outside repo>"),
    ],
    ids=["repo envelope", "bare string", "external"],
)
def test_text_shows_a_read_back_coverage_path_escaped(
    tmp_path, info_path, shown, capsys
):
    """A report read back from JSON has no ``local_paths`` side-channel, so
    ``info_path:`` renders the coverage envelope's own path: a committed
    report is untrusted input, and its path shows as an escape too."""
    report = _hostile_report(str(tmp_path / "test_icarus.log"))
    report["coverage"]["info_path"] = info_path

    _print_text(dict(report))

    out = capsys.readouterr().out
    assert f"  info_path: {shown}\n" in out
    _assert_no_control_characters(out)


@pytest.mark.parametrize(
    "message, shown",
    [
        ("first line\ncontinued", "    AssertionError: first line\n      continued"),
        ("a\r\nb\rc", "    AssertionError: a\n      b\\rc"),
        ("", "    AssertionError:"),
        ("ends with a line break\n", "    AssertionError: ends with a line break"),
    ],
    ids=["two lines", "CRLF then a lone CR", "empty", "trailing line break"],
)
def test_text_indents_each_further_line_of_an_assertion_message(message, shown, capsys):
    """An assertion message keeps its own line breaks: a CRLF is one, a lone
    CR shows as ``\\r``, and each line after the first starts a continuation
    line indented past the ``error_type:`` row. Trailing whitespace is
    trimmed as the row's was, so a message ending in a line break adds no
    empty line. An empty message still prints the type alone."""
    report = _report(_CLEAN_TESTBENCH, _CLEAN_NAME)
    report["tests"][1]["error_message"] = message

    _print_text(report)

    out = capsys.readouterr().out
    assert out.endswith(f"{shown}\n\n")
    _assert_no_control_characters(out)


def test_text_keeps_a_long_assertion_message_readable(capsys):
    """A long traceback-style message reads over several lines, each
    keeping its own indentation under the continuation indent, a blank line
    included."""
    report = _report(_CLEAN_TESTBENCH, _CLEAN_NAME)
    report["tests"][1]["error_message"] = (
        "gcd(48, 18): got 6, want 999\n"
        "operands:\n"
        "  a = 48\n"
        "  b = 18\n"
        "\n"
        "expected 999 because the bench asks for 27 * 37"
    )

    _print_text(report)

    assert (
        "    AssertionError: gcd(48, 18): got 6, want 999\n"
        "      operands:\n"
        "        a = 48\n"
        "        b = 18\n"
        "\n"
        "      expected 999 because the bench asks for 27 * 37\n"
    ) in capsys.readouterr().out


def test_text_prints_ordinary_names_unchanged(capsys):
    """A report whose names hold no control character renders as it always
    did, printable non-ASCII included."""
    _print_text(_report(_CLEAN_TESTBENCH, _CLEAN_NAME, _mutations(_CLEAN_KILLER)))

    assert capsys.readouterr().out == _text(
        _CLEAN_TESTBENCH, _CLEAN_NAME, _CLEAN_KILLER
    )


def test_text_render_rewrites_nothing(tmp_path):
    """The renderer fits the values it prints and leaves the report as it
    was given."""
    report = _hostile_report(str(tmp_path / "test_icarus.log"))
    before = copy.deepcopy(dict(report))
    before_paths = dict(report.local_paths)

    _print_text(report)

    assert dict(report) == before
    assert report.local_paths == before_paths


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


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_exit_status_and_json_do_not_depend_on_the_other_values(
    fmt, tmp_path, capsys, monkeypatch
):
    """The same for a report hostile in every other value. Its mutation
    block has no survivor, so the exit status is the verdict's -- pass -- in
    either format, and the JSON contract reports each value as it was
    given."""
    log = tmp_path / "test_icarus.log"
    log.write_text(_LOG, encoding="utf-8")
    report = _hostile_report(str(log))
    monkeypatch.setattr(fv_cmd, "run_functional_verification", lambda *_, **__: report)

    assert main(["functional-verification", "request.json", "--format", fmt]) == (
        EXIT_PASS
    )

    out = capsys.readouterr().out
    if fmt == "json":
        payload = json.loads(out)
        assert payload["hdl_toplevel"] == _TOP
        assert payload["environment"]["engine_version"] == _RAW
        assert payload["environment"]["sdf"]["corner"] == _RAW
        assert payload["tests"][1]["error_type"] == _RAW
        assert payload["tests"][1]["error_message"] == "first line\ncontinued"
        assert payload["mutation_testing"]["results"][1]["reason"] == _RAW
    else:
        assert out == _hostile_text(str(log))
