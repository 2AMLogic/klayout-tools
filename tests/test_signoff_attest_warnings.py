"""The live-only ``warnings`` field on ``klt signoff --attest`` command
checks (issue #10799).

A ``klt netlist --check`` that passes while xschem could not open an include
exits ``0`` and says so only on stderr (#10785, #10789). An attested command
check kept a command's output only when it failed, so the warning reached no
signoff report. It is now read from the whole merged output and attached to
the live result -- generate and ``--check`` alike, and on a ledger hit
(``test_signoff_attest_warnings_ledger.py``) -- as ``warnings`` on the
check, under its text line, a ``[PASS]`` line included. Nothing else moves:
status, exit code and the ``-o`` envelope are what they were, since the
warning depends on the host. Stub commands print the line ``klt netlist``
prints, built by the code that prints it; one test runs the real ``klt
netlist`` CLI against a stub xschem, so a change of wording cannot silently
break recognition.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from klayout_tools import netlist_unopened_include
from klayout_tools.cli import main, netlist_cmd
from klayout_tools.signoff_attest import check_attestation, render_envelope
from klayout_tools.signoff_attest_ledger import LEDGER_ENV
from klayout_tools.signoff_attest_live import attach_live_fields
from klayout_tools.signoff_attest_text import attestation_check_line
from klayout_tools.signoff_attest_warnings import (
    INCLUDE_NOT_OPENED,
    printed_warnings,
    recorded,
)
from test_netlist_unopened_include import (
    _ONE_LINE,
    _TOP_DECK,
    INCLUDE,
    _inputs,
    _printing,
)
from test_signoff_attest_item8 import _analog_inventory
from test_signoff_attest_item8 import _attest as _build_envelope
from test_signoff_attest_item8 import _repo as _item8_repo
from test_signoff_attest_ledger import (
    _attest,
    _checked,
    _commands,
    _committed,
    _inv,
    _launch,
    _pair,
    _repo,
    _trace,
)

#: xschem's report of an include it could not open, as ``klt netlist`` reads it.
_REPORT = "has_included_subcircuit: error opening file {}: no such file"

#: The gloss a warning row carries after the file, and the whole row for
#: ``INCLUDE``: under the check's line, ``code: file (meaning)``.
_MEANING = (
    "(xschem could not open this spice_sym_def include, so an instance "
    "may be wired to the wrong ports)"
)
_ROW = f"    warning: include_not_opened: {INCLUDE} {_MEANING}"

#: A stub command that prints ``$NETLIST_LINE`` on stderr when it is set, so
#: one ``argv`` serves a launch with the warning and one without.
_GATED = [
    sys.executable,
    "-c",
    "import os, sys; sys.stderr.write(os.environ.get('NETLIST_LINE', ''))",
]


@pytest.fixture(autouse=True)
def _no_ledger_by_default(monkeypatch):
    """Keep the suite hermetic on a host that sets the variable."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)


def _warn_line(monkeypatch, name: str = INCLUDE) -> str:
    """The stderr line ``klt netlist`` prints for ``name``, built by the code
    that prints it: the message from ``netlist_unopened_include`` and the
    ``klt netlist: warning:`` prefix from the CLI's own ``_warn``."""
    [entry] = netlist_unopened_include._unopened_include_warnings(_REPORT.format(name))
    lines: list[str] = []
    monkeypatch.setattr(netlist_cmd._warn_deferral, "warn", lines.append)
    netlist_cmd._warn(entry["message"])
    return lines[0]


def _warn_launch(
    monkeypatch, repo, tag: str, name: str = INCLUDE, stdout: str = ""
) -> list[str]:
    """Like the ledger suite's ``_launch``, but the command also prints the
    ``klt netlist`` warning line for ``name`` on stderr, then exits ``0``."""
    say = f"import sys; sys.stderr.write({_warn_line(monkeypatch, name) + chr(10)!r}); "
    return _launch(repo, tag, f"{say}sys.stdout.write({stdout!r}); ")


def _warned(check: dict, name: str = INCLUDE) -> bool:
    return check.get("warnings") == [{"code": INCLUDE_NOT_OPENED, "file": name}]


def _attested_text(inventory: str, capsys, *extra: str) -> str:
    """The ``--format text`` generate report (``_attest`` is the JSON one)."""
    assert (
        main(
            [
                "signoff",
                "--attest",
                "9",
                "--inventory",
                inventory,
                "--format",
                "text",
                *extra,
            ]
        )
        == 0
    )
    return capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Recognising the line
# --------------------------------------------------------------------------- #


def test_the_code_is_the_one_klt_netlist_reports():
    assert INCLUDE_NOT_OPENED == netlist_unopened_include.INCLUDE_NOT_OPENED_CODE


@pytest.mark.parametrize(
    "name",
    [
        INCLUDE,
        'design/it\'s "amp".txt',
        "design\\amp2.txt",
        "design/a\nb\t.txt",
        "design/café.txt",
        "design/x', which a symbol's spice_sym_def includes, y.txt",
    ],
    ids=["plain", "quotes", "backslash", "control", "non-ascii", "the-anchor-inside"],
)
def test_the_line_klt_netlist_prints_is_read_back_exactly(monkeypatch, name):
    output = f"make[1]: Entering directory\n{_warn_line(monkeypatch, name)}\nexit 0\n"

    assert printed_warnings(output) == [{"code": INCLUDE_NOT_OPENED, "file": name}]


def test_a_json_report_beside_the_line_names_the_file_once(monkeypatch):
    """Under ``--format json`` the command prints its stdout report, whose
    ``message`` repeats the text without the ``klt netlist: warning:``
    prefix, and the stderr line: one entry."""
    [entry] = netlist_unopened_include._unopened_include_warnings(
        _REPORT.format(INCLUDE)
    )
    report = json.dumps({"status": "match", "warnings": [entry, entry]})
    output = f"{report}\n{_warn_line(monkeypatch)}\n{_warn_line(monkeypatch)}\n"

    assert printed_warnings(output) == [{"code": INCLUDE_NOT_OPENED, "file": INCLUDE}]


def test_two_files_are_two_entries_in_the_order_first_named(monkeypatch):
    output = "\n".join(
        [
            _warn_line(monkeypatch, "/design/a.txt"),
            "noise",
            _warn_line(monkeypatch, "/design/b.txt"),
            _warn_line(monkeypatch, "/design/a.txt"),
        ]
    )

    files = [entry["file"] for entry in printed_warnings(output)]
    assert files == ["/design/a.txt", "/design/b.txt"]


def _spice_line(prefix: str, opening: str = "xschem could not open") -> str:
    """A line shaped like the warning, with the given prefix and opening
    words; the rest is the real wording."""
    return (
        f"{prefix}: {opening} '{INCLUDE}', which a symbol's spice_sym_def "
        "includes, so it kept the symbol's own pin order: an instance line"
    )


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(_spice_line("klt lvs: warning"), id="other-verb"),
        pytest.param(
            _spice_line("klt netlist: warning", "could not open"), id="other-wording"
        ),
        pytest.param(_spice_line("klt netlist: error"), id="not-a-warning"),
        pytest.param(
            f"klt netlist: warning: xschem could not open '{INCLUDE}'", id="truncated"
        ),
        pytest.param("", id="empty"),
    ],
)
def test_lookalikes_are_not_warnings(line):
    assert printed_warnings(line) == []


def test_a_name_literal_python_cannot_read_is_shown_as_printed():
    """No ``repr()`` writes ``'\\x'``; a line that carries it anyway still
    names its file, verbatim between the quotes."""
    line = _spice_line("klt netlist: warning").replace(f"'{INCLUDE}'", r"'\x'")

    assert printed_warnings(line) == [{"code": INCLUDE_NOT_OPENED, "file": r"'\x'"}]


def test_recorded_reads_what_a_ledger_entry_may_name():
    entry = {"code": INCLUDE_NOT_OPENED, "file": INCLUDE}
    assert recorded(None) == ()  # an entry written before issue #10799
    assert recorded([]) == ()
    assert recorded([entry, {"code": "other", "file": "b", "extra": 1}]) == (
        entry,
        {"code": "other", "file": "b"},
    )
    assert recorded("include_not_opened") is None
    assert recorded([entry, {"code": 1, "file": "b"}]) is None
    assert recorded([entry, "x"]) is None


# --------------------------------------------------------------------------- #
# Text rows
# --------------------------------------------------------------------------- #


def _check(**fields) -> dict:
    return {
        "check": "command",
        "role": "cold_start",
        "name": "netlist",
        "argv": ["klt", "netlist", "--check"],
        "cwd": ".",
        "exit_status": 0,
        "passed": True,
        **fields,
    }


def test_a_passing_check_prints_one_row_per_warning_under_its_line():
    one = {"code": INCLUDE_NOT_OPENED, "file": INCLUDE}
    two = {**one, "file": "/design/b.txt"}

    lines = attestation_check_line(_check(warnings=[one, two])).splitlines()

    assert lines[0].startswith("[PASS] cold_start netlist: ")
    assert lines[1] == _ROW
    assert lines[2] == f"    warning: include_not_opened: /design/b.txt {_MEANING}"
    assert len(lines) == 3
    bare = attestation_check_line(_check())
    assert bare.count("\n") == 0 and "warning" not in bare


def test_a_failing_check_keeps_its_tail_and_hint_after_the_warning_rows():
    lines = attestation_check_line(
        _check(
            passed=False,
            exit_status=3,
            warnings=[{"code": INCLUDE_NOT_OPENED, "file": INCLUDE}],
            output_tail="boom\nbigger boom",
            hint="the hint",
        )
    ).splitlines()

    assert [line[:12] for line in lines] == [
        "[FAIL] cold_",
        "    warning:",
        "    | boom",
        "    | bigger",
        "    hint: th",
    ]


def test_a_file_name_with_control_characters_adds_no_text_row():
    shown = attestation_check_line(
        _check(warnings=[{"code": INCLUDE_NOT_OPENED, "file": "a\nb\r\x1b\x7f.txt"}])
    )

    assert shown.encode("ascii")  # nothing a C-locale stdout cannot encode
    row = shown.splitlines()[1]
    assert row.startswith(
        "    warning: include_not_opened: a\\nb\\r\\x1b\\x7f.txt (xschem could not "
    )
    assert row.endswith("may be wired to the wrong ports)")
    assert len(shown.splitlines()) == 2


# --------------------------------------------------------------------------- #
# Generate and --check
# --------------------------------------------------------------------------- #


def test_the_warning_is_live_only_and_leaves_the_envelope_bytes_alone(
    tmp_path, monkeypatch
):
    repo = _item8_repo(tmp_path)
    inventory = _analog_inventory()
    inventory["envelope_checks"]["evidence/sim_ss.json"] = {"argv": _GATED}
    monkeypatch.delenv("NETLIST_LINE", raising=False)
    plain = _build_envelope(repo, inventory)
    assert all("warnings" not in c for c in plain["attestation"]["checks"])
    plain_bytes = render_envelope(plain)
    attach_live_fields(plain)
    assert all("warnings" not in c for c in plain["attestation"]["checks"])

    monkeypatch.setenv("NETLIST_LINE", _warn_line(monkeypatch) + "\n")
    warned = _build_envelope(repo, inventory)

    assert render_envelope(warned) == plain_bytes
    assert "warnings" not in render_envelope(warned)  # never built in
    attach_live_fields(warned)
    checks = [c for c in _commands(warned) if "warnings" in c]
    assert [c["target"] for c in checks] == ["evidence/sim_ss.json"]
    [check] = checks
    assert (check["passed"], check["duration_s"] >= 0, _warned(check)) == (
        True,
        True,
        True,
    )


def test_generate_output_names_the_warning_and_the_file(tmp_path, capsys, monkeypatch):
    repo = _repo(tmp_path)
    inventory = _inv(
        repo, [{"name": "netlist", "argv": _warn_launch(monkeypatch, repo, "x")}]
    )

    assert _attest(inventory) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "pass"
    [check] = _commands(result)
    assert (check["passed"], check["exit_status"], _warned(check)) == (
        True,
        0,
        True,
    )
    assert _trace(repo) == ["x"]

    text = _attested_text(inventory, capsys)

    assert "[PASS] cold_start netlist: " in text and text.count(_ROW) == 1


def test_a_check_that_carries_a_warning_is_shown_by_attest_check(
    tmp_path, capsys, monkeypatch
):
    def declarations(repo: Path) -> list[dict]:
        return [{"name": "netlist", "argv": _warn_launch(monkeypatch, repo, "x")}]

    repo, inventory, out = _committed(tmp_path, capsys, declarations)

    code, live = _checked(inventory, out, capsys)

    assert code == 0 and (live["status"], live["fresh_status"]) == ("match", "pass")
    [check] = _commands(live["fresh"])
    assert (check["passed"], _warned(check)) == (True, True)
    assert "warnings" not in out.read_text()  # the committed envelope is untouched
    text = _attested_text(inventory, capsys, "--check", str(out))
    assert "[PASS] cold_start netlist: " in text and _ROW in text


def test_a_command_without_the_warning_reports_as_before(tmp_path, capsys):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_launch(repo, "x")))

    assert _attest(inventory) == 0

    checks = _commands(json.loads(capsys.readouterr().out))
    assert len(checks) == 2 and all("warnings" not in c for c in checks)
    assert "warning" not in _attested_text(inventory, capsys)


def test_two_checks_sharing_one_launch_both_report_the_warning(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inventory = _inv(repo, _pair(_warn_launch(monkeypatch, repo, "x")))

    assert _attest(inventory) == 0

    checks = _commands(json.loads(capsys.readouterr().out))
    assert [c["name"] for c in checks] == ["ac", "tran"]
    assert all(_warned(c) for c in checks)
    assert _trace(repo) == ["x"]  # one launch served both (#8480)
    assert _attested_text(inventory, capsys).count(_ROW) == 2


def test_a_control_character_in_the_name_adds_no_text_row(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    name = "design/a\nb\t.txt"
    inventory = _inv(
        repo, [{"name": "netlist", "argv": _warn_launch(monkeypatch, repo, "x", name)}]
    )

    assert _attest(inventory) == 0

    [check] = _commands(json.loads(capsys.readouterr().out))
    assert _warned(check, name)
    text = _attested_text(inventory, capsys)
    rows = [line for line in text.splitlines() if line.startswith("    warning: ")]
    assert rows == ["    warning: include_not_opened: design/a\\nb\\t.txt " + _MEANING]


def test_a_carried_local_only_check_reports_no_warning(tmp_path, monkeypatch):
    repo = _item8_repo(tmp_path)
    inventory = _analog_inventory()
    inventory["envelope_checks"]["evidence/sim_ss.json"] = {
        "argv": _GATED,
        "local_only": True,
    }
    monkeypatch.setenv("NETLIST_LINE", _warn_line(monkeypatch) + "\n")
    envelope = _build_envelope(repo, inventory)  # generate mode runs it; it passes
    committed = repo / "evidence" / "item8.json"
    committed.write_text(render_envelope(envelope))
    attach_live_fields(envelope)
    assert _warned(next(c for c in _commands(envelope) if c.get("local_only")))

    result = check_attestation(8, str(repo / "inventory.json"), str(committed))

    assert result["status"] == "match"
    assert len(result["skipped_checks"]) == 1
    attach_live_fields(result["fresh"], hints=False)
    assert all(not _warned(c) for c in result["fresh"]["attestation"]["checks"])
    assert all(not _warned(c) for c in result["skipped_checks"])


def _real_netlist_argv(tmp_path, monkeypatch, *extra: str) -> list[str]:
    """The real ``klt netlist``, run through ``python -m`` as a wrapper
    would, against a stub xschem that reports an unopened include. The
    netlist is generated first, so ``--check`` has something to compare."""
    schematic, binary = _inputs(tmp_path, monkeypatch, _TOP_DECK, _printing(_ONE_LINE))
    output = tmp_path / "block.spice"
    argv = [
        sys.executable,
        "-m",
        "klayout_tools.cli",
        "netlist",
        schematic,
        "-o",
        str(output),
        "--xschem-binary",
        binary,
    ]
    assert main(argv[3:]) == 0
    return [*argv, *extra]


@pytest.mark.parametrize("fmt", [[], ["--format", "json"]], ids=["text", "json"])
def test_the_real_klt_netlist_check_under_signoff(tmp_path, capsys, monkeypatch, fmt):
    """The issue, end to end: the freshness check passes and only signoff's
    report says the netlist may be wired to the wrong ports."""
    repo = _repo(tmp_path)
    argv = _real_netlist_argv(tmp_path, monkeypatch, "--check", *fmt)
    capsys.readouterr()
    inventory = _inv(repo, [{"name": "netlist", "argv": argv}])

    assert _attest(inventory) == 0

    [check] = _commands(json.loads(capsys.readouterr().out))
    assert (check["passed"], check["exit_status"], _warned(check)) == (True, 0, True)
    assert _ROW in _attested_text(inventory, capsys)
