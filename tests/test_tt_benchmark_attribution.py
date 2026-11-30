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
RECIPES = "tt_sky130_recipes.json"
MANIFEST = "synth_recipes/manifest.json"
ATTRIBUTION = "tt06_sky130_attribution.json"
PUBLISHED = (
    SAMPLE,
    ATTRIBUTION,
    BASELINE,
    RESULTS,
    RECIPES,
    MANIFEST,
    "tt_gf180_slots.tsv",
    "tt_gf0p2_drc_sample.json",
)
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
    ):
        published = load(name)[key]
        assert [row["macro"] for row in published] == macros, name
        for row in published:
            assert (credit[row["macro"]]["repo"], credit[row["macro"]]["commit"]) == (
                row["repo"],
                row["commit"],
            ), (name, row["macro"])
    for name in (BASELINE, RESULTS):
        assert all(row["license"]["spdx"] for row in load(name)["designs"]), name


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
        "scripts/tt_corpus_optimize.py prepare --work-dir",
        "scripts/tt_corpus_optimize.py prepare --all-recipes --work-dir",
        "scripts/tt_corpus_equiv.py --pairs",
        "scripts/tt_corpus_optimize.py report --pairs",
        "scripts/tt_corpus_optimize.py report --recipe-results",
    ):
        assert command in guide, command
        assert (ROOT / command.split()[0]).is_file(), command
    assert "cmp /tmp/tt-baseline.json tests/corpus/tt_sky130_baseline.json" in guide
    assert "cmp run/results.json tests/corpus/tt_sky130_optimized.json" in guide
    assert "cmp sweep/recipes.json tests/corpus/tt_sky130_recipes.json" in guide
    corpus_readme = (CORPUS / "README.md").read_text()
    assert "docs/guides/tinytapeout-benchmark.md" in corpus_readme
    assert "tt_sky130_recipes.json" in corpus_readme
    docs_readme = (ROOT / "docs" / "README.md").read_text()
    assert "tinytapeout-benchmark.md" in docs_readme


def recorded() -> list[dict]:
    return json.loads((CORPUS / MANIFEST).read_text())["recipes"]


def test_recipe_file_lists_the_recorded_recipes_and_keeps_the_single_recipe_results():
    recipes = load(RECIPES)
    results = load(RESULTS)
    assert recipes["shuttle"] == load(BASELINE)["shuttle"] == results["shuttle"]
    names = [recipe["name"] for recipe in recipes["recipes"]]
    assert names == [entry["name"] for entry in recorded()]
    for recipe, entry in zip(recipes["recipes"], recorded(), strict=True):
        script = entry["script"]
        block = {
            "name": entry["name"],
            "request_difference": {"synthesis": {"abc_script": script}}
            if script
            else {},
            "abc_script": {"path": script, "sha256": entry["sha256"]}
            if script
            else None,
        }
        assert {k: v for k, v in recipe.items() if k not in COUNTS} == block
    first = recipes["recipes"][0]
    assert first["name"] == results["optimization"]["name"]
    assert {k: v for k, v in first.items() if k not in COUNTS} == results[
        "optimization"
    ]
    assert (first["proven"], first["excluded"]) == (
        results["reported"],
        results["excluded"],
    )
    assert recipes["total"] == results["total"]
    assert [d["macro"] for d in recipes["designs"]] == [
        r["macro"] for r in results["designs"]
    ]
    for design, row in zip(recipes["designs"], results["designs"], strict=True):
        assert list(design["recipes"]) == names
        entry = design["recipes"][first["name"]]
        assert design["baseline_sha256"] == row["baseline_sha256"]
        if "optimized_count" in row:
            assert entry == {
                "verdict": "equivalent",
                "candidate_sha256": row["candidate_sha256"],
                "count": row["optimized_count"],
                "area_um2": row["optimized_area_um2"],
            }
            assert design["baseline_area_um2"] == row["baseline_area_um2"]
        else:
            assert entry["verdict"] == row["verdict"]
            assert entry["exclusion_reason"] == row["exclusion_reason"]
            assert entry["candidate_sha256"] == row["candidate_sha256"]


def test_recipe_file_winners_are_the_smallest_proven_area():
    recipes = load(RECIPES)
    names = [recipe["name"] for recipe in recipes["recipes"]]
    default = next(
        recipe["name"] for recipe in recipes["recipes"] if recipe["abc_script"] is None
    )
    sole, tied = Counter(), Counter()
    smaller = 0
    for design in recipes["designs"]:
        entries = design["recipes"]
        excluded = [n for n, e in entries.items() if e["verdict"] != "equivalent"]
        assert all(
            entries[n]["exclusion_reason"] and "area_um2" not in entries[n]
            for n in excluded
        )
        if "baseline_area_um2" not in design:
            assert design["winner"] == [] and len(excluded) == len(names)
            continue
        areas = {default: design["baseline_area_um2"]}
        areas.update(
            (n, e["area_um2"])
            for n, e in entries.items()
            if e["verdict"] == "equivalent"
        )
        best = min(areas.values())
        assert design["winner"] == [n for n in names if areas.get(n) == best]
        assert design["winner_area_um2"] == best
        tied.update(design["winner"])
        if len(design["winner"]) == 1:
            sole[design["winner"][0]] += 1
        smaller += best < areas[default]
    winners = recipes["winners"]
    assert winners["sole"] == {n: sole[n] for n in names}
    assert winners["including_ties"] == {n: tied[n] for n in names}
    assert winners["decided"] == sum(bool(d["winner"]) for d in recipes["designs"])
    assert winners["tied"] == sum(len(d["winner"]) > 1 for d in recipes["designs"])
    assert winners["smaller_than_default"] == smaller
    for recipe in recipes["recipes"]:
        entries = [d["recipes"][recipe["name"]] for d in recipes["designs"]]
        proven = sum(e["verdict"] == "equivalent" for e in entries)
        assert (recipe["proven"], recipe["excluded"]) == (
            proven,
            len(entries) - proven,
        )


def test_guide_recipe_table_matches_the_recorded_recipes():
    rows = table(GUIDE.read_text(), "Recipe", "ABC commands", "SHA-256")
    manifest = recorded()
    assert len(rows) == len(manifest)
    for (name, script_name, commands, digest), entry in zip(
        rows, manifest, strict=True
    ):
        assert name == f"`{entry['name']}`"
        if entry["script"] is None:
            assert (script_name, commands, digest) == ("–", "–", "–")
            continue
        script = CORPUS / Path(MANIFEST).parent / entry["script"]
        assert script_name == f"`{entry['script']}`"
        assert commands == "`" + "; ".join(script.read_text().splitlines()) + "`"
        assert digest == f"`{entry['sha256']}`"
        assert sha256(script) == entry["sha256"]


def test_guide_recipe_sweep_tables_match_the_published_recipes_file():
    guide = GUIDE.read_text()
    recipes = load(RECIPES)
    names = [recipe["name"] for recipe in recipes["recipes"]]
    winners = recipes["winners"]
    counts = table(
        guide, "Recipe", "Proven", "Excluded", "Sole winner", "Winner incl. ties"
    )
    assert [cells[0] for cells in counts] == [f"`{n}`" for n in names]
    for cells, recipe in zip(counts, recipes["recipes"], strict=True):
        _, proven, excluded, sole, tied = cells
        assert (int(proven), int(excluded)) == (recipe["proven"], recipe["excluded"])
        assert (int(sole), int(tied)) == (
            winners["sole"][recipe["name"]],
            winners["including_ties"][recipe["name"]],
        )
    rows = table(guide, "Design", "Default area (µm²)", "Winning recipe(s)")
    assert len(rows) == len(recipes["designs"])
    for cells, design in zip(rows, recipes["designs"], strict=True):
        macro, default_area = cells[:2]
        verdicts, winners_of, area, change = (
            cells[2 : 2 + len(names)],
            cells[-3],
            cells[-2],
            cells[-1],
        )
        assert macro == f"`{design['macro']}`"
        assert default_area == f"{design['baseline_area_um2']:.4f}"
        for text, name in zip(verdicts, names, strict=True):
            entry = design["recipes"][name]
            expected = (
                f"{entry['area_um2']:.4f}"
                if entry["verdict"] == "equivalent"
                else entry["verdict"]
            )
            assert text == expected, (design["macro"], name)
        assert winners_of == ", ".join(f"`{n}`" for n in design["winner"])
        assert area == f"{design['winner_area_um2']:.4f}"
        assert change == f"{design['area_delta_um2']:+.4f}"
    assert (
        f"{winners['decided']} designs decided, {winners['tied']} tied, "
        f"{winners['smaller_than_default']} with a proven mapping smaller than "
        "the default"
    ) in guide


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
