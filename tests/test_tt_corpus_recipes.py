"""The recorded ABC recipe manifest and per-recipe prepare for the tt06 sweep."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from test_tt_corpus_baseline import LICENSE, PROJECTS, cache_project

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "corpus"


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_optimize

    return tt_corpus_optimize


@pytest.fixture
def recipes(sweep):
    return sweep.load_recipes()


def by_name(recipes):
    return {recipe.name: recipe for recipe in recipes}


def test_recipe_one_is_the_published_single_recipe_configuration(recipes):
    published = json.loads((CORPUS / "tt_sky130_optimized.json").read_text())
    assert [recipe.name for recipe in recipes] == [
        "abc-area-map",
        "default",
        "rewrite-area",
        "delay-recovery",
    ]
    assert recipes[0].block() == published["optimization"]
    assert [r.name for r in recipes if r.script is None] == ["default"]
    for recipe in recipes:
        if recipe.script is None:
            assert (recipe.request_difference, recipe.abc_script) == ({}, None)
            continue
        contents = (CORPUS / "synth_recipes" / recipe.script).read_bytes()
        assert recipe.contents == contents
        assert recipe.sha256 == hashlib.sha256(contents).hexdigest()
        assert recipe.request_difference == {"synthesis": {"abc_script": recipe.script}}
        assert recipe.abc_script == {"path": recipe.script, "sha256": recipe.sha256}


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("digest", "SHA-256"),
        ("digest_without_script", "digest but no script"),
        ("folder", "beside the manifest"),
        ("two_defaults", "exactly one recipe"),
        ("duplicate", "unique"),
        ("missing_default", "exactly one recipe"),
        ("schema", "schema_version 1"),
    ],
)
def test_manifest_drift_is_refused(sweep, tmp_path, mutation, message):
    (tmp_path / "area.abc").write_text("strash\nmap -a\n")
    digest = hashlib.sha256((tmp_path / "area.abc").read_bytes()).hexdigest()
    entries = [
        {"name": "area", "script": "area.abc", "sha256": digest},
        {"name": "default", "script": None, "sha256": None},
    ]
    schema = 1
    if mutation == "digest":
        entries[0]["sha256"] = "0" * 64
    elif mutation == "digest_without_script":
        entries[1]["sha256"] = digest
    elif mutation == "folder":
        entries[0]["script"] = "sub/area.abc"
    elif mutation == "two_defaults":
        entries.append({"name": "plain", "script": None, "sha256": None})
    elif mutation == "duplicate":
        entries[1]["name"] = "area"
    elif mutation == "missing_default":
        entries.pop()
    else:
        schema = 2
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": schema, "recipes": entries}))
    with pytest.raises(ValueError, match=message):
        sweep.load_recipes(manifest)


def test_prepare_maps_the_named_recipe_and_names_it_in_pairs(
    sweep, tmp_path, monkeypatch, recipes
):
    project = PROJECTS[0]
    manifest = json.loads(cache_project(tmp_path, project).read_text())
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(
        json.dumps(
            {
                "shuttle": "tt06",
                "pins": {"version": "pinned"},
                "total": 1,
                "designs": [
                    {
                        **project,
                        "source_sha256": manifest["artifacts"]["sources"]["sha256"],
                        "license": LICENSE,
                        "instance_count": 100,
                    }
                ],
            }
        )
    )
    seen = {}

    def synthesize(work, top):
        request = json.loads((work / "request.json").read_text())
        mapping = request.get("synthesis")
        seen[work.name] = mapping
        report = {
            "run_id": "run1",
            "instance_count": 100,
            "area_um2": 15.5,
            "pins": {"version": "pinned"},
        }
        if mapping is not None:
            script = work / mapping["abc_script"]
            report["synthesis"] = {
                "abc_script": {
                    "path": mapping["abc_script"],
                    "sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
                }
            }
        out = work / ".klt/synthesize/run1"
        out.mkdir(parents=True)
        netlist = out / f"{top}_synth.v"
        netlist.write_text(f"// {top} {mapping}")
        report["netlist_sha256"] = hashlib.sha256(netlist.read_bytes()).hexdigest()
        return report

    monkeypatch.setattr(sweep.baseline, "synthesize", synthesize)
    monkeypatch.setattr(sweep.baseline, "report_pins", lambda r: r["pins"])

    def prepare(label, *options):
        work_dir = tmp_path / label
        assert (
            sweep.main(
                [
                    "prepare",
                    "--baseline",
                    str(snapshot),
                    "--cache-dir",
                    str(tmp_path),
                    "--work-dir",
                    str(work_dir),
                    *options,
                ]
            )
            == 0
        )
        return json.loads((work_dir / "pairs.json").read_text())

    pairs = prepare("first")
    assert pairs["optimization"] == recipes[0].block()
    assert seen == {"baseline": None, "candidate": {"abc_script": "area.abc"}}

    seen.clear()
    pairs = prepare("rewrite", "--recipe", "rewrite-area")
    recipe = by_name(recipes)["rewrite-area"]
    assert pairs["optimization"] == recipe.block()
    candidate = tmp_path / "rewrite" / project["macro"] / "candidate"
    assert (candidate / recipe.script).read_bytes() == recipe.contents
    assert seen == {"baseline": None, "candidate": {"abc_script": "rewrite-area.abc"}}

    seen.clear()
    pairs = prepare("default", "--recipe", "default")
    assert pairs["optimization"] == by_name(recipes)["default"].block()
    candidate = tmp_path / "default" / project["macro"] / "candidate"
    assert sorted(p.name for p in candidate.iterdir()) == [
        ".klt",
        "report.json",
        "request.json",
        "src",
    ]
    assert seen == {"baseline": None, "candidate": None}

    seen.clear()
    work_dir = tmp_path / "all"
    assert (
        sweep.main(
            [
                "prepare",
                "--baseline",
                str(snapshot),
                "--cache-dir",
                str(tmp_path),
                "--work-dir",
                str(work_dir),
                "--all-recipes",
            ]
        )
        == 0
    )
    assert not (work_dir / "pairs.json").exists()
    assert sorted(p.name for p in work_dir.iterdir()) == sorted(r.name for r in recipes)
    for recipe in recipes:
        pairs = json.loads((work_dir / recipe.name / "pairs.json").read_text())
        assert pairs["optimization"] == recipe.block()
    assert seen == {
        "baseline": None,
        "candidate": {"abc_script": "delay-recovery.abc"},
    }
    for options in (
        [],
        ["--recipe", "nope"],
        ["--all-recipes"],
        ["--recipe", "default", "--all-recipes"],
    ):
        with pytest.raises(SystemExit) as exited:
            sweep.main(
                [
                    "prepare",
                    "--baseline",
                    str(snapshot),
                    "--cache-dir",
                    str(tmp_path),
                    "--work-dir",
                    str(work_dir),
                    *options,
                ]
            )
        assert exited.value.code == 2
