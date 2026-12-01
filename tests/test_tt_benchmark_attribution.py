"""Drift guards for the published Tiny Tapeout benchmark (Epic #520, #8119).

``docs/guides/tinytapeout-benchmark.md`` is the harness README. These checks
fail when its attribution table, file hashes, pins, headline or reproduce
commands drift from the published data, and when any published design lacks
attribution.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "corpus"
GUIDE = ROOT / "docs" / "guides" / "tinytapeout-benchmark.md"
REPORT = ROOT / "docs" / "reports" / "tt-gf180mcu-corpus-run.md"
SAMPLE = "tt06_sky130_sample.json"
BASELINE = "tt_sky130_baseline.json"
RESULTS = "tt_sky130_optimized.json"
AUTHORS = "tt_sky130_authors.json"
ATTRIBUTION = "tt06_sky130_attribution.json"
WIDE_SAMPLE = "tt_sky130_wide_sample.json"
WIDE_BASELINE = "tt_sky130_wide_baseline.json"
PUBLISHED = (
    SAMPLE,
    ATTRIBUTION,
    BASELINE,
    RESULTS,
    AUTHORS,
    "tt_gf180_slots.tsv",
    "tt_gf0p2_drc_sample.json",
    WIDE_SAMPLE,
    WIDE_BASELINE,
)
INDEX_COMMIT = "dfa8764c60911bd85ec42b9c30572c747cb81444"
INDEX_SHA256 = {
    "tt06": "b133c63f2b78d345e7676abd76f71965af29c6efb4a8c8f9d4750286418d3703",
    "tt07": "6ed8537abab19ef35cbb221d5500c281f917085e8fd32731d12cc407000802d3",
}
WIDE_ROWS_SHA256 = "849231198025933e8e9220ef39e5aac75af2f2ad5e2c00244628d27cfa89f068"
WIDE_CMP = "cmp /tmp/tt-wide-baseline.json tests/corpus/tt_sky130_wide_baseline.json"
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX_SUFFIX = re.compile(r"[0-9a-f]{7,}$")
REPO = re.compile(r"https://github\.com/[^/]+/[^/]+|git@github\.com:[^/]+/[^/]+")


def load(name: str) -> dict:
    return json.loads((CORPUS / name).read_text())


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def table(text: str, *header: str) -> list[list[str]]:
    """Rows of the first markdown table whose header names every given cell."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("|") and all(name in cells_of(line) for name in header):
            rows = []
            for row in lines[index + 2 :]:
                if not row.startswith("|"):
                    break
                rows.append(cells_of(row))
            return rows
    raise AssertionError(f"no table with header cells {header}")


def leaves(value: object) -> list[str]:
    if isinstance(value, dict):
        return [item for member in value.values() for item in leaves(member)]
    return [value] if isinstance(value, str) else []


def headline(results: dict) -> str:
    rows = results["designs"]
    parts = []
    for label, before, after in (
        ("area", "baseline_area_um2", "optimized_area_um2"),
        ("instance-count", "baseline_count", "optimized_count"),
    ):
        changes = [
            100 * (row[before] - row[after]) / row[before]
            for row in rows
            if after in row and row[before] > 0
        ]
        value = f"{mean(changes):g}%" if changes else "unavailable"
        coverage = f"{len(changes)} included, {len(rows) - len(changes)} excluded"
        parts.append(f"Mean {label} reduction {value} ({coverage})")
    return ". ".join(parts)


def authors_headline(authors: dict) -> str:
    rows = authors["designs"]
    parts = []
    for label in ("raw", "filtered"):
        changes = [
            row["difference"][label]["area_pct"]
            for row in rows
            if label in row.get("difference", {})
            and row["difference"][label]["area_pct"] is not None
        ]
        value = f"{mean(changes):g}%" if changes else "unavailable"
        coverage = f"{len(changes)} included, {len(rows) - len(changes)} excluded"
        parts.append(
            f"Mean {label} area difference klt minus the authors {value} ({coverage})"
        )
    counted = f"{authors['measured']} measured of {authors['total']}"
    return f"{counted}. " + ". ".join(parts)


def comparison_cells(row: dict, key: str) -> list[str]:
    """The guide's cells for one design of a klt-versus-the-authors table."""
    if key not in row.get("difference", {}):
        return ["–"] * 7
    klt = row["klt"] if key == "raw" else row["klt"]["filtered"]
    authors = row["authors"] if key == "raw" else row["authors"]["filtered"]
    difference = row["difference"][key]
    pct = "–" if difference["area_pct"] is None else f"{difference['area_pct']:+.2f}%"
    return [
        f"`{row['macro']}`",
        str(authors["cells"]),
        f"{authors['area_um2']:.4f}",
        str(klt["cells"]),
        f"{klt['area_um2']:.4f}",
        f"{difference['area_um2']:+.4f}",
        pct,
        f"{difference['cells']:+d}" if difference["cells"] else "0",
    ]


def test_every_published_phase2_design_has_attribution():
    designs = load(ATTRIBUTION)["designs"]
    credit = {row["macro"]: row for row in designs}
    macros = [row["macro"] for row in designs]
    assert len(credit) == len(designs)
    assert all(row["author"].strip() and row["title"].strip() for row in designs)
    for name, key in (
        (SAMPLE, "projects"),
        (BASELINE, "designs"),
        (RESULTS, "designs"),
        (AUTHORS, "designs"),
    ):
        published = load(name)[key]
        assert [row["macro"] for row in published] == macros, name
        for row in published:
            assert (credit[row["macro"]]["repo"], credit[row["macro"]]["commit"]) == (
                row["repo"],
                row["commit"],
            ), (name, row["macro"])
    for name in (BASELINE, RESULTS, AUTHORS):
        assert all(row["license"]["spdx"] for row in load(name)["designs"]), name
    authors = {row["macro"]: row for row in load(AUTHORS)["designs"]}
    for row in load(ATTRIBUTION)["designs"]:
        joined = authors[row["macro"]]
        assert (joined["title"], joined["author"]) == (row["title"], row["author"])


def test_guide_attribution_table_matches_the_attribution_file():
    rows = table(GUIDE.read_text(), "Design", "Author(s)")
    designs = load(ATTRIBUTION)["designs"]
    licenses = {
        row["macro"]: row["license"]["spdx"] for row in load(BASELINE)["designs"]
    }
    assert len(rows) == len(designs)
    for cells, design in zip(rows, designs, strict=True):
        macro, title, author, repo, commit, spdx = cells
        assert macro == f"`{design['macro']}`"
        assert (title, author, commit.strip("`")) == (
            design["title"],
            design["author"],
            design["commit"],
        )
        link = re.fullmatch(r"\[[^\]]+\]\((https://github\.com/[^)]+)\)", repo)
        assert link and link.group(1) == design["repo"]
        assert spdx == licenses[design["macro"]]
    guide = GUIDE.read_text()
    index = load(ATTRIBUTION)["source_index"]
    assert index["commit"] in guide and index["sha256"] in guide


def test_guide_hashes_match_the_published_files():
    rows = table(GUIDE.read_text(), "File", "SHA-256")
    assert {path.strip("`") for path, _, _ in rows} == {
        f"tests/corpus/{name}" for name in PUBLISHED
    }
    for path, _, digest in rows:
        file = ROOT / path.strip("`")
        assert file.is_file(), path
        assert sha256(file) == digest.strip("`"), path


def test_guide_klt_versus_the_authors_tables_match_the_authors_file():
    guide = GUIDE.read_text()
    authors = load(AUTHORS)
    rows = authors["designs"]
    assert authors_headline(authors) in guide
    assert (authors["measured"], authors["total"]) == (
        sum("difference" in row for row in rows),
        len(rows),
    )
    for marker, key in (
        ("Submitted area (µm²)", "raw"),
        ("Submitted area after the filter (µm²)", "filtered"),
    ):
        cells = table(guide, "Design", marker)
        assert len(cells) == len(rows), key
        for shown, row in zip(cells, rows, strict=True):
            assert shown == comparison_cells(row, key), (key, row["macro"])
    artifacts = table(
        guide, "Design", "Stage", "Artifact", "SHA-256", "`commit_id.json` SHA-256"
    )
    measured = [row for row in rows if "authors" in row]
    assert len(artifacts) == len(measured)
    for cells, row in zip(artifacts, measured, strict=True):
        artifact = row["authors"]["artifact"]
        assert cells[0] == f"`{row['macro']}`"
        assert cells[1:3] == [artifact["stage"], f"`{artifact['path']}`"]
        assert cells[3:] == [
            f"`{artifact['sha256']}`",
            f"`{row['authors']['flow']['commit_id']['sha256']}`",
        ]
    source = authors["source"]
    assert source["commit"] in guide
    assert source["repository"] in guide
    assert source["license"]["sha256"] in guide and source["license"]["spdx"] in guide
    for pattern in authors["comparability_filter"]["excluded_patterns"]:
        assert f"`{pattern}`" in guide, pattern
    for row in measured:
        flow = row["authors"]["flow"]
        for pin in (flow["openlane_version"], flow["pdk_version"]):
            assert pin in guide, pin
    for row in rows:
        if "difference" not in row:
            assert row["exclusion"] in guide and row["exclusion_reason"] in guide


def test_guide_states_the_published_pins():
    guide = GUIDE.read_text()
    baseline = load(BASELINE)
    assert baseline["pins"] == load(RESULTS)["pins"]
    for pin in (*leaves(baseline["pins"]), *leaves(load(RESULTS)["optimization"])):
        value = pin.removeprefix("sha256:")
        assert value in guide, pin
        if HEX_SUFFIX.search(value):
            escaped = re.escape(value)
            assert re.search(rf"(?<![0-9a-f]){escaped}(?![0-9a-f])", guide), pin
            assert not re.search(rf"{escaped}[0-9a-f]", guide), pin


def test_guide_headline_and_counts_match_the_published_results():
    results = load(RESULTS)
    assert headline(results) in GUIDE.read_text()
    proven = [row for row in results["designs"] if "optimized_count" in row]
    assert (results["reported"], results["excluded"]) == (
        len(proven),
        len(results["designs"]) - len(proven),
    )
    rows = table(GUIDE.read_text(), "Design", "Baseline area (µm²)", "Verdict")
    assert len(rows) == len(results["designs"])
    for cells, row in zip(rows, results["designs"], strict=True):
        (
            macro,
            baseline_area,
            optimized_area,
            area_delta,
            baseline,
            optimized,
            delta,
            verdict,
        ) = cells
        assert baseline_area == f"{row['baseline_area_um2']:.4f}"
        assert macro == f"`{row['macro']}`"
        assert int(baseline) == row["baseline_count"]
        assert verdict == row["verdict"]
        if "optimized_count" in row:
            assert optimized_area == f"{row['optimized_area_um2']:.4f}"
            assert area_delta == f"{row['area_delta_um2']:+.4f}"
            assert int(optimized) == row["optimized_count"]
            assert int(delta) == row["delta"] and delta.startswith("+")
        else:
            assert [optimized_area, area_delta, optimized, delta] == ["–"] * 4
            assert row["exclusion_reason"]


def test_guide_gives_the_commands_that_regenerate_the_published_files():
    guide = GUIDE.read_text()
    for command in (
        "scripts/tt_corpus_fetch.py --shuttle tt06 --pdk sky130A",
        "scripts/tt_corpus_baseline.py --output",
        "scripts/tt_corpus_authors.py --shuttle-repo TinyTapeout/tinytapeout-06",
        "scripts/tt_corpus_optimize.py prepare --work-dir",
        "scripts/tt_corpus_equiv.py --pairs",
        "scripts/tt_corpus_optimize.py report --pairs",
        "scripts/tt_corpus_draw.py --shuttle tt06 --shuttle tt07",
        "scripts/tt_corpus_baseline.py --sample",
    ):
        assert command in guide, command
        assert (ROOT / command.split()[0]).is_file(), command
    assert "cmp /tmp/tt-baseline.json tests/corpus/tt_sky130_baseline.json" in guide
    assert "cmp /tmp/tt-authors.json tests/corpus/tt_sky130_authors.json" in guide
    assert "cmp run/results.json tests/corpus/tt_sky130_optimized.json" in guide
    assert WIDE_CMP in guide
    corpus_readme = (CORPUS / "README.md").read_text()
    assert "docs/guides/tinytapeout-benchmark.md" in corpus_readme
    docs_readme = (ROOT / "docs" / "README.md").read_text()
    assert "tinytapeout-benchmark.md" in docs_readme


def test_gf180_catalogue_attributes_every_measured_slot():
    with (CORPUS / "tt_gf180_slots.tsv").open() as stream:
        catalogue = {
            (row["shuttle"], row["macro"]): row
            for row in csv.DictReader(stream, delimiter="\t")
        }
    section = REPORT.read_text().split("## Per-design results", 1)[1]
    skipped, measured = set(), set()
    for cells in table(section, "Shuttle", "Design"):
        key = (cells[0], cells[1].strip("`"))
        (skipped if cells[2] == "skipped" else measured).add(key)
    assert measured | skipped == set(catalogue)
    assert not measured & skipped
    for key in measured:
        row = catalogue[key]
        assert REPO.fullmatch(row["repo"]), key
        assert HEX40.fullmatch(row["commit"]) and HEX40.fullmatch(
            row["license_blob"]
        ), key
        assert row["spdx"] and row["license_file"], key
    unattributed = {
        key
        for key, row in catalogue.items()
        if not (row["spdx"] and row["license_file"])
    }
    assert unattributed <= skipped
    licenses = Counter(row["spdx"] for row in catalogue.values())
    prose = " ".join(GUIDE.read_text().split())
    summary = (
        f"{licenses['Apache-2.0']} slots are Apache-2.0"
        f" and {licenses['AGPL-3.0']} are AGPL-3.0"
    )
    assert summary in prose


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
