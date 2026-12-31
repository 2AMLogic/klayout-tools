"""What a timed-out native deck run reports besides the last marker (issue
#12373): when it reached each one, the KLayout process's peak memory and, for
the packaged ASAP7 deck, the execution mode that ran."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import drc_klayout_progress
from klayout_tools.decks import asap7_execution
from klayout_tools.drc_klayout_progress import (
    MAX_MARKERS,
    DeckWatch,
    KlayoutDeckTimeout,
    _peak_rss_bytes,
)
from test_drc_klayout_progress import (
    _KEEP,
    _drc,
    _needs_klayout,
    _stalled_deck,
    _watched,
    _write_vias,
    stand_in,
)

__all__ = ["stand_in"]  # a fixture, used by name

_needs_proc = pytest.mark.skipif(
    not Path("/proc/self/status").exists(),
    reason="peak memory is read from Linux's /proc",
)

# --------------------------------------------------------------------------
# Following a log, and what the error carries
# --------------------------------------------------------------------------


def test_a_growing_log_is_followed_and_each_marker_keeps_its_time(tmp_path):
    log = tmp_path / "log"
    watch = DeckWatch()
    with log.open("wb", buffering=0) as out, log.open("rb") as tail:
        out.write(b"klt-drc-progress: A\nklt-drc-prog")
        watch.read(tail, 1.0)
        watch.read(tail, 2.0)
        out.write(b"ress: B\n")
        watch.read(tail, 3.0)
    assert list(watch.markers) == [("A", 1.0), ("B", 3.0)]


@pytest.mark.parametrize("size", [65_536, 65_537])
@pytest.mark.parametrize("split", [0, 40_000, 65_536])
def test_marker_length_limit_is_independent_of_poll_boundaries(tmp_path, size, split):
    prefix = b"klt-drc-progress: "
    name = b"x" * (size - len(prefix) - 1)
    line = prefix + name + b"\n"
    log = tmp_path / "log"
    watch = DeckWatch()
    with log.open("wb", buffering=0) as out, log.open("rb") as tail:
        out.write(line[:split])
        watch.read(tail, 1.0)
        out.write(line[split:] + b"klt-drc-progress: next\n")
        watch.read(tail, 2.0)
    expected = [name.decode(), "next"] if size == 65_536 else ["next"]
    assert [marker for marker, _ in watch.markers] == expected


def test_only_the_latest_markers_are_listed_and_the_rest_counted(tmp_path):
    lines = "".join(f"klt-drc-progress: {i}\n" for i in range(MAX_MARKERS + 5))
    (tmp_path / "log").write_text(lines)

    details = KlayoutDeckTimeout("t", _watched(tmp_path / "log"), {}).details

    assert details["progress_omitted"] == 5
    assert len(details["progress"]) == MAX_MARKERS
    assert details["progress"][0] == {"name": "5", "elapsed_s": 1.0}
    assert details["last_progress"] == str(MAX_MARKERS + 4)


def test_nothing_seen_adds_no_field_at_all():
    error = KlayoutDeckTimeout("klayout did not complete", DeckWatch(), {})
    assert str(error) == "klayout did not complete"
    assert error.details is None


def test_memory_of_a_process_that_is_gone_is_not_guessed():
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    assert _peak_rss_bytes(process.pid) is None


@_needs_proc
def test_memory_is_that_of_klayout_behind_a_wrapper_script(tmp_path):
    ready = tmp_path / "ready"
    child = (
        "import time; from pathlib import Path; held = b'x' * (100 << 20); "
        f"Path({str(ready)!r}).touch(); time.sleep(60)"
    )
    wrapper = subprocess.Popen(
        ["sh", "-c", '"$0" -c "$1"; true', sys.executable, child],
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _peak_rss_bytes(wrapper.pid) > 100 << 20
    finally:
        os.killpg(wrapper.pid, signal.SIGKILL)
        wrapper.wait()


# --------------------------------------------------------------------------
# Through the command, with a stand-in klayout
# --------------------------------------------------------------------------


@pytest.mark.parametrize("keep", _KEEP, ids=["captured", "kept"])
def test_timeout_lists_each_marker_with_its_time(stand_in, capsys, keep):
    stand_in.setenv("TEST_DECK_STDOUT", "klt-drc-progress: first\n")
    stand_in.setenv("TEST_DECK_LATER", "klt-drc-progress: second")
    stand_in.setenv("TEST_DECK_HANG", "1")

    assert _drc("--timeout-s", "3", "--format", "json", *keep) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    first, second = error["progress"]
    assert (first["name"], second["name"]) == ("first", "second")
    assert 0 <= first["elapsed_s"] < second["elapsed_s"] <= 4
    assert second["elapsed_s"] - first["elapsed_s"] >= 0.8
    assert error["last_progress"] == "second"
    # A deck that is not the packaged one states no mode.
    assert "deck_execution" not in error
    assert "progress_omitted" not in error


@_needs_proc
@pytest.mark.parametrize("keep", _KEEP, ids=["captured", "kept"])
def test_timeout_reports_peak_memory(stand_in, capsys, keep):
    stand_in.setenv("TEST_DECK_HANG", "1")

    assert _drc("--timeout-s", "2", "--format", "json", *keep) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    # At least a running interpreter's worth, and in bytes rather than kB.
    assert error["peak_rss_bytes"] > 1 << 20


def test_timeout_leaves_memory_out_where_it_cannot_be_measured(
    stand_in, monkeypatch, capsys
):
    monkeypatch.setattr(drc_klayout_progress, "_peak_rss_bytes", lambda pid: None)
    stand_in.setenv("TEST_DECK_HANG", "1")

    assert _drc("--timeout-s", "2", "--format", "json") == 1
    assert "peak_rss_bytes" not in json.loads(capsys.readouterr().err)["error"]


# --------------------------------------------------------------------------
# The packaged ASAP7 deck
# --------------------------------------------------------------------------


def _write_magnified(path: Path) -> str:
    """One magnified placement, which hierarchical execution falls back on."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, child = layout.create_cell("TOP"), layout.create_cell("CHILD")
    child.shapes(layout.layer(19, 0)).insert(kdb.Box(0, 0, 100, 18))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(2.0)))
    layout.write(str(path))
    return str(path)


_HIERARCHICAL = ("--deck-var", "execution_mode=hierarchical")
_FALLBACK = "magnified_or_non_orthogonal_placement"


@_needs_klayout
@pytest.mark.parametrize(
    ("write", "extra", "mode_line", "execution"),
    [
        (
            _write_vias,
            (),
            "asap7 execution_mode: flat",
            {"mode": "flat", "requested_mode": "flat"},
        ),
        (
            _write_vias,
            _HIERARCHICAL,
            "asap7 execution_mode: hierarchical",
            {
                "mode": "hierarchical",
                "requested_mode": "hierarchical",
                "flat_rules": list(asap7_execution.FLAT_RULES),
            },
        ),
        (
            _write_magnified,
            _HIERARCHICAL,
            f"asap7 execution_mode: flat ({_FALLBACK})",
            {
                "mode": "flat",
                "requested_mode": "hierarchical",
                "fallback_reason": _FALLBACK,
            },
        ),
    ],
    ids=["flat", "hierarchical", "fallback"],
)
def test_packaged_deck_timeout_before_the_first_table(
    tmp_path, monkeypatch, capsys, write, extra, mode_line, execution
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    gds = write(tmp_path / "in.gds")
    deck = _stalled_deck(tmp_path, "layers and derived layers")
    # The stalled copy stands for the packaged deck, which is matched by content.
    monkeypatch.setattr(asap7_execution, "DECK_PATH", Path(deck))

    args = ("--timeout-s", "15", "--format", "json", *extra)
    assert _drc(*args, deck=deck, gds=gds) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert [marker["name"] for marker in error["progress"]] == [
        "input loaded",
        mode_line,
        "layers and derived layers",
    ]
    assert error["deck_execution"] == execution
    assert f"; execution mode: {execution['mode']}; " in error["message"]


@_needs_klayout
def test_packaged_deck_timeout_before_the_mode_is_settled_states_none(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    gds = _write_vias(tmp_path / "vias.gds")
    deck = _stalled_deck(tmp_path, "input loaded")
    monkeypatch.setattr(asap7_execution, "DECK_PATH", Path(deck))

    args = ("--timeout-s", "15", "--format", "json", *_HIERARCHICAL)
    assert _drc(*args, deck=deck, gds=gds) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["last_progress"] == "input loaded"
    assert "deck_execution" not in error
