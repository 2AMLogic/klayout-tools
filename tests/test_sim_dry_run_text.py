"""Request text stays on its row in ``klt sim --dry-run`` text (issue #10726)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from klayout_tools.cli import main
from klayout_tools.cli._stdout_encoding import escaped
from test_sim_decks import deck_request, write_request

_PAYLOAD = "\x1b[31m\nstatus: forged"
_SHOWN = r"\x1b[31m\nstatus: forged"


def _dry_run(tmp_path: Path, capsys, request: dict) -> tuple[list[str], dict]:
    """The dry run's text rows and its JSON report."""
    argv = ["sim", str(write_request(tmp_path, request)), "--dry-run", "--format"]
    assert main([*argv, "text"]) == 0
    rows = capsys.readouterr().out.removesuffix("\n").split("\n")
    assert main([*argv, "json"]) == 0
    return rows, json.loads(capsys.readouterr().out)


def _header(units: int, backend: str = "local") -> str:
    return (
        f"klt sim --dry-run: valid ({units} unit(s), engine=ngspice, backend={backend})"
    )


def _corner_request(tmp_path: Path, **extra) -> dict:
    (tmp_path / "body.spice").write_text("Vdd vdd 0 DC 1\nR1 vdd 0 1k\n")
    (tmp_path / "models.lib").write_text("* stub model library\n")
    return {
        "backend": "local",
        "netlist": "body.spice",
        "models": {"lib": "models.lib"},
        "analysis": {"kind": "tran", "args": "1n 1u"},
        **extra,
    }


def _staged_request(tmp_path: Path, unit_id: str, input_name: str) -> dict:
    """An off-host deck plan, which stages its files and contacts no host."""
    (tmp_path / input_name).write_text("* extra input\n")
    deck = {"id": unit_id, "deck": "deck.spice", "inputs": [input_name]}
    return deck_request(
        tmp_path, backend="remote", remote={"host": "unused.invalid"}, decks=[deck]
    )


def test_deck_id_stays_on_its_unit_row(tmp_path, capsys):
    deck = {"id": "u1" + _PAYLOAD, "deck": "deck.spice"}

    rows, report = _dry_run(tmp_path, capsys, deck_request(tmp_path, decks=[deck]))

    assert rows == [_header(1), f"  u1{_SHOWN}"]
    assert report["units"][0]["id"] == "u1" + _PAYLOAD


def test_corner_id_stays_on_its_unit_row(tmp_path, capsys):
    corners = {"process": ["tt" + _PAYLOAD]}

    rows, report = _dry_run(
        tmp_path, capsys, _corner_request(tmp_path, corners=corners)
    )

    assert rows == [_header(1), f"  tt{_SHOWN}/novdd/27C"]
    assert report["units"][0]["corner_id"] == f"tt{_PAYLOAD}/novdd/27C"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stage_row(entry: dict) -> str:
    """The ``stage:`` row of a deck-list dry run's ``staged_files[]`` entry:
    what the file is, then the client path it ships from and its sha256
    (issue #11335)."""
    return (
        f"  stage: {entry['name']} "
        f"({escaped(entry['kind'])} from {escaped(entry['source_path'])}, "
        f"sha256 {entry['sha256']})"
    )


def test_staged_input_kind_stays_on_its_stage_row(tmp_path, capsys):
    input_name = f"inc{_PAYLOAD}.dat"

    rows, report = _dry_run(
        tmp_path, capsys, _staged_request(tmp_path, "u1", input_name)
    )

    deck, extra = report["staged_files"]
    assert extra["kind"] == f"input {input_name} of u1"
    source = tmp_path / input_name
    assert (extra["source_path"], extra["sha256"]) == (str(source), _sha256(source))
    assert rows == [
        _header(1, "remote"),
        "  u1",
        _stage_row(deck),
        _stage_row(extra),
    ]
    assert rows[3] == (
        f"  stage: {extra['name']} (input inc{_SHOWN}.dat of u1 from "
        f"{escaped(str(source))}, sha256 {_sha256(source)})"
    )


def test_unknown_request_key_stays_on_its_warning_row(tmp_path, capsys):
    key = "bogus" + _PAYLOAD

    rows, report = _dry_run(tmp_path, capsys, _corner_request(tmp_path, **{key: 1}))

    assert report["warnings"] == [
        f"unknown top-level request key '{key}' (ignored by klt sim)"
    ]
    assert rows[2:] == [
        f"  warning: unknown top-level request key 'bogus{_SHOWN}' (ignored by klt sim)"
    ]


def test_printable_non_ascii_rows_are_unchanged(tmp_path, capsys):
    rows, report = _dry_run(
        tmp_path, capsys, _staged_request(tmp_path, "café", "données.dat")
    )

    deck, extra = report["staged_files"]
    assert rows == [
        _header(1, "remote"),
        "  café",
        f"  stage: {deck['name']} (deck café from {deck['source_path']}, "
        f"sha256 {_sha256(tmp_path / 'deck.spice')})",
        f"  stage: {extra['name']} (input données.dat of café from "
        f"{tmp_path / 'données.dat'}, sha256 {_sha256(tmp_path / 'données.dat')})",
    ]


def test_seed_suffixes_and_plain_warnings_are_unchanged(tmp_path, capsys):
    request = _corner_request(
        tmp_path, monte_carlo={"n": 1, "seed": 7, "vary": "both"}, **{"clé": 1}
    )

    rows, report = _dry_run(tmp_path, capsys, request)

    (unit,) = report["units"]
    assert rows == [
        _header(1),
        f"  {unit['corner_id']} rndseed={unit['rndseed']} "
        f"process_seed={unit['process_seed']} "
        f"mismatch_seed={unit['mismatch_seed']}",
        "  warning: unknown top-level request key 'clé' (ignored by klt sim)",
    ]
