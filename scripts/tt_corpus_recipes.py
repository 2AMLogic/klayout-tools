#!/usr/bin/env python3
"""Recorded ABC mapping recipes and the per-design winner by mapped area.

tests/corpus/synth_recipes/manifest.json names every recipe the harness
sweeps: the default flow, which carries no synthesis.abc_script, and one
script file per recorded recipe with its SHA-256. tt_corpus_optimize.py
prepare maps a sample with one recipe or with all of them; tt_corpus_equiv.py
and the single-recipe report gate each recipe directory exactly as they gate
recipe one. Their results then compose:

    python scripts/tt_corpus_optimize.py report --recipe-results \
        run/*/results.json --output recipes.json

reads one single-recipe results.json per recorded recipe and names, for every
design, the recipe with the smallest proven mapped area. A completed baseline
mapping supplies the default flow's area. Other recipes compete with an
equivalent verdict, and every recipe tied at the smallest area is named.
A design with no completed baseline mapping has no winner.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

MANIFEST = (
    Path(__file__).resolve().parents[1] / "tests/corpus/synth_recipes/manifest.json"
)
SHARED = ("schema_version", "shuttle", "pins")
IDENTITY = ("repo", "commit", "license", "source_sha256")
BASELINE = ("top", "baseline_count", "baseline_area_um2", "baseline_sha256")


@dataclass(frozen=True)
class Recipe:
    name: str
    script: str | None
    sha256: str | None
    contents: bytes | None

    @property
    def request_difference(self) -> dict:
        return {"synthesis": {"abc_script": self.script}} if self.script else {}

    @property
    def abc_script(self) -> dict | None:
        return {"path": self.script, "sha256": self.sha256} if self.script else None

    def block(self) -> dict:
        return {
            "name": self.name,
            "request_difference": self.request_difference,
            "abc_script": self.abc_script,
        }


def load_recipe(path: Path, entry: dict) -> Recipe:
    name, script, digest = (entry.get(key) for key in ("name", "script", "sha256"))
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError(f"{path}: invalid recipe name {name!r}")
    if script is None:
        if digest is not None:
            raise ValueError(f"{path}: recipe {name} has a digest but no script")
        return Recipe(name, None, None, None)
    if not isinstance(script, str) or Path(script).name != script:
        raise ValueError(
            f"{path}: recipe {name} must name a script beside the manifest"
        )
    contents = (path.parent / script).read_bytes()
    if digest != hashlib.sha256(contents).hexdigest():
        raise ValueError(f"{path}: recipe {name} differs from the SHA-256 of {script}")
    return Recipe(name, script, digest, contents)


def load_recipes(path: Path = MANIFEST) -> list[Recipe]:
    manifest = json.loads(path.read_text())
    entries = manifest.get("recipes") if isinstance(manifest, dict) else None
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or not isinstance(entries, list)
    ):
        raise ValueError(f"{path}: expected schema_version 1 and a recipes list")
    recipes = [load_recipe(path, entry) for entry in entries]
    plain = [recipe.name for recipe in recipes if recipe.script is None]
    names = [recipe.name for recipe in recipes]
    if not recipes or len(plain) != 1 or len(set(names)) != len(names):
        raise ValueError(
            f"{path}: recipe names must be unique and exactly one recipe must "
            "carry no script"
        )
    return recipes


def load_reports(paths: list[Path], recipes: list[Recipe]) -> list[tuple[Recipe, dict]]:
    """One single-recipe result per recorded recipe, in manifest order."""
    by_name = {recipe.name: recipe for recipe in recipes}
    loaded: dict[str, tuple[Path, dict]] = {}
    for path in paths:
        data = json.loads(path.read_text())
        block = data.get("optimization") if isinstance(data, dict) else None
        recipe = by_name.get(block.get("name")) if isinstance(block, dict) else None
        if recipe is None:
            raise ValueError(f"{path}: not the result of a recorded recipe")
        if block != recipe.block():
            raise ValueError(
                f"{path}: optimization block differs from recipe {recipe.name}"
            )
        if recipe.name in loaded:
            raise ValueError(
                f"two result files for recipe {recipe.name}: "
                f"{loaded[recipe.name][0]} and {path}"
            )
        loaded[recipe.name] = (path, data)
    missing = [recipe.name for recipe in recipes if recipe.name not in loaded]
    if missing:
        raise ValueError("no result file for recipe " + ", ".join(missing))
    return [(recipe, loaded[recipe.name][1]) for recipe in recipes]


def candidate(result: dict) -> dict:
    """A recipe's entry for one design: its verdict, and its area only if proven."""
    if result.get("verdict") == "equivalent" and "optimized_area_um2" in result:
        return {
            "verdict": "equivalent",
            "candidate_sha256": result["candidate_sha256"],
            "count": result["optimized_count"],
            "area_um2": result["optimized_area_um2"],
        }
    if "exclusion_reason" not in result:
        raise ValueError(
            f"{result.get('macro')}: neither a proven result nor an exclusion"
        )
    entry = {
        "verdict": result.get("verdict"),
        "exclusion_reason": result["exclusion_reason"],
    }
    if "candidate_sha256" in result:
        entry["candidate_sha256"] = result["candidate_sha256"]
    return entry


def agree(macro: str, key: str, rows: list[dict]) -> object:
    values = [row.get(key) for row in rows]
    if any(value != values[0] for value in values):
        raise ValueError(f"result files disagree on {key} for {macro}")
    return values[0]


def winning(design: dict, results: list[tuple[Recipe, dict]], default: Recipe) -> dict:
    """The smallest area among the default flow and the proven recipes."""
    areas = {default.name: design["baseline_area_um2"]}
    for recipe, _ in results:
        entry = design["recipes"][recipe.name]
        if recipe.name != default.name and entry["verdict"] == "equivalent":
            areas[recipe.name] = entry["area_um2"]
    control = design["recipes"][default.name]
    if (
        control["verdict"] == "equivalent"
        and control["area_um2"] != areas[default.name]
    ):
        raise ValueError(
            f"default recipe measured a different area than the baseline for "
            f"{design['macro']}"
        )
    best = min(areas.values())
    return {
        "winner": [
            recipe.name for recipe, _ in results if areas.get(recipe.name) == best
        ],
        "winner_area_um2": best,
        "area_delta_um2": float(Decimal(str(best)) - Decimal(str(areas[default.name]))),
    }


def design_row(macro: str, results: list[tuple[Recipe, dict]], default: Recipe) -> dict:
    rows = [row for _, row in results]
    design = {"macro": macro}
    design.update((key, agree(macro, key, rows)) for key in IDENTITY)
    design["recipes"] = {recipe.name: candidate(row) for recipe, row in results}
    design["winner"] = []
    # prepare copies the pinned count and area before attempting synthesis.
    measured = [
        row for row in rows if all(row.get(key) is not None for key in BASELINE)
    ]
    if measured:
        design.update((key, agree(macro, key, measured)) for key in BASELINE)
        design.update(winning(design, results, default))
    return design


def summary(recipe: Recipe, designs: list[dict]) -> dict:
    entries = [design["recipes"][recipe.name] for design in designs]
    proven = sum(entry["verdict"] == "equivalent" for entry in entries)
    return {**recipe.block(), "proven": proven, "excluded": len(entries) - proven}


def distribution(designs: list[dict], recipes: list[Recipe]) -> dict:
    sole, tied = Counter(), Counter()
    for design in designs:
        tied.update(design["winner"])
        if len(design["winner"]) == 1:
            sole[design["winner"][0]] += 1
    return {
        "sole": {recipe.name: sole[recipe.name] for recipe in recipes},
        "including_ties": {recipe.name: tied[recipe.name] for recipe in recipes},
        "decided": sum(bool(design["winner"]) for design in designs),
        "tied": sum(len(design["winner"]) > 1 for design in designs),
        "smaller_than_default": sum(
            bool(design["winner"]) and design["area_delta_um2"] < 0
            for design in designs
        ),
    }


def recipe_report(paths: list[Path], recipes: list[Recipe] | None = None) -> dict:
    recipes = recipes or load_recipes()
    reports = load_reports(paths, recipes)
    shared = {key: reports[0][1].get(key) for key in SHARED}
    for recipe, data in reports[1:]:
        if {key: data.get(key) for key in SHARED} != shared:
            raise ValueError(
                f"results for recipe {recipe.name} were not measured under the "
                "same schema, shuttle and pins"
            )
    listed = [[row["macro"] for row in data["designs"]] for _, data in reports]
    if any(macros != listed[0] for macros in listed[1:]):
        raise ValueError("result files do not list the same designs in the same order")
    default = next(recipe for recipe, _ in reports if recipe.script is None)
    designs = [
        design_row(
            macro,
            [(recipe, data["designs"][i]) for recipe, data in reports],
            default,
        )
        for i, macro in enumerate(listed[0])
    ]
    return {
        **shared,
        "recipes": [summary(recipe, designs) for recipe, _ in reports],
        "winners": distribution(designs, [recipe for recipe, _ in reports]),
        "total": len(designs),
        "designs": designs,
    }
