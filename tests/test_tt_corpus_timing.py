"""Post-mapping setup slack beside area in the tt06 sky130A baseline (#8182).

The synthesis requests stay unconstrained; ``klt sta`` times a digest-checked
copy of each mapped netlist under the clock the shuttle index records.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_tt_corpus_baseline import (
    DECK,
    OPENROAD,
    PROJECTS,
    cache_project,
    report,
    run_fixture,
    sta_report,
)

ROOT = Path(__file__).resolve().parents[1]
SLOW_HZ, NO_CLOCK, _, _ = PROJECTS


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline

    return tt_corpus_baseline


def cache_all(cache):
    for project in PROJECTS:
        cache_project(cache, project)


def measured(**overrides):
    responses = {p["macro"]: (0, report(p)) for p in PROJECTS}
    responses.update(overrides)
    return responses


def sta_for(project, changes, code=0):
    """A klt sta reply for ``project`` whose report carries ``changes``."""
    return lambda top, digest: (
        code,
        sta_report(project, digest, **resolve(changes, top, digest)),
    )


def resolve(changes, top, digest):
    return changes(top, digest) if callable(changes) else changes


def other_provenance(**changes):
    """Report changes that alter one ``provenance`` field, keeping the digest."""
    return lambda top, digest: {
        "provenance": {**sta_report({"macro": top}, digest)["provenance"], **changes}
    }


@pytest.mark.parametrize(
    ("clock_hz", "period"),
    [
        (1000, 1_000_000.0),
        (50_000_000, 20.0),
        (75_000_000, 13.333333333333334),
        (0, None),
        (-5, None),
        (None, None),
        (True, None),
        ("50000000", None),
        (float("inf"), None),
        (float("nan"), None),
    ],
)
def test_clock_period_comes_from_a_positive_indexed_rate(sweep, clock_hz, period):
    assert sweep.clock_period_ns(clock_hz) == period


def test_rows_carry_slack_or_a_timing_exclusion_beside_unchanged_area(
    tmp_path, monkeypatch
):
    cache_all(tmp_path)
    for path in (tmp_path / "manifests/tt06").glob("*.json"):
        assert "clock_hz" not in json.loads(path.read_text())
    periods = []
    result = run_fixture(tmp_path, monkeypatch, measured(), sta_requests=periods)
    assert (result["measured"], result["excluded"]) == (4, 0)
    assert (result["timing_measured"], result["timing_excluded"]) == (3, 1)
    assert result["pins"]["openroad"] == OPENROAD
    assert dict(periods) == {
        SLOW_HZ["macro"]: 1_000_000.0,
        PROJECTS[2]["macro"]: 20.0,
        PROJECTS[3]["macro"]: 20.0,
    }
    rows = {row["macro"]: row for row in result["designs"]}
    for project in (SLOW_HZ, PROJECTS[2], PROJECTS[3]):
        row = rows[project["macro"]]
        assert row["clock_hz"] == project["clock_hz"]
        assert (row["instance_count"], row["area_um2"]) == (53, 17.25)
        assert row["worst_slack_ns"] == 17.9453
        assert "timing_exclusion_reason" not in row
    unclocked = rows[NO_CLOCK["macro"]]
    assert (unclocked["instance_count"], unclocked["area_um2"]) == (53, 17.25)
    assert "worst_slack_ns" not in unclocked
    assert unclocked["timing_exclusion_reason"] == "no positive indexed clock_hz"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"worst_slack_ns": 1e39, "timing_status": "unconstrained"}, "unconstrained"),
        ({"worst_slack_ns": None}, "non-finite"),
        ({"worst_slack_ns": "17.9"}, "non-finite"),
        ({"worst_slack_ns": True}, "non-finite"),
        ({"hdl_toplevel": "leaf"}, "different top module"),
        ({"geometry_source": "routed"}, "did not estimate"),
        ({"engine": "opensta"}, "missing OpenROAD identity"),
        ({"engine_version": ""}, "missing OpenROAD identity"),
        ({"liberty_warnings": {"count": 3}}, "liberty model warnings: 3"),
        ({"status": "error"}, "klt sta status: error"),
        (
            other_provenance(
                input={"content_hash": "sha256:" + "f" * 64, "role": "netlist"}
            ),
            "timed a different netlist",
        ),
        (other_provenance(klt_version="0.8"), "different klt"),
        (
            other_provenance(pdk={"name": "sky130A", "version": "other"}),
            "different PDK",
        ),
        (
            other_provenance(deck={**DECK, "content_hash": "sha256:" + "f" * 64}),
            "different Liberty",
        ),
    ],
)
def test_slack_needs_a_constrained_report_on_this_netlist_and_pins(
    tmp_path, monkeypatch, changes, reason
):
    cache_all(tmp_path)
    result = run_fixture(
        tmp_path,
        monkeypatch,
        measured(),
        sta={SLOW_HZ["macro"]: sta_for(SLOW_HZ, changes)},
    )
    row = result["designs"][0]
    assert (row["instance_count"], row["area_um2"]) == (53, 17.25)
    assert "exclusion_reason" not in row and "worst_slack_ns" not in row
    assert reason in row["timing_exclusion_reason"]
    assert (result["measured"], result["timing_measured"]) == (4, 2)
    assert result["designs"][2]["worst_slack_ns"] == 17.9453
    assert result["pins"]["openroad"] == OPENROAD


def test_negative_slack_is_a_measurement_and_is_kept(tmp_path, monkeypatch):
    cache_all(tmp_path)
    result = run_fixture(
        tmp_path,
        monkeypatch,
        measured(),
        sta={SLOW_HZ["macro"]: sta_for(SLOW_HZ, {"worst_slack_ns": -0.51326})},
    )
    assert result["designs"][0]["worst_slack_ns"] == -0.51326
    assert result["timing_measured"] == 3


def test_klt_sta_failure_keeps_the_synthesis_measurement(tmp_path, monkeypatch):
    cache_all(tmp_path)
    failed = {
        PROJECTS[2]["macro"]: (
            1,
            {
                "schema_version": 1,
                "error": {"command": "sta", "message": "no clock clk"},
            },
        )
    }
    result = run_fixture(tmp_path, monkeypatch, measured(), sta=failed)
    row = result["designs"][2]
    assert row["timing_exclusion_reason"] == "klt sta exit 1: no clock clk"
    assert (row["instance_count"], row["area_um2"]) == (53, 17.25)
    assert "exclusion_reason" not in row
    assert (result["measured"], result["excluded"], result["timing_measured"]) == (
        4,
        0,
        2,
    )


def test_openroad_must_match_the_first_timed_design(tmp_path, monkeypatch):
    cache_all(tmp_path)
    last = PROJECTS[3]
    result = run_fixture(
        tmp_path,
        monkeypatch,
        measured(),
        sta={last["macro"]: sta_for(last, {"engine_version": "other-build"})},
    )
    assert "different OpenROAD" in result["designs"][3]["timing_exclusion_reason"]
    assert result["pins"]["openroad"] == OPENROAD
    assert result["timing_measured"] == 2


def test_synthesis_exclusions_carry_no_timing_fields(tmp_path, monkeypatch):
    cache_all(tmp_path)
    failed = {
        NO_CLOCK["macro"]: (
            1,
            {"schema_version": 1, "error": {"command": "synthesize", "message": "x"}},
        )
    }
    result = run_fixture(tmp_path, monkeypatch, measured(**failed))
    row = result["designs"][1]
    assert row["exclusion_reason"] == "klt synthesize exit 1: x"
    assert not {"timing_exclusion_reason", "worst_slack_ns"} & row.keys()
    assert (
        result["measured"],
        result["excluded"],
        result["timing_measured"],
        result["timing_excluded"],
    ) == (3, 1, 3, 0)
