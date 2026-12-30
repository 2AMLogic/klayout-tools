"""A timed-out native deck run names the last rule or section it reached
(issue #12297)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tracemalloc
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks.asap7_rules import DECK_PATH, RULE_IDS
from klayout_tools.drc import DrcError
from klayout_tools.drc_klayout_list import _not_listable
from klayout_tools.drc_klayout_progress import (
    last_progress,
    strip_progress,
    timeout_progress,
)
from test_drc_klayout_engine import _EMPTY_RDB, _write_deck_file, _write_gds

_needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None,
    reason="klayout binary is not installed on this machine",
)

# --------------------------------------------------------------------------
# Reading markers
# --------------------------------------------------------------------------


def test_last_marker_wins_and_other_lines_are_ignored():
    stdout = (
        "klt-drc-progress: Table 3.2.1 WELL\n"
        "asap7 execution_mode: flat\n"
        "klt-drc-progress: V1.M2.EN.2\n"
        "  klt-drc-progress: indented\n"
        "note klt-drc-progress: mid-line\n"
    )
    assert last_progress(stdout) == "V1.M2.EN.2"


@pytest.mark.parametrize(
    "stdout", ["", "asap7 execution_mode: flat\n", "klt-drc-progress: \n"]
)
def test_no_marker_names_nothing(stdout):
    assert last_progress(stdout) is None


def test_a_marker_cut_short_by_the_kill_is_not_read():
    stdout = "klt-drc-progress: V1.M1.EN.1\nklt-drc-progress: V1.M"
    assert last_progress(stdout) == "V1.M1.EN.1"


def test_strip_keeps_every_other_line_byte_for_byte():
    stdout = (
        "klt-drc-progress: Table 3.2.1 WELL\n"
        "kept\r\n"
        "klt-drc-progress: V1.M2.EN.2\r\n"
        "\n"
        "no final newline"
    )
    assert strip_progress(stdout) == "kept\r\n\nno final newline"


@pytest.mark.parametrize(
    "output",
    [b"\xff\nklt-drc-progress: V2.M3.EN.2\n", "klt-drc-progress: V2.M3.EN.2\n"],
)
def test_captured_output_may_be_bytes_or_text(output):
    exc = subprocess.TimeoutExpired(["klayout"], 1, output=output)
    assert timeout_progress(exc, None) == "V2.M3.EN.2"


def test_nothing_captured_or_no_log_names_nothing(tmp_path):
    exc = subprocess.TimeoutExpired(["klayout"], 1)
    assert timeout_progress(exc, None) is None
    assert timeout_progress(exc, tmp_path / "absent") is None


def _kept_log_progress(tmp_path: Path, log: bytes) -> str | None:
    (tmp_path / "deck-stdout.log").write_bytes(log)
    return timeout_progress(subprocess.TimeoutExpired(["klayout"], 1), tmp_path)


@pytest.mark.parametrize(
    ("log", "reached"),
    [
        (b"klt-drc-progress: A\nnoise\nklt-drc-progress: B\r\nnoise\n", "B"),
        (b"klt-drc-progress: A\nnoise\nklt-drc-progress: B", "A"),
        (b"\xff\nklt-drc-progress: A\nklt-drc-progress: \n", "A"),
        (b"x\rklt-drc-progress: mid-line\n", None),
    ],
)
def test_kept_log_is_read_like_captured_output(tmp_path, log, reached):
    assert _kept_log_progress(tmp_path, log) == reached
    assert last_progress(log.decode(errors="replace")) == reached


@pytest.mark.parametrize("length", [65535, 65536, 65537, 200_000])
def test_an_over_long_line_does_not_hide_or_forge_a_marker(tmp_path, length):
    # The second line carries marker text right where a bounded read splits it.
    filler = b"x" * length + b"klt-drc-progress: forged\n"
    log = b"klt-drc-progress: A\n" + filler
    assert _kept_log_progress(tmp_path, log) == "A"
    assert _kept_log_progress(tmp_path, log + b"klt-drc-progress: B\n") == "B"


def test_a_large_kept_log_is_not_held_in_memory(tmp_path):
    noise = (b"x" * 63 + b"\n") * (8 * 1024 * 1024 // 64)
    one_line = b"y" * (8 * 1024 * 1024) + b"\n"
    log = b"klt-drc-progress: V1.M1.EN.1\n" + noise + one_line + b"klt-drc-pro"

    (tmp_path / "deck-stdout.log").write_bytes(log)
    tracemalloc.start()
    try:
        reached = timeout_progress(subprocess.TimeoutExpired(["klayout"], 1), tmp_path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert reached == "V1.M1.EN.1"
    assert peak < 2 * 1024 * 1024


# --------------------------------------------------------------------------
# Through the command, with a stand-in klayout
# --------------------------------------------------------------------------


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """A ``klayout`` that writes ``TEST_DECK_STDOUT``, flushes and hangs."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    _write_gds(tmp_path / "test.gds")
    _write_deck_file(tmp_path / "deck.lydrc")
    binary = tmp_path / "test-klayout"
    binary.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "if sys.argv[1:] == ['-v']:\n    print('KLayout 0.30.12'); sys.exit(0)\n"
        "out = os.environ.get('TEST_DECK_STDOUT', '')\n"
        "sys.stdout.write(out); sys.stdout.flush()\n"
        "if os.environ.get('TEST_DECK_HANG'):\n    time.sleep(30)\n"
        "path = Path(next(a[7:] for a in sys.argv if a.startswith('report=')))\n"
        f"path.write_text({_EMPTY_RDB!r})\n"
    )
    binary.chmod(0o755)
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", str(binary))
    return monkeypatch


def _drc(*extra: str, deck: str = "deck.lydrc", gds: str = "test.gds") -> int:
    argv = ["drc", gds, "--engine", "klayout", "--deck-file", deck]
    return main([*argv, *extra])


_KEEP = [(), ("--keep-deck-artifacts", "kept")]


@pytest.mark.parametrize("keep", _KEEP, ids=["captured", "kept"])
def test_timeout_names_the_last_marker(stand_in, capsys, keep):
    stand_in.setenv(
        "TEST_DECK_STDOUT",
        "klt-drc-progress: Table 3.13.1 V1-V3\nklt-drc-progress: V1.M2.EN.2\n",
    )
    stand_in.setenv("TEST_DECK_HANG", "1")

    assert _drc("--timeout-s", "2", "--format", "json", *keep) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "klayout did not complete within 2.0s" in error["message"]
    assert error["message"].endswith("last reached in the deck: V1.M2.EN.2")
    assert error["last_progress"] == "V1.M2.EN.2"

    assert _drc("--timeout-s", "2", "--format", "text", *keep) == 1
    assert "last reached in the deck: V1.M2.EN.2" in capsys.readouterr().err


@pytest.mark.parametrize("keep", _KEEP, ids=["captured", "kept"])
def test_timeout_before_any_marker_names_nothing(stand_in, capsys, keep):
    stand_in.setenv("TEST_DECK_STDOUT", "asap7 execution_mode: flat\n")
    stand_in.setenv("TEST_DECK_HANG", "1")

    assert _drc("--timeout-s", "2", "--format", "json", *keep) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "klayout did not complete within 2.0s" in error["message"]
    assert "last reached" not in error["message"]
    assert "last_progress" not in error


def test_listing_timeout_keeps_the_last_marker(stand_in, capsys):
    stand_in.setenv("TEST_DECK_STDOUT", "klt-drc-progress: demo-rule\n")
    stand_in.setenv("TEST_DECK_HANG", "1")

    args = ["drc", "--engine", "klayout", "--deck-file", "deck.lydrc"]
    args += ["--list-rule-categories", "--timeout-s", "2", "--format", "json"]
    assert main(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "could not list rule categories" in error["message"]
    assert error["message"].endswith("last reached in the deck: demo-rule")
    assert error["last_progress"] == "demo-rule"


def test_listing_keeps_every_envelope_field_of_the_failure():
    cause = DrcError("boom", code="klayout_deck_aborted")
    cause.details = {"abort": {"deck": "d"}}

    assert vars(_not_listable("/d.drc", cause)) == vars(cause)


def test_markers_stay_out_of_deck_output(stand_in, capsys):
    stand_in.setenv("TEST_DECK_STDOUT", "klt-drc-progress: Table 3.2.1 WELL\nsummary\n")
    _drc("--format", "json", "--keep-deck-artifacts", "kept")
    report = json.loads(capsys.readouterr().out)
    assert report["deck_output"] == {
        "stdout": "summary\n",
        "truncated": False,
        "line_count": 1,
    }
    # The retained raw log is the run's original bytes.
    assert "klt-drc-progress" in Path("kept/deck-stdout.log").read_text()


# --------------------------------------------------------------------------
# The packaged ASAP7 deck
# --------------------------------------------------------------------------

_CALL_RE = re.compile(r'klt_progress\("([^"]*)"\)|\.output\("([^"]*)"')
_RULE_NAME_RE = re.compile(r"[A-Z0-9]+(?:\.[A-Z0-9]+)+")


def test_a_rule_marker_precedes_that_rule():
    """A marker named after a rule must be followed by that rule's output, or
    a timeout would blame the wrong one."""
    calls = _CALL_RE.findall(DECK_PATH.read_text(encoding="utf-8"))
    named = []
    for index, (marker, _) in enumerate(calls):
        if _RULE_NAME_RE.fullmatch(marker):
            assert calls[index + 1] == ("", marker)
            named.append(marker)
    assert {"V0.M1.EN.1", "V1.M1.EN.1", "V1.M2.EN.2", "V2.M3.EN.2"} <= set(named)
    assert set(named) - set(RULE_IDS) == {"FIN.GRID.1", "GATE.GRID.1"}


def _write_vias(path: Path) -> str:
    """One legally enclosed V1 and V2 on a 1 nm grid."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, box in (
        (19, kdb.Box(0, 0, 100, 18)),  # M1
        (21, kdb.Box(20, 0, 38, 18)),  # V1
        (20, kdb.Box(0, 0, 100, 18)),  # M2
    ):
        top.shapes(layout.layer(layer, 0)).insert(box)
    layout.write(str(path))
    return str(path)


def _stalled_deck(tmp_path: Path, marker: str) -> str:
    """The packaged deck, hanging right after it announces ``marker``."""
    line = f'klt_progress("{marker}")\n'
    text = DECK_PATH.read_text(encoding="utf-8")
    assert text.count(line) == 1
    deck = tmp_path / "stalled.drc"
    deck.write_text(text.replace(line, line + "sleep 600\n"), encoding="utf-8")
    return str(deck)


@_needs_klayout
@pytest.mark.parametrize("keep", _KEEP, ids=["captured", "kept"])
def test_packaged_deck_timeout_names_the_rule(tmp_path, monkeypatch, capsys, keep):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    gds = _write_vias(tmp_path / "vias.gds")
    deck = _stalled_deck(tmp_path, "V1.M2.EN.2")

    args = ("--timeout-s", "20", "--format", "json", *keep)
    assert _drc(*args, deck=deck, gds=gds) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["last_progress"] == "V1.M2.EN.2"
    assert error["message"].endswith("last reached in the deck: V1.M2.EN.2")


@_needs_klayout
def test_packaged_deck_success_keeps_its_report(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    gds = _write_vias(tmp_path / "vias.gds")

    rc = _drc(
        "--expect-rule-categories",
        str(len(RULE_IDS)),
        "--keep-deck-artifacts",
        "kept",
        "--format",
        "json",
        deck=str(DECK_PATH),
        gds=gds,
    )
    report = json.loads(capsys.readouterr().out)
    assert rc in (0, 3)
    assert report["coverage_assertion"]["satisfied"] is True
    assert report["deck_output"]["stdout"] == ""
    raw = Path("kept/deck-stdout.log").read_text()
    assert last_progress(raw) == "writing the report"
