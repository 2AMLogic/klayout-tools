"""Shared fixtures for the ``klt drc --portable-paths`` tests (issue #8986),
used by ``tests/test_drc_portable_paths.py`` and
``tests/test_drc_portable_paths_check.py``: a stubbed ``--engine klayout``
run whose layout, deck and binary all sit inside one repository, plus the
in-process ``main`` adapters the two modules assert through.

The three builders mirror ``tests/test_drc_klayout_engine.py``'s
``_write_gds``/``_write_deck_file`` and ``tests/test_drc_klayout_binary.py``'s
``_fake_klayout_exe`` (a helper module does not import the test modules it
serves), each creating parent directories as well.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools.cli import main
from klayout_tools.decks import asap7_rules

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PACKAGED_DECK = str(asap7_rules.DECK_PATH)
PACKAGED_REFERENCE = "klayout_tools/decks/asap7.drc"


def mkdir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_gds(path: Path) -> str:
    """A trivial one-shape layout: the engine loads it before launching the
    (stubbed) subprocess, so it must be a real, readable stream."""
    path.parent.mkdir(parents=True, exist_ok=True)
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 100, 1000))
    layout.write(str(path))
    return str(path)


def write_deck(path: Path) -> str:
    """A stub deck: its content is never read under the stubbed subprocess."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# stub deck\n", encoding="utf-8")
    return str(path)


def fake_klayout_exe(path: Path) -> str:
    """A runnable stand-in for the standalone application (probed, never run)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def scripted_klayout_exe(path: Path, rdb_xml: str) -> str:
    """A runnable stand-in that answers the version probe and writes
    ``rdb_xml`` for a deck launch, so every launch path runs for real --
    including the retained-artifacts one, which stubbing ``subprocess.run``
    in-process does not reach."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "if sys.argv[1:] == ['-v']:\n"
        "    print('KLayout 0.30.12')\n"
        "    sys.exit(0)\n"
        "report = next(a[7:] for a in sys.argv if a.startswith('report='))\n"
        f"open(report, 'w', encoding='utf-8').write({rdb_xml!r})\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return str(path)


def setup(tmp_path: Path) -> tuple[str, str, str]:
    """``(layout, deck, klayout binary)`` under ``tmp_path``, the run's repo."""
    return (
        write_gds(tmp_path / "top.gds"),
        write_deck(tmp_path / "decks" / "rules.drc"),
        fake_klayout_exe(tmp_path / "pinned" / "klayout"),
    )


def request(tmp_path: Path, **fields) -> str:
    """A ``klt.drc.request/1`` file holding ``fields``; its path."""
    path = tmp_path / "drc.request.json"
    path.write_text(json.dumps(fields), encoding="utf-8")
    return str(path)


def drc_argv(layout: str, deck: str, exe: str, *extra: str) -> list[str]:
    """``klt drc <layout> --engine klayout --deck-file <deck>
    --klayout-binary <exe>`` -- the stubbed binary keeps the result
    independent of whether this host has a real ``klayout`` on ``PATH``."""
    return [
        "drc",
        layout,
        "--engine",
        "klayout",
        "--deck-file",
        deck,
        "--klayout-binary",
        exe,
        *extra,
    ]


def run(capsys, argv: list[str]) -> tuple[int, str]:
    """``main(argv + --format json)`` as ``(exit code, the JSON document)``: a
    report goes to stdout, an error envelope to stderr. A stderr advisory
    ahead of a report -- a withheld output handle (#10993) -- is neither."""
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    return code, captured.out or captured.err


def run_json(capsys, argv: list[str]) -> tuple[int, dict]:
    code, text = run(capsys, argv)
    return code, json.loads(text)


def lint(capsys, *paths: str) -> tuple[int, dict]:
    """``klt env-provenance lint-envelope`` over ``paths``, empty allow-list."""
    return run_json(capsys, ["env-provenance", "lint-envelope", *paths])


def deck_check(result: dict) -> dict:
    return next(
        check
        for check in result["checks"]
        if check["field"] == "provenance.deck.content_hash"
    )
