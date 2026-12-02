"""``--check --rerun`` replays the recorded negative control (issue #8217).

A curated (``--deck``) report recorded with ``--negative-control`` used to be
unverifiable under ``klt drc --check <report> --rerun``: the replay re-ran
only the layout, so the fresh report carried no ``negative_control`` block
and every controlled report drifted on that field alone (exit 3) even when
every verdict-bearing field agreed. The curated branch of
``rerun_drc_report`` now replays the recorded control first, through the
same ``recorded_negative_control_kwargs`` helper the klayout-engine branch
already uses, and that helper names an absent control file as the recorded
negative control for either engine.

Kept out of ``tests/test_drc.py``: that file sits at its per-file size
ceiling, so the #8217 coverage lands here instead (the helpers it needs are
imported from ``test_drc``, the same cross-module pattern
``test_drc_top_replay.py`` uses).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.drc import DrcError, rerun_drc_report, run_drc
from klayout_tools.drc_report_check import recorded_negative_control_kwargs
from test_drc import _make_clean_layout, _negative_control_pair, _write_report


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Shadows pytest's ``tmp_path`` for this module, seeding a ``.git``
    marker so the layouts resolve repo-scoped and ``--check``/``--rerun``
    can locate them -- the same override ``tests/test_drc.py`` applies
    (issue #2659; see its fixture for the full rationale)."""

    (tmp_path / ".git").mkdir()
    return tmp_path


def _record_curated_report_with_control(tmp_path):
    good, bad = _negative_control_pair(tmp_path)
    report_path = tmp_path / "controlled.drc.json"
    _write_report(
        report_path,
        run_drc(
            good,
            "sky130",
            negative_control=bad,
            negative_control_categories=["poly.width.1"],
        ),
    )
    return good, bad, str(report_path)


def test_rerun_replays_the_curated_negative_control(tmp_path):
    good, bad, report_path = _record_curated_report_with_control(tmp_path)

    result = rerun_drc_report(report_path)

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["negative_control"] == {
        "file": bad,
        "status": "passed",
        "violation_count": 1,
        "rules_found": ["poly.width.1"],
        "expected_categories": ["poly.width.1"],
    }


def test_cli_curated_rerun_with_negative_control_exits_zero(tmp_path, capsys):
    good, bad, report_path = _record_curated_report_with_control(tmp_path)
    capsys.readouterr()

    code = main(["drc", "--check", report_path, "--rerun", "--format", "json"])

    assert code == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["mode"] == "rerun"
    assert replay["status"] == "match"
    assert replay["fresh"]["negative_control"]["expected_categories"] == [
        "poly.width.1"
    ]


def test_curated_rerun_fails_when_the_control_stops_firing(tmp_path):
    good, bad, report_path = _record_curated_report_with_control(tmp_path)
    # The fixture no longer triggers the recorded category (a deck change that
    # stopped dispatching the rule looks the same from the control's side).
    _make_clean_layout().write(bad)

    with pytest.raises(DrcError) as exc:
        rerun_drc_report(report_path)

    assert exc.value.code == "negative_control_failed"
    assert bad in str(exc.value)


def test_cli_curated_rerun_control_failure_exits_one(tmp_path, capsys):
    good, bad, report_path = _record_curated_report_with_control(tmp_path)
    _make_clean_layout().write(bad)
    capsys.readouterr()

    code = main(["drc", "--check", report_path, "--rerun", "--format", "json"])

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert bad in error["message"]
    assert "no violations reported" in error["message"]


def test_curated_rerun_names_a_missing_recorded_control(tmp_path):
    good, bad, report_path = _record_curated_report_with_control(tmp_path)
    Path(bad).unlink()

    with pytest.raises(DrcError) as exc:
        rerun_drc_report(report_path)

    assert bad in str(exc.value)
    assert "negative control" in str(exc.value)


def test_curated_rerun_without_negative_control_is_unchanged(tmp_path):
    good, bad = _negative_control_pair(tmp_path)
    report_path = tmp_path / "plain.drc.json"
    _write_report(report_path, run_drc(good, "sky130"))

    result = rerun_drc_report(str(report_path))

    assert result["status"] == "match"
    assert "negative_control" not in result["fresh"]


def test_curated_rerun_resolves_a_relative_recorded_control_from_cwd(
    tmp_path, monkeypatch
):
    good, bad = _negative_control_pair(tmp_path)
    monkeypatch.chdir(tmp_path)
    report = run_drc(
        "good.gds",
        "sky130",
        negative_control="bad.gds",
        negative_control_categories=["poly.width.1"],
    )
    assert report["negative_control"]["file"] == "bad.gds"
    report_path = tmp_path / "relative.drc.json"
    _write_report(report_path, report)

    result = rerun_drc_report(str(report_path))

    assert result["status"] == "match"
    assert result["fresh"]["negative_control"]["file"] == "bad.gds"


def test_curated_rerun_relative_recorded_control_is_cwd_anchored(
    tmp_path, monkeypatch, tmp_path_factory
):
    good, bad = _negative_control_pair(tmp_path)
    monkeypatch.chdir(tmp_path)
    report_path = tmp_path / "relative.drc.json"
    _write_report(
        report_path,
        run_drc(
            "good.gds",
            "sky130",
            negative_control="bad.gds",
            negative_control_categories=["poly.width.1"],
        ),
    )
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))

    with pytest.raises(DrcError) as exc:
        rerun_drc_report(str(report_path))

    assert "bad.gds" in str(exc.value)
    assert "negative control" in str(exc.value)


def test_recorded_negative_control_kwargs_name_an_absent_control(tmp_path):
    gone = str(tmp_path / "gone.gds")

    with pytest.raises(DrcError) as exc:
        recorded_negative_control_kwargs(
            {
                "negative_control": {
                    "file": gone,
                    "expected_categories": ["poly.width.1"],
                }
            }
        )

    assert gone in str(exc.value)
    assert "negative control" in str(exc.value)


def test_recorded_negative_control_kwargs_empty_without_a_control():
    assert recorded_negative_control_kwargs({}) == {}
    assert recorded_negative_control_kwargs({"negative_control": None}) == {}
