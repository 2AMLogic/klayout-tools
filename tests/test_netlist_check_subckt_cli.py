"""The CLI surface of `klt netlist --block --check --subckt NAME` (issue
#10851): exit codes, the scope lines of the text output, and the refusals.

The verdicts themselves are `tests/test_netlist_check_subckt.py`, whose deck
and stub fixtures this module reuses.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from test_netlist import _STUB_NONZERO_EXIT, _write_stub
from test_netlist_block_port_order import _sheet
from test_netlist_check_subckt import _FRESH, _PINS, _SELECT, _deck


@pytest.fixture
def argv_log(tmp_path, monkeypatch):
    """Same contract as test_netlist.py's fixture: stubs log their argv here."""
    log = tmp_path / "argv.log"
    monkeypatch.setenv("ARGV_LOG", str(log))
    return log


# --------------------------------------------------------------------------- #


def _cli(tmp_path, monkeypatch, *, committed: str | None, flags: tuple[str, ...]):
    monkeypatch.setenv("NETLIST_BODY", _FRESH)
    schematic = tmp_path / "cell.sch"
    schematic.write_text(_sheet(_PINS), encoding="utf-8")
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    output = tmp_path / "library.spice"
    if committed is not None:
        output.write_text(committed, encoding="utf-8")
    argv = ["netlist", str(schematic), "-o", str(output), "--xschem-binary", binary]
    return main([*argv, *flags]), output


def test_cli_exit_codes_follow_the_verdict(tmp_path, argv_log, monkeypatch, capsys):
    code, _ = _cli(
        tmp_path, monkeypatch, committed=_deck(), flags=(*_SELECT, "--format", "json")
    )
    assert code == 0
    assert (
        json.loads(capsys.readouterr().out)["drift"]["selection"]["scope"] == "subckt"
    )

    stale = _deck(cell=".subckt cell a\n.ends\n")
    code, _ = _cli(
        tmp_path, monkeypatch, committed=stale, flags=(*_SELECT, "--format", "json")
    )
    assert code == 3
    assert json.loads(capsys.readouterr().out)["status"] == "drifted"


def test_cli_text_states_the_scope(tmp_path, argv_log, monkeypatch, capsys):
    code, _ = _cli(tmp_path, monkeypatch, committed=_deck(), flags=_SELECT)
    out = capsys.readouterr().out

    assert code == 0
    assert (
        "selection: .subckt cell only -- committed lines 6-8 of the -o file, "
        "regenerated lines 1-3 of the regenerated export; other blocks, "
        "deck-level cards and comments are not compared\n" in out
    )
    compared = [line for line in out.splitlines() if line.startswith("compared: ")]
    assert compared[0].endswith("(normalized .subckt cell definition)")


def test_whole_file_text_output_is_unchanged(tmp_path, argv_log, monkeypatch, capsys):
    code, _ = _cli(tmp_path, monkeypatch, committed=_deck(), flags=("--check",))
    out = capsys.readouterr().out

    assert code == 3
    assert "selection:" not in out
    assert any(line.endswith("(normalized)") for line in out.splitlines())


@pytest.mark.parametrize(
    "flags",
    [
        ("--subckt", "cell"),
        ("--check", "--subckt", "cell"),
        ("--block", "--subckt", "cell"),
    ],
    ids=["bare", "no-block", "no-check"],
)
def test_subckt_outside_block_check_is_a_usage_error(
    tmp_path, argv_log, monkeypatch, capsys, flags
):
    """Refused before xschem is launched, so nothing is written."""
    code, output = _cli(tmp_path, monkeypatch, committed=None, flags=flags)

    assert (code, capsys.readouterr().err) == (
        2,
        "klt netlist: --subckt requires --block --check\n",
    )
    assert not argv_log.exists()
    assert not output.exists()


def test_subckt_is_rejected_on_the_batch_backend(
    tmp_path, argv_log, monkeypatch, capsys
):
    """Never a silent whole-file check on the runner: refused before any
    upload, by flag or by ``$KLT_NETLIST_BACKEND``."""
    code, _ = _cli(
        tmp_path, monkeypatch, committed=_deck(), flags=(*_SELECT, "--backend", "batch")
    )
    err = capsys.readouterr().err
    assert code == 1
    assert (
        "klt netlist: --subckt is not supported with --backend batch; use "
        "--backend local\n" in err
    )

    monkeypatch.setenv("KLT_NETLIST_BACKEND", "batch")
    code, _ = _cli(tmp_path, monkeypatch, committed=_deck(), flags=_SELECT)
    assert code == 1
    assert "--subckt" in capsys.readouterr().err
    assert not argv_log.exists()


def test_text_output_escapes_the_name(tmp_path, argv_log, monkeypatch, capsys):
    """A name with a newline and an ANSI sequence stays on the lines that
    quote it; JSON keeps it as given."""
    name = "x\nstatus: match\x1b[31m"
    flags = ("--block", "--check", "--subckt", name)
    code, _ = _cli(tmp_path, monkeypatch, committed=_deck(), flags=flags)
    out = capsys.readouterr().out

    assert code == 3
    assert "\x1b" not in out
    assert "status: match\x1b[31m" not in out.splitlines()
    assert [line for line in out.splitlines() if line.startswith("status:")] == [
        "status: drifted"
    ]
    shown = "x\\nstatus: match\\x1b[31m"
    for prefix in ("compared: ", "selection: ", "drift: "):
        (line,) = [ln for ln in out.splitlines() if ln.startswith(prefix)]
        assert shown in line

    code, _ = _cli(
        tmp_path, monkeypatch, committed=_deck(), flags=(*flags, "--format", "json")
    )
    assert code == 3
    assert json.loads(capsys.readouterr().out)["drift"]["selection"]["subckt"] == name


def test_a_name_that_is_not_utf8_is_an_error_envelope(
    tmp_path, argv_log, monkeypatch, capsys
):
    flags = ("--block", "--check", "--subckt", "c\udcff", "--format", "json")
    code, _ = _cli(tmp_path, monkeypatch, committed=_deck(), flags=flags)

    assert code == 1
    envelope = json.loads(capsys.readouterr().err)
    assert envelope["error"]["message"] == "--subckt name is not valid UTF-8"
    assert not argv_log.exists()
