"""Tests for distribution statistics and exclusion categories in the TT baseline."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_distribution_interpolates_at_p_times_n_minus_one(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline as baseline

    linear = {"n": 4, "min": 1, "q1": 1.75, "median": 2.5, "q3": 3.25, "max": 4}
    assert baseline.distribution([1, 2, 3, 4]) == linear
    assert baseline.distribution([4, 1, 3, 2]) == linear
    assert baseline.distribution([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == {
        "n": 10,
        "min": 1,
        "q1": 3.25,
        "median": 5.5,
        "q3": 7.75,
        "max": 10,
    }
    assert baseline.distribution([8115.2832, 11312.0992]) == {
        "n": 2,
        "min": 8115.2832,
        "q1": 8914.4872,
        "median": 9713.6912,
        "q3": 10512.8952,
        "max": 11312.0992,
    }
    assert baseline.distribution([7]) == {
        "n": 1,
        "min": 7,
        "q1": 7.0,
        "median": 7.0,
        "q3": 7.0,
        "max": 7,
    }
    assert baseline.distribution([]) is None


@pytest.mark.parametrize(
    "reason,category",
    [
        ("analog pins declared: [5, 0]", "analog pins declared"),
        (
            "source fetch failed: https://x: HTTP Error 404: Not Found",
            "pinned archive unavailable",
        ),
        ("no readable license in the repo at the pinned commit", "no readable license"),
        ("no license at the pinned commit", "no readable license"),
        ("missing Phase 1 manifest", "manifest not ingested"),
        ("manifest identity does not match the pinned sample", "manifest mismatch"),
        (
            "info.yaml must declare top_module and source_files",
            "no top module in project metadata",
        ),
        (
            "declared source missing from archive: src/project.sv",
            "declared source missing from archive",
        ),
        (
            "incomplete area_um2: cells_without_area=['$_DLATCH_N_']",
            "mapped cell without Liberty area",
        ),
        (
            "klt synthesize exit 1: yosys synthesis failed: ERROR: syntax error",
            "synthesis failed",
        ),
        ("something new", "other"),
    ],
)
def test_exclusion_category(reason, category, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline as baseline

    assert baseline.exclusion_category(reason) == category
