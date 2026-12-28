"""Slow-rule stderr progress for the curated ``klt drc`` engine (issue #8307).

The curated engine checks every rule flat, so a large macro can spend
minutes in one rule with no signal. A rule that takes
``drc_rule_progress.SLOW_RULE_SECONDS`` or more earns one stderr line as it
finishes; stdout and the JSON report stay byte-identical to an untimed run.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import klayout.db as kdb

from klayout_tools import drc_rule_progress
from klayout_tools.cli import main
from klayout_tools.decks import DrcRule, get_deck
from klayout_tools.drc import rerun_drc_report, run_drc

# Three single-layer width rules on three layers, so a scripted clock can give
# each its own duration and the stderr order can be checked against deck order.
_SYNTHETIC_DECK = [
    DrcRule(
        id=f"syn.width.{n}.1",
        description=f"synthetic: layer {n} width",
        layer=(10 * n, 0),
        check="width",
        threshold_dbu=100,
    )
    for n in (1, 2, 3)
]


class _ScriptedTime:
    """Stands in for the ``time`` module inside ``drc_rule_progress``: every
    ``monotonic()`` call returns the running total, and every second call --
    the one closing a rule -- first advances it by the next scripted
    duration, so rule ``n`` "took" ``durations[n]``. Past the script every
    call stands still."""

    def __init__(self, durations: list[float]) -> None:
        self._durations = iter(durations)
        self._now = 0.0
        self._calls = 0

    def monotonic(self) -> float:
        self._calls += 1
        if self._calls % 2 == 0:
            self._now += next(self._durations, 0.0)
        return self._now


def _write_synthetic_layout(path: Path) -> Path:
    """A layout with one wide box on each of the synthetic deck's layers: no
    rule fires, so the report is `clean` and identical across runs."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for rule in _SYNTHETIC_DECK:
        top.shapes(layout.layer(*rule.layer)).insert(kdb.Box(0, 0, 2000, 2000))
    layout.write(str(path))
    return path


def _write_clean_sky130_layout(path: Path) -> Path:
    """A poly shape wide enough to pass every sky130 deck rule."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    poly = layout.layer(66, 20)
    layout.set_info(poly, kdb.LayerInfo(66, 20, "poly.drawing"))
    top.shapes(poly).insert(kdb.Box(0, 0, 200, 2000))
    layout.write(str(path))
    return path


def _use_synthetic_deck(monkeypatch) -> None:
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: _SYNTHETIC_DECK)
    monkeypatch.setattr("klayout_tools.drc.get_nominal_dbu", lambda name: 0.001)
    monkeypatch.setattr("klayout_tools.drc.get_layer_names", lambda name: {})


def _seed_repo_root(path: Path) -> Path:
    """Seed ``path`` as a repo root, so ``run_drc`` records its input as
    ``scope: "repo"`` -- the only shape ``--check --rerun`` can resolve."""
    (path / ".git").mkdir()
    return path


def test_slow_rule_prints_one_stderr_line_and_leaves_report_unchanged(
    tmp_path, monkeypatch, capsys
):
    """Issue #8307: a rule that took 5 s or more earns exactly one stderr line
    naming it and its elapsed seconds, in deck order; a rule under the
    threshold earns none, and exactly at it (the bound is inclusive) does; the
    report equals an untimed run's, and an untimed run prints nothing."""
    _use_synthetic_deck(monkeypatch)
    path = _write_synthetic_layout(tmp_path / "clean.gds")

    untimed = run_drc(str(path), "synthetic")
    untimed_capture = capsys.readouterr()
    assert untimed_capture.out == ""
    assert untimed_capture.err == ""

    monkeypatch.setattr(drc_rule_progress, "time", _ScriptedTime([4.9, 5.0, 12.34]))
    timed = run_drc(str(path), "synthetic")

    captured = capsys.readouterr()
    assert timed == untimed
    assert captured.out == ""
    assert captured.err.splitlines() == [
        "drc: rule syn.width.2.1 took 5.0s",
        "drc: rule syn.width.3.1 took 12.3s",
    ]


def test_slow_rule_line_format():
    assert drc_rule_progress.SLOW_RULE_SECONDS == 5.0
    assert (
        drc_rule_progress.slow_rule_line("poly.space.1", 12.34)
        == "drc: rule poly.space.1 took 12.3s"
    )


def test_cli_json_stdout_and_output_file_identical_with_slow_rules(
    tmp_path, monkeypatch, capsys
):
    """Under ``--format json`` the progress line is stderr-only: stdout is the
    same envelope as an untimed run and the ``-o`` copy is byte-identical."""
    _use_synthetic_deck(monkeypatch)
    path = _write_synthetic_layout(tmp_path / "clean.gds")
    untimed_out = tmp_path / "untimed.json"
    timed_out = tmp_path / "timed.json"
    argv = ["drc", str(path), "--deck", "synthetic", "--format", "json"]

    untimed_code = main([*argv, "-o", str(untimed_out)])
    untimed = capsys.readouterr()
    assert untimed_code == 0
    assert untimed.err == ""

    monkeypatch.setattr(drc_rule_progress, "time", _ScriptedTime([0.0, 6.5, 0.0]))
    timed_code = main([*argv, "-o", str(timed_out)])
    timed = capsys.readouterr()

    assert timed_code == untimed_code
    assert json.loads(timed.out)["status"] == "clean"
    assert timed.out == untimed.out
    assert timed_out.read_bytes() == untimed_out.read_bytes()
    assert timed.err.splitlines() == ["drc: rule syn.width.2.1 took 6.5s"]


def test_cli_text_stdout_untouched_with_slow_rules(tmp_path, monkeypatch, capsys):
    _use_synthetic_deck(monkeypatch)
    path = _write_synthetic_layout(tmp_path / "clean.gds")
    argv = ["drc", str(path), "--deck", "synthetic", "--format", "text"]

    untimed_code = main(argv)
    untimed = capsys.readouterr()
    assert untimed.err == ""

    monkeypatch.setattr(drc_rule_progress, "time", _ScriptedTime([9.0]))
    timed_code = main(argv)
    timed = capsys.readouterr()

    assert timed_code == untimed_code
    assert timed.out == untimed.out
    assert timed.err.splitlines() == ["drc: rule syn.width.1.1 took 9.0s"]


def test_closed_stderr_does_not_fail_the_run(tmp_path, monkeypatch, capsys):
    """A stderr nobody can write to (closed pipe, full disk) must never turn
    a finished DRC run into a traceback: the line is dropped and the report
    is the untimed run's."""
    _use_synthetic_deck(monkeypatch)
    path = _write_synthetic_layout(tmp_path / "clean.gds")
    untimed = run_drc(str(path), "synthetic")
    capsys.readouterr()

    closed = (tmp_path / "stderr.log").open("w")
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    monkeypatch.setattr(drc_rule_progress, "time", _ScriptedTime([7.0]))

    assert run_drc(str(path), "synthetic") == untimed


def test_check_rerun_still_matches_with_slow_rules(tmp_path, monkeypatch, capsys):
    """The edge the issue names: elapsed times never enter the report, so a
    committed report still replays to `match` while stderr carries the slow
    line -- against the real sky130 deck, so the rerun's own deck-content
    check is exercised too. A skipped rule is timed like a checked one (the
    deck's first rule here: its layer is absent), so the line names it."""
    repo = _seed_repo_root(tmp_path)
    path = _write_clean_sky130_layout(repo / "clean.gds")
    report_path = repo / "clean.drc.json"
    report_path.write_text(json.dumps(run_drc(str(path), "sky130")))
    capsys.readouterr()

    monkeypatch.setattr(drc_rule_progress, "time", _ScriptedTime([5.0]))
    result = rerun_drc_report(str(report_path))

    captured = capsys.readouterr()
    assert result["mode"] == "rerun"
    assert result["status"] == "match"
    assert result["drift"] == []
    assert captured.out == ""
    first_rule = get_deck("sky130")[0].id
    assert captured.err.splitlines() == [f"drc: rule {first_rule} took 5.0s"]
