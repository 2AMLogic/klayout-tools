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
from decimal import Decimal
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
RECIPES = "tt_sky130_recipes.json"
MANIFEST = "synth_recipes/manifest.json"
ATTRIBUTION = "tt06_sky130_attribution.json"
WIDE_SAMPLE = "tt_sky130_wide_sample.json"
WIDE_BASELINE = "tt_sky130_wide_baseline.json"
PUBLISHED = (
    SAMPLE,
    ATTRIBUTION,
    BASELINE,
    RESULTS,
    AUTHORS,
    RECIPES,
    MANIFEST,
    "tt_gf180_slots.tsv",
    "tt_gf0p2_drc_sample.json",
    WIDE_SAMPLE,
    WIDE_BASELINE,
)
WIDE_CMP = "cmp /tmp/tt-wide-baseline.json tests/corpus/tt_sky130_wide_baseline.json"
COUNTS = ("proven", "excluded")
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


def test_published_results_are_written_in_the_order_report_emits():
    """``cmp run/results.json`` is byte-exact, so key order is part of the file.

    ``prepare`` returns the manifest keys and ``report`` appends its counts, so a
    results file in any other order cannot be what the documented sequence writes.
    """
    text = (CORPUS / RESULTS).read_text()
    data = json.loads(text)
    assert list(data) == [
        "schema_version",
        "shuttle",
        "pins",
        "optimization",
        "total",
        "designs",
        "reported",
        "excluded",
        "timing_reported",
        "timing_excluded",
    ]
    assert text == json.dumps(data, indent=2) + "\n"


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


def assert_guide_states(pin: str) -> None:
    guide = GUIDE.read_text()
    value = pin.removeprefix("sha256:")
    assert value in guide, pin
    if HEX_SUFFIX.search(value):
        escaped = re.escape(value)
        assert re.search(rf"(?<![0-9a-f]){escaped}(?![0-9a-f])", guide), pin
        assert not re.search(rf"{escaped}[0-9a-f]", guide), pin


def test_guide_states_the_published_pins():
    baseline = load(BASELINE)
    recipes = load(RECIPES)
    assert baseline["pins"] == load(RESULTS)["pins"] == recipes["pins"]
    blocks = [*leaves(load(RESULTS)["optimization"])]
    for recipe in recipes["recipes"]:
        blocks.extend(leaves({k: v for k, v in recipe.items() if k not in COUNTS}))
    for pin in (*leaves(baseline["pins"]), *blocks):
        assert_guide_states(pin)


def slack_cell(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "–"
    return f"{value:+.4f}" if signed else f"{value:.4f}"


def test_guide_headline_and_counts_match_the_published_results():
    results = load(RESULTS)
    assert headline(results) in GUIDE.read_text()
    proven = [row for row in results["designs"] if "optimized_count" in row]
    assert (results["reported"], results["excluded"]) == (
        len(proven),
        len(results["designs"]) - len(proven),
    )
    timed = [row for row in results["designs"] if "optimized_worst_slack_ns" in row]
    assert (results["timing_reported"], results["timing_excluded"]) == (
        len(timed),
        len(results["designs"]) - len(timed),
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
            baseline_slack,
            optimized_slack,
            slack_delta,
            verdict,
        ) = cells
        assert baseline_area == f"{row['baseline_area_um2']:.4f}"
        assert macro == f"`{row['macro']}`"
        assert int(baseline) == row["baseline_count"]
        assert verdict == row["verdict"]
        assert baseline_slack == slack_cell(row.get("baseline_worst_slack_ns"))
        if "optimized_count" in row:
            assert optimized_area == f"{row['optimized_area_um2']:.4f}"
            assert area_delta == f"{row['area_delta_um2']:+.4f}"
            assert int(optimized) == row["optimized_count"]
            assert int(delta) == row["delta"] and delta.startswith("+")
        else:
            assert [optimized_area, area_delta, optimized, delta] == ["–"] * 4
            assert row["exclusion_reason"]
        if "optimized_worst_slack_ns" in row:
            assert optimized_slack == slack_cell(row["optimized_worst_slack_ns"])
            assert slack_delta == slack_cell(row["slack_delta_ns"], signed=True)
        else:
            assert [optimized_slack, slack_delta] == ["–"] * 2
            assert row["timing_exclusion_reason"]
    assert (
        f"Three rows report candidate slack (`timing_reported` {len(timed)}, "
        f"`timing_excluded` {len(results['designs']) - len(timed)})."
    ) in GUIDE.read_text()


def test_published_timing_rows_join_the_indexed_clock_to_a_named_exclusion():
    """Every measured row carries a slack or names why not; candidate slack is gated."""
    sample = {row["macro"]: row for row in load(SAMPLE)["projects"]}
    snapshot, results = load(BASELINE), load(RESULTS)
    assert results["pins"]["openroad"] == snapshot["pins"]["openroad"]
    baseline = {row["macro"]: row for row in snapshot["designs"]}
    for row in snapshot["designs"]:
        assert row["clock_hz"] == sample[row["macro"]]["clock_hz"]
        if "instance_count" not in row:
            assert "timing_exclusion_reason" not in row
            continue
        assert ("worst_slack_ns" in row) != ("timing_exclusion_reason" in row)
        if not row["clock_hz"]:
            assert row["timing_exclusion_reason"] == "no positive indexed clock_hz"
    assert snapshot["timing_measured"] == sum(
        "worst_slack_ns" in row for row in snapshot["designs"]
    )
    assert (
        snapshot["timing_excluded"]
        == snapshot["measured"] - snapshot["timing_measured"]
    )
    for row in results["designs"]:
        assert row["clock_hz"] == sample[row["macro"]]["clock_hz"]
        if "top" not in row:
            assert row["exclusion_reason"]
            assert (
                not {"baseline_worst_slack_ns", "timing_exclusion_reason"} & row.keys()
            )
            continue
        if "baseline_worst_slack_ns" in row:
            assert (
                row["baseline_worst_slack_ns"]
                == baseline[row["macro"]]["worst_slack_ns"]
            )
        if "optimized_worst_slack_ns" in row:
            assert row["verdict"] == "equivalent"
            assert row["slack_delta_ns"] == float(
                Decimal(str(row["optimized_worst_slack_ns"]))
                - Decimal(str(row["baseline_worst_slack_ns"]))
            )
            assert "timing_exclusion_reason" not in row
        else:
            assert row["timing_exclusion_reason"]


def test_guide_gives_the_commands_that_regenerate_the_published_files():
    guide = GUIDE.read_text()
    for command in (
        "scripts/tt_corpus_fetch.py --shuttle tt06 --pdk sky130A",
        "scripts/tt_corpus_baseline.py --output",
        "scripts/tt_corpus_authors.py --shuttle-repo TinyTapeout/tinytapeout-06",
        "scripts/tt_corpus_optimize.py prepare --work-dir",
        "scripts/tt_corpus_optimize.py prepare --all-recipes --work-dir",
        "scripts/tt_corpus_equiv.py --pairs",
        "scripts/tt_corpus_optimize.py report --pairs",
        "scripts/tt_corpus_draw.py --shuttle tt06 --shuttle tt07",
        "scripts/tt_corpus_baseline.py --sample",
        "scripts/tt_corpus_optimize.py report --recipe-results",
    ):
        assert command in guide, command
        assert (ROOT / command.split()[0]).is_file(), command
    assert "cmp /tmp/tt-baseline.json tests/corpus/tt_sky130_baseline.json" in guide
    assert "cmp /tmp/tt-authors.json tests/corpus/tt_sky130_authors.json" in guide
    assert "cmp run/results.json tests/corpus/tt_sky130_optimized.json" in guide
    assert WIDE_CMP in guide
    assert "cmp sweep/recipes.json tests/corpus/tt_sky130_recipes.json" in guide
    corpus_readme = (CORPUS / "README.md").read_text()
    assert "docs/guides/tinytapeout-benchmark.md" in corpus_readme
    assert "tt_sky130_recipes.json" in corpus_readme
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
