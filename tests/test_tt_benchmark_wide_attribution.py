"""Verify the published Tiny Tapeout draw of 40 designs and its results."""

from __future__ import annotations

import hashlib
import re
from collections import Counter

from test_tt_benchmark_attribution import (
    ATTRIBUTION,
    BASELINE,
    GUIDE,
    HEX40,
    HEX_SUFFIX,
    REPO,
    ROOT,
    WIDE_BASELINE,
    WIDE_SAMPLE,
    leaves,
    load,
    table,
)

INDEX_COMMIT = "dfa8764c60911bd85ec42b9c30572c747cb81444"
INDEX_SHA256 = {
    "tt06": "b133c63f2b78d345e7676abd76f71965af29c6efb4a8c8f9d4750286418d3703",
    "tt07": "6ed8537abab19ef35cbb221d5500c281f917085e8fd32731d12cc407000802d3",
}
WIDE_ROWS_SHA256 = "849231198025933e8e9220ef39e5aac75af2f2ad5e2c00244628d27cfa89f068"


def rank_key(seed: str, shuttle: str, project: dict) -> str:
    fields = (seed, shuttle, project["macro"], project["commit"])
    return hashlib.sha256(b"\0".join(field.encode() for field in fields)).hexdigest()


def test_wide_sample_matches_its_recorded_draw():
    sample = load(WIDE_SAMPLE)
    draw = sample["draw"]
    assert (sample["shuttles"], draw["seed"], draw["per_shuttle"]) == (
        ["tt06", "tt07"],
        "klt-tt-wide-v1",
        20,
    )
    assert Counter(project["shuttle"] for project in sample["projects"]) == {
        "tt06": 20,
        "tt07": 20,
    }
    assert [project["shuttle"] for project in sample["projects"]] == sorted(
        project["shuttle"] for project in sample["projects"]
    )
    identities = "".join(
        f"{p['shuttle']}\t{p['macro']}\t{p['commit']}\n" for p in sample["projects"]
    )
    assert draw["rows_sha256"] == hashlib.sha256(identities.encode()).hexdigest()
    assert draw["rows_sha256"] == WIDE_ROWS_SHA256
    assert sample["source_indexes"] == [
        {
            "shuttle": shuttle,
            "repo": "https://github.com/TinyTapeout/tinytapeout-index",
            "commit": INDEX_COMMIT,
            "path": f"index/{shuttle}.json",
            "sha256": INDEX_SHA256[shuttle],
        }
        for shuttle in ("tt06", "tt07")
    ]
    assert load(ATTRIBUTION)["source_index"]["sha256"] == INDEX_SHA256["tt06"]
    for shuttle in sample["shuttles"]:
        keys = [
            rank_key(draw["seed"], shuttle, project)
            for project in sample["projects"]
            if project["shuttle"] == shuttle
        ]
        assert keys == sorted(keys) and len(set(keys)) == len(keys)


def test_every_wide_design_has_attribution():
    sample = load(WIDE_SAMPLE)
    baseline = load(WIDE_BASELINE)
    assert baseline["shuttles"] == sample["shuttles"]
    assert [p["macro"] for p in sample["projects"]] == [
        row["macro"] for row in baseline["designs"]
    ]
    measured = 0
    for project, row in zip(sample["projects"], baseline["designs"], strict=True):
        assert row["shuttle"] == project["shuttle"] in sample["shuttles"]
        assert project["author"] == project["author"].strip() and project["author"]
        assert project["title"] == project["title"].strip() and project["title"]
        assert REPO.fullmatch(project["repo"]) and HEX40.fullmatch(project["commit"])
        assert (row["repo"], row["commit"], row["author"]) == (
            project["repo"],
            project["commit"],
            project["author"],
        )
        assert isinstance(project["analog_pins"], list)
        if "instance_count" in row:
            measured += 1
            assert row["license"]["spdx"]
            assert re.fullmatch(r"[a-f0-9]{64}", row["source_sha256"])
            assert row["instance_count"] > 0 and row["area_um2"] > 0
            assert "exclusion_reason" not in row
        else:
            assert row["exclusion_reason"] and "area_um2" not in row
            assert not project["analog_pins"] or row["exclusion_reason"].startswith(
                "analog pins declared"
            )
    assert (baseline["measured"], baseline["excluded"], baseline["total"]) == (
        measured,
        len(sample["projects"]) - measured,
        len(sample["projects"]),
    )
    assert baseline["distribution"]["area_um2"]["n"] == measured
    assert sum(baseline["exclusions_by_reason"].values()) == baseline["excluded"]


def test_the_design_in_both_samples_measures_the_same():
    phase2 = {row["macro"]: row for row in load(BASELINE)["designs"]}
    shared = [row for row in load(WIDE_BASELINE)["designs"] if row["macro"] in phase2]
    assert len(shared) == 1 and "instance_count" in shared[0]
    for key in ("instance_count", "area_um2", "source_sha256", "license"):
        assert shared[0][key] == phase2[shared[0]["macro"]][key], key


def test_guide_wide_headline_reasons_and_distribution_match_the_files():
    guide = GUIDE.read_text()
    baseline = load(WIDE_BASELINE)
    headline = (
        f"{baseline['total']} designs drawn, {baseline['measured']} measured and "
        f"{baseline['excluded']} excluded"
    )
    assert headline in guide
    reasons = table(guide, "Reason", "Designs")
    assert reasons == [
        [reason, str(count)]
        for reason, count in baseline["exclusions_by_reason"].items()
    ]
    metrics = table(guide, "Metric", "Min", "Q1", "Median", "Q3", "Max")
    assert [cells[0] for cells in metrics] == ["Instances", "Area (µm²)"]
    for cells, key in zip(metrics, ("instance_count", "area_um2"), strict=True):
        stats = baseline["distribution"][key]
        assert cells[1:] == [
            str(stats[name]) for name in ("min", "q1", "median", "q3", "max")
        ]
        assert str(stats["n"]) in guide
    assert f"### The {baseline['excluded']} exclusions" in guide


def test_guide_wide_table_matches_the_published_files(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline

    rows = table(GUIDE.read_text(), "Shuttle", "Design", "Outcome")
    sample = load(WIDE_SAMPLE)["projects"]
    designs = load(WIDE_BASELINE)["designs"]
    assert len(rows) == len(designs)
    for cells, project, row in zip(rows, sample, designs, strict=True):
        (
            shuttle,
            macro,
            author,
            repo,
            commit,
            spdx,
            tiles,
            instances,
            area,
            outcome,
        ) = cells
        assert (shuttle, macro.strip("`")) == (project["shuttle"], project["macro"])
        assert author == project["author"] == row["author"]
        link = re.fullmatch(r"\[[^\]]+\]\((https://github\.com/[^)]+)\)", repo)
        assert link and link.group(1) == project["repo"]
        assert commit.strip("`") == project["commit"] == row["commit"]
        assert spdx == ((row["license"] or {}).get("spdx") or "unknown")
        assert tiles == project["tiles"]
        if "instance_count" in row:
            assert (instances, area, outcome) == (
                str(row["instance_count"]),
                str(row["area_um2"]),
                "measured",
            )
        else:
            assert (instances, area) == ("–", "–")
            assert outcome == tt_corpus_baseline.exclusion_category(
                row["exclusion_reason"]
            )


def test_guide_names_each_synthesis_failure():
    guide = GUIDE.read_text()
    failed = [
        row["macro"]
        for row in load(WIDE_BASELINE)["designs"]
        if row.get("exclusion_reason", "").startswith("klt synthesize exit")
    ]
    assert (
        len(failed) == load(WIDE_BASELINE)["exclusions_by_reason"]["synthesis failed"]
    )
    section = guide.split("### The 22 exclusions", 1)[1].split("### The 40 drawn", 1)[0]
    for macro in failed:
        assert f"`{macro}`" in section, macro


def test_guide_states_the_wide_pins():
    guide = GUIDE.read_text()
    pins = load(WIDE_BASELINE)["pins"]
    for pin in leaves(pins):
        value = pin.removeprefix("sha256:")
        assert value in guide, pin
        if HEX_SUFFIX.search(value):
            escaped = re.escape(value)
            assert re.search(rf"(?<![0-9a-f]){escaped}(?![0-9a-f])", guide), pin
            assert not re.search(rf"{escaped}[0-9a-f]", guide), pin
    phase2 = load(BASELINE)["pins"]
    assert {key: pins[key] for key in ("yosys", "abc", "pdk", "deck")} == {
        key: phase2[key] for key in ("yosys", "abc", "pdk", "deck")
    }
    assert pins["klt_version"] != phase2["klt_version"]
    assert "klt-a0428f37" in guide and pins["klt_git_commit"] in guide
