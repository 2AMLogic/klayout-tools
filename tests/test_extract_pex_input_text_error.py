"""``klt extract`` / ``klt pex``: an input name holding control characters, as
the ``--format text`` error line and the ``critical_nets:`` row show it
(issue #10766).

#10481 and #10533 made a text error line show a caller's *output* path as
escapes. The input side still printed raw: ``--format text`` interpolated a
layout, deck, ``--top``, ``--deck-file``, testbench or ``--reference-netlist``
name as given, so an ESC in it drove the terminal, and a newline in it split
the line -- the second line reading like a ``klt extract: ...`` one of klt's
own. ``--parasitics --critical-net`` printed the ``critical_nets:`` row the
same way, on a run that exits 0. Each error now names the strings it
interpolates (``ExtractError.carried`` / ``PexError.carried``), the text
renderer shows each of their control characters as an escape, and the
``critical_nets:`` row fits each name on its own. The JSON envelope keeps
every message as composed, and the exit codes are unchanged.

``klt pex`` re-raises an extraction failure inside a ``PexError``, so its
renderer reads the layout name through the exception chain.

A ``--deck-option`` key or value is the same defect on another input, and
has its own module: ``test_extract_pex_deck_option_text_error`` (issue
#10859).

KLayout's own read error and the testbench loader's own message repeat the
path; those messages are named beside it.

Issue #10778 adds the four places #10766 left: the parasitics deck lookup
``klt pex`` always makes (``run_extract``'s own on a real run, the dry run's
engine-free copy of it), the netlist a testbench request names (a name read
from inside the request file, not the command line), the runset engine's
layout read, and the ``parasitics_nets:`` row of ``klt extract --parasitics``.

The layout is ``test_extract``'s synthetic sky130 inverter.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from klayout_tools.cli import main
from klayout_tools.decks import UnknownExtractionDeckError, get_extraction_deck
from test_extract import _make_inverter_layout, _write_gds
from test_extract_output_path_text_error import _no_control_characters

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)

#: A value holding an ANSI erase (C0 ESC), a carriage return, and a newline
#: followed by what reads as a line of klt's own.
_HOSTILE = "f\x1b[2K\r\nklt extract: ok forged"
#: The same value as a text line shows it.
_SHOWN = "f\\x1b[2K\\r\\nklt extract: ok forged"


def _klayout_read_error(path: str) -> str:
    """KLayout's own message for a stream it cannot read, which repeats the path
    as given; spelled by the KLayout in use, not by this file."""
    import klayout.db as kdb

    try:
        kdb.Layout().read(path)
    except Exception as exc:
        return str(exc)
    raise AssertionError(f"{path} read as a layout")


def _deck_error(name: str) -> str:
    """The deck registry's own message for an unknown deck."""
    with pytest.raises(UnknownExtractionDeckError) as raised:
        get_extraction_deck(name)
    return str(raised.value)


class _Row(NamedTuple):
    """One failing command: its argv, its message, and the optional ``code``
    its envelope carries. The message names the given value; the text line
    shows each control character of it as an escape."""

    argv: list[str]
    message: str
    code: str | None = None


def _outdir(tmp_path: Path) -> str:
    return str(tmp_path / "artifacts")


def _extract_only(argv: list[str], tmp_path: Path) -> list[str]:
    return [*argv, "--extract-only", "--outdir", _outdir(tmp_path)]


def _missing_layout(tmp_path: Path, gds: str, name: str) -> _Row:
    path = f"{tmp_path}/{name}.gds"
    return _Row(["extract", path, "--deck", "sky130"], f"file not found: {path}")


def _layout_directory(tmp_path: Path, gds: str, name: str) -> _Row:
    (tmp_path / name).mkdir()
    path = str(tmp_path / name)
    return _Row(["extract", path, "--deck", "sky130"], f"not a file: {path}")


def _unreadable_layout(tmp_path: Path, gds: str, name: str) -> _Row:
    path = tmp_path / f"{name}.txt"
    path.write_text("not a layout\n")
    path = str(path)
    return _Row(
        ["extract", path, "--deck", "sky130"],
        f"could not read layout '{path}': {_klayout_read_error(path)}",
    )


def _unknown_deck(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(["extract", gds, "--deck", name], _deck_error(name))


def _missing_top(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(
        ["extract", gds, "--deck", "sky130", "--top", name],
        f"cell '{name}' not found in '{gds}'",
    )


def _runset_missing_top(tmp_path: Path, gds: str, name: str) -> _Row:
    """The runset engine resolves the top before it looks for a binary."""
    (tmp_path / "deck.lylvs").write_text("# lvs\n")
    return _Row(
        [
            "extract",
            gds,
            "--engine",
            "klayout-runset",
            "--deck-file",
            str(tmp_path / "deck.lylvs"),
            "--top",
            name,
        ],
        f"cell '{name}' not found in '{gds}'",
    )


def _runset_unreadable_layout(tmp_path: Path, gds: str, name: str) -> _Row:
    """The runset engine reads the layout itself, to name the stub schematic's
    top, before it looks for a binary."""
    (tmp_path / "deck.lylvs").write_text("# lvs\n")
    path = tmp_path / f"{name}.txt"
    path.write_text("not a layout\n")
    path = str(path)
    return _Row(
        [
            "extract",
            path,
            "--engine",
            "klayout-runset",
            "--deck-file",
            str(tmp_path / "deck.lylvs"),
            "-o",
            str(tmp_path / "out.spice"),
        ],
        f"could not read layout '{path}': {_klayout_read_error(path)}",
    )


def _missing_deck_file(tmp_path: Path, gds: str, name: str) -> _Row:
    path = f"{tmp_path}/{name}.lylvs"
    return _Row(
        ["extract", gds, "--engine", "klayout-runset", "--deck-file", path],
        f"--deck-file not found: {path}",
    )


def _runset_missing_layout(tmp_path: Path, gds: str, name: str) -> _Row:
    """The runset engine checks its deck file before the layout."""
    (tmp_path / "deck.lylvs").write_text("# lvs\n")
    path = f"{tmp_path}/{name}.gds"
    return _Row(
        [
            "extract",
            path,
            "--engine",
            "klayout-runset",
            "--deck-file",
            str(tmp_path / "deck.lylvs"),
        ],
        f"file not found: {path}",
    )


def _batch_missing_layout(tmp_path: Path, gds: str, name: str) -> _Row:
    """Refused while the request is packaged, before anything is submitted."""
    path = f"{tmp_path}/{name}.gds"
    return _Row(
        ["extract", path, "--deck", "sky130", "--backend", "batch", "--pdk", "sky130A"],
        f"layout file not found: {path}",
    )


def _pex_missing_layout(tmp_path: Path, gds: str, name: str) -> _Row:
    path = f"{tmp_path}/{name}.gds"
    return _Row(
        _extract_only(["pex", path, "--deck", "sky130"], tmp_path),
        f"extraction failed: file not found: {path}",
    )


def _pex_dry_run_unknown_deck(tmp_path: Path, gds: str, name: str) -> _Row:
    """A dry run resolves the deck through its own engine-free copy of the
    real run's checks, and reports the same message."""
    return _Row(
        _extract_only(["pex", gds, "--deck", name, "--dry-run"], tmp_path),
        f"extraction failed: {_deck_error(name)}",
    )


def _extract_parasitics_unknown_deck(tmp_path: Path, gds: str, name: str) -> _Row:
    """``--parasitics`` resolves the RC table before the shared preflight
    reads the deck -- the same lookup ``klt pex`` always makes."""
    return _Row(
        [
            "extract",
            gds,
            "--deck",
            name,
            "--parasitics",
            "-o",
            str(tmp_path / "o.spice"),
        ],
        _deck_error(name),
    )


def _pex_missing_testbench(tmp_path: Path, gds: str, name: str) -> _Row:
    path = f"{tmp_path}/{name}.json"
    return _Row(
        ["pex", gds, path, "--deck", "sky130", "--outdir", _outdir(tmp_path)],
        f"testbench '{path}': file not found: {path}",
    )


def _pex_unknown_deck(tmp_path: Path, gds: str, name: str) -> _Row:
    """``klt pex`` resolves the parasitics deck of an extraction deck it
    already looked up, and reports that lookup's own message."""
    return _Row(
        _extract_only(["pex", gds, "--deck", name], tmp_path),
        f"extraction failed: {_deck_error(name)}",
    )


def _pex_missing_testbench_netlist(tmp_path: Path, gds: str, name: str) -> _Row:
    """The name is read from inside the request file, not the command line."""
    request = tmp_path / "request.json"
    body = f"{tmp_path}/{name}.spice"
    request.write_text(json.dumps({"netlist": body, "analysis": {"kind": "op"}}))
    path = str(request)
    return _Row(
        ["pex", gds, path, "--deck", "sky130", "--outdir", _outdir(tmp_path)],
        f"testbench '{path}': netlist not found: {body}",
    )


def _pex_unreadable_reference(tmp_path: Path, gds: str, name: str) -> _Row:
    path = f"{tmp_path}/{name}.spice"
    return _Row(
        [
            "pex",
            gds,
            "--deck",
            "sky130",
            "--outdir",
            _outdir(tmp_path),
            "--measure-command",
            "true",
            "--reference-netlist",
            path,
        ],
        f"--reference-netlist could not be read: {path}",
    )


def _pex_missing_manifest(tmp_path: Path, gds: str, name: str) -> _Row:
    path = f"{tmp_path}/{name}.json"
    return _Row(
        ["pex", "--attach", path],
        f"--attach: cannot read pex submit manifest '{path}': "
        "FileNotFoundError(2, 'No such file or directory')",
        code="pex_manifest_invalid",
    )


#: Every failing command, by the name of the value it prints.
_ROWS: dict[str, Callable[[Path, str, str], _Row]] = {
    "extract-layout-missing": _missing_layout,
    "extract-layout-directory": _layout_directory,
    "extract-layout-unreadable": _unreadable_layout,
    "extract-deck": _unknown_deck,
    "extract-deck-parasitics": _extract_parasitics_unknown_deck,
    "extract-top": _missing_top,
    "extract-top-runset-engine": _runset_missing_top,
    "extract-deck-file": _missing_deck_file,
    "extract-layout-runset-engine": _runset_missing_layout,
    "extract-layout-unreadable-runset-engine": _runset_unreadable_layout,
    "extract-batch-layout": _batch_missing_layout,
    "pex-layout": _pex_missing_layout,
    "pex-deck": _pex_unknown_deck,
    "pex-deck-dry-run": _pex_dry_run_unknown_deck,
    "pex-testbench": _pex_missing_testbench,
    "pex-testbench-netlist": _pex_missing_testbench_netlist,
    "pex-reference-netlist": _pex_unreadable_reference,
    "pex-submit-manifest": _pex_missing_manifest,
}


@pytest.fixture
def gds(tmp_path) -> str:
    return _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")


def _stderr(argv: list[str], capsys) -> str:
    assert main([*argv, "--format", "text"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def _json_error(argv: list[str], capsys) -> dict:
    assert main([*argv, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)["error"]


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_text_shows_the_input_value_escaped_on_one_line(row, gds, tmp_path, capsys):
    """The issue's reproducer. Before the fix the line carried the raw ESC and
    CR, and the raw newline started a second line reading ``klt extract: ok
    forged``."""
    case = _ROWS[row](tmp_path, gds, _HOSTILE)

    err = _stderr(case.argv, capsys)

    assert err == f"klt {case.argv[0]}: {case.message.replace(_HOSTILE, _SHOWN)}\n"
    assert _no_control_characters(err)


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_json_keeps_the_message_verbatim(row, gds, tmp_path, capsys):
    """The envelope carries the message as composed, control characters and all."""
    case = _ROWS[row](tmp_path, gds, _HOSTILE)

    expected = {"command": case.argv[0], "message": case.message}
    if case.code is not None:
        expected["code"] = case.code

    assert _json_error(case.argv, capsys) == expected


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_text_keeps_a_printable_value_as_spelled(row, gds, tmp_path, capsys):
    """A value with nothing to escape renders exactly the message the JSON
    envelope carries -- the pre-fix spelling."""
    case = _ROWS[row](tmp_path, gds, "plain")

    assert _stderr(case.argv, capsys) == f"klt {case.argv[0]}: {case.message}\n"
    assert _json_error(case.argv, capsys)["message"] == case.message


def _critical_nets_argv(verb: str, gds: str, tmp_path: Path) -> list[str]:
    args = [verb, gds, "--deck", "sky130", "--critical-net", _HOSTILE]
    if verb == "extract":
        return [*args, "--parasitics", "-o", str(tmp_path / "out.spice")]
    return _extract_only(args, tmp_path)


@pytest.mark.parametrize("verb", ["extract", "pex"])
def test_critical_nets_row_shows_each_name_escaped_on_one_line(
    verb, gds, tmp_path, capsys
):
    """``critical_nets:`` echoes the ``--critical-net`` request as given, on a
    run that succeeds. The exit code is the run's own: 0 for the extraction,
    4 for a ``klt pex --extract-only`` run with nothing checked."""
    argv = _critical_nets_argv(verb, gds, tmp_path)

    assert main(argv) == {"extract": 0, "pex": 4}[verb]

    out = capsys.readouterr().out
    assert f"critical_nets: {_SHOWN}\n" in out.splitlines(keepends=True)
    assert _no_control_characters(out)

    assert main([*argv, "--format", "json"]) == {"extract": 0, "pex": 4}[verb]
    report = json.loads(capsys.readouterr().out)
    # Where each report carries its echo of the request.
    echoed = report["parasitics"] if verb == "extract" else report["extraction"]
    assert echoed["critical_nets"] == [_HOSTILE]


def test_parasitics_nets_row_shows_each_name_escaped_on_one_line(gds, tmp_path, capsys):
    """``parasitics_nets:`` echoes the ``--parasitics-net`` request as given,
    on a ``klt extract --parasitics`` run that exits 0. The unmatched-name
    warning beside it already prints the name through ``repr()``."""
    argv = [
        "extract",
        gds,
        "--deck",
        "sky130",
        "--parasitics",
        "--parasitics-net",
        _HOSTILE,
        "-o",
        str(tmp_path / "out.spice"),
    ]

    assert main(argv) == 0

    out = capsys.readouterr().out
    assert f"parasitics_nets: {_SHOWN}\n" in out.splitlines(keepends=True)
    assert _no_control_characters(out)

    assert main([*argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["parasitics"]["parasitics_nets"] == [_HOSTILE]
