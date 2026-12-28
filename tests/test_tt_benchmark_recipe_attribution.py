"""Drift checks for the published Tiny Tapeout ABC recipe sweep."""

import json
from collections import Counter
from pathlib import Path

from test_tt_benchmark_attribution import (
    BASELINE,
    CORPUS,
    COUNTS,
    GUIDE,
    MANIFEST,
    RECIPES,
    RESULTS,
    load,
    sha256,
    table,
)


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
