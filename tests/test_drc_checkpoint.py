"""Tests for the curated DRC rule checkpoint (issue #9786,
`src/klayout_tools/drc_checkpoint.py`).

The runner half (`run_rules` appending one durable record per rule) and the
caller half (`read_partial` rebuilding a partial artifact) are checked against
a real `run_drc` over the committed sky130 `nfet-unit` pair, so "the
checkpoint accounts for the same outcomes as the report" is compared with the
report itself, not with a hand-written expectation.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import drc, drc_checkpoint, drc_negative_control
from klayout_tools.decks import get_deck

CORPUS = (
    Path(__file__).resolve().parent.parent
    / "benchmarks"
    / "design-agent"
    / "layout-corpus"
    / "nfet-unit"
)
NEG = str(CORPUS / "neg-drc.gds")
REFERENCE = str(CORPUS / "reference.gds")
DECK_ORDER = [rule.id for rule in get_deck("sky130")]


@pytest.fixture
def checkpoint_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / drc_checkpoint.CHECKPOINT_FILENAME
    monkeypatch.setenv(drc_checkpoint.CHECKPOINT_ENV, str(path))
    return path


def _partial(path: Path) -> dict | None:
    return drc_checkpoint.read_partial(str(path), request={"file": "x"}, job_id="job-1")


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.parametrize(
    ("version", "predates"),
    [
        ("0.10.0", True),
        ("0.9.2", True),
        ("0.10.1", True),
        ("0.10.2", False),
        ("0.10.2.dev1", False),
        ("0.10.3", False),
        ("0.10.10.dev67+g7d8ee69283f6", False),
        ("1.0.0", False),
        ("0.10", False),
        ("v0.10.0", False),
        ("", False),
        (None, False),
        (0, False),
    ],
)
def test_runner_predates_reads_release_strings_only(version, predates) -> None:
    assert drc_checkpoint.runner_predates(version) is predates


@pytest.mark.parametrize("tile", [None, "3x3"])
def test_complete_checkpoint_accounts_for_the_report(checkpoint_path, tile) -> None:
    """Every rule's record, read back, is the report's own outcome: same
    findings, counts, checked and skipped rules -- under `--tile` too, where
    the checkpoint must carry the *restricted* findings."""
    report = drc.run_drc(NEG, "sky130", tile=tile)
    partial = _partial(checkpoint_path)

    assert partial is not None
    assert report["violation_count"] >= 1  # the pair bites
    assert partial["violations"] == report["violations"]
    assert partial["rule_counts"] == report["rule_counts"]
    assert partial["rules"]["completed"] == [
        r for r in DECK_ORDER if r in set(report["coverage"]["rules_checked"])
    ]
    assert partial["rules"]["skipped"] == [
        r for r in DECK_ORDER if r in set(report["coverage"]["rules_skipped"])
    ]
    assert partial["rules"]["pending"] == []
    assert partial["rules"]["interrupted"] is None
    assert partial["deck"] == "sky130"
    assert partial["deck_content_hash"] == report["provenance"]["deck"]["content_hash"]
    assert partial["tile"] == (None if tile is None else [3, 3])


def test_checkpoint_does_not_change_the_report(checkpoint_path, monkeypatch) -> None:
    with_checkpoint = drc.run_drc(NEG, "sky130")
    assert checkpoint_path.exists()
    monkeypatch.delenv(drc_checkpoint.CHECKPOINT_ENV)
    assert drc.run_drc(NEG, "sky130") == with_checkpoint


def test_records_are_start_then_done_in_dispatch_order(checkpoint_path) -> None:
    drc.run_drc(NEG, "sky130", rules=["met1.*"])
    header, *events = _records(checkpoint_path)

    assert header["checkpoint"] == drc_checkpoint.CHECKPOINT_SCHEMA
    assert header["order"] == [r for r in DECK_ORDER if r.startswith("met1.")]
    assert set(header["not_selected"]) == set(DECK_ORDER) - set(header["order"])
    assert [
        ("start", e["start"]) if "start" in e else ("done", e["done"]) for e in events
    ] == [(kind, rule) for rule in header["order"] for kind in ("start", "done")]


def test_a_rule_killed_mid_run_is_pending_and_named_interrupted(
    checkpoint_path, monkeypatch
) -> None:
    class Killed(BaseException):
        """`timeout` killing the process: nothing after it runs."""

    real = drc._evaluate_rule
    seen: list[str] = []

    def kill_third(rule, setup, state) -> None:
        if len(seen) == 2:
            raise Killed
        seen.append(rule.id)
        real(rule, setup, state)

    monkeypatch.setattr(drc, "_evaluate_rule", kill_third)
    with pytest.raises(Killed):
        drc.run_drc(NEG, "sky130")

    partial = _partial(checkpoint_path)
    assert partial is not None
    finished = set(seen)
    assert set(partial["rules"]["completed"]) | set(partial["rules"]["skipped"]) == (
        finished
    )
    killed = partial["rules"]["interrupted"]
    assert killed is not None and killed not in finished
    assert partial["rules"]["pending"][0] == killed
    assert partial["continuation"]["rules"] == partial["rules"]["pending"]
    assert len(partial["rules"]["pending"]) == len(DECK_ORDER) - 2


def test_no_completed_rule_leaves_nothing_to_recover(checkpoint_path, monkeypatch):
    class Killed(BaseException):
        pass

    def kill_first(rule, setup, state) -> None:
        raise Killed

    monkeypatch.setattr(drc, "_evaluate_rule", kill_first)
    with pytest.raises(Killed):
        drc.run_drc(NEG, "sky130")
    assert _records(checkpoint_path)[-1] == {"start": DECK_ORDER[0]}
    assert _partial(checkpoint_path) is None


def test_a_torn_last_line_is_ignored_not_fatal(checkpoint_path) -> None:
    drc.run_drc(NEG, "sky130", rules=["met1.width.1"])
    text = checkpoint_path.read_text()
    checkpoint_path.write_text(text + '{"done":"met1.sp', encoding="utf-8")
    partial = _partial(checkpoint_path)
    assert partial is not None and partial["rules"]["completed"] == ["met1.width.1"]


@pytest.mark.parametrize(
    "content", ["", "not json\n", '{"checkpoint":"other/9"}\n', '["a"]\n']
)
def test_a_file_that_is_not_a_checkpoint_recovers_nothing(tmp_path, content) -> None:
    path = tmp_path / "cp.ndjson"
    path.write_text(content, encoding="utf-8")
    assert _partial(path) is None
    assert _partial(tmp_path / "missing.ndjson") is None


def test_negative_control_never_writes_the_checkpoint(checkpoint_path) -> None:
    """The control runs the same deck first; a kill during it must not leave
    its findings behind as if they were the layout under check's."""
    drc_negative_control.run_curated_control(
        NEG, "sky130", None, None, None, None, ["met1.width.1"]
    )
    assert not checkpoint_path.exists()

    drc.run_drc(
        REFERENCE, "sky130", negative_control=NEG, negative_control_categories=None
    )
    assert _partial(checkpoint_path)["violations"] == []  # the real layout's, clean


def test_unwritable_checkpoint_never_fails_the_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(
        drc_checkpoint.CHECKPOINT_ENV, str(tmp_path / "no-such-dir" / "cp.ndjson")
    )
    report = drc.run_drc(NEG, "sky130", rules=["met1.width.1"])
    assert report["violation_count"] == 1
    assert "checkpoint disabled" in capsys.readouterr().err
