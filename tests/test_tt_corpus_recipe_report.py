"""The per-design winner report over one gated result per recorded recipe."""

from __future__ import annotations

import hashlib
import json

import pytest

from test_tt_corpus_baseline import DECK
from test_tt_corpus_recipes import CORPUS, ROOT

PROVEN = {}


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_optimize

    return tt_corpus_optimize


@pytest.fixture
def recipes(sweep):
    return sweep.load_recipes()


TIMED_OUT = {"verdict": "unestablished", "reason": "proof timed out"}
CONTROL = {"areas": {"candidate": 15.51, "count": 100}}
UPSTREAM = "source unavailable"
ABC_FAILED = "klt synthesize exit 1: ABC mapping failed"
PLAN = {
    "abc-area-map": {
        "sole": PROVEN,
        "tie": PROVEN,
        "kept": TIMED_OUT,
        "abc_failed": ABC_FAILED,
        "ingest": UPSTREAM,
    },
    "default": {
        "sole": CONTROL,
        "tie": CONTROL,
        "kept": CONTROL,
        "abc_failed": CONTROL,
        "ingest": UPSTREAM,
    },
    "rewrite-area": {
        "sole": {"areas": {"candidate": 12.0}},
        "tie": PROVEN,
        "kept": TIMED_OUT,
        "abc_failed": {"areas": {"candidate": 12.0}},
        "ingest": UPSTREAM,
    },
    "delay-recovery": {
        "sole": {"areas": {"candidate": 13.0}},
        "tie": {"areas": {"candidate": 13.0}},
        "kept": {"verdict": "not-equivalent", "reason": "output mismatch"},
        "abc_failed": TIMED_OUT,
        "ingest": UPSTREAM,
    },
}


def design(directory, macro, baseline=15.51, candidate=11.12, count=92):
    """One mapped pair; netlists and reports sit beside this recipe's pairs.json."""
    row = {
        "macro": macro,
        "commit": "a" * 40,
        "baseline_count": 100,
        "candidate_count": count,
        "top": macro,
    }
    for side, area in (("baseline", baseline), ("candidate", candidate)):
        path = directory / f"{macro}-{side}.v"
        path.write_text(f"// {macro}: {side} {area}\n")
        row[f"{side}_netlist"] = path.name
        row[f"{side}_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        evidence = directory / f"{macro}-{side}.json"
        evidence.write_text(
            json.dumps(
                {
                    "instance_count": 100 if side == "baseline" else count,
                    "area_um2": area,
                    "netlist_sha256": row[f"{side}_sha256"],
                }
            )
        )
        row[f"{side}_report"] = evidence.name
    return row


def proof(row, verdict="equivalent", reason=None):
    keys = (
        "macro",
        "commit",
        "top",
        "baseline_sha256",
        "candidate_sha256",
        "baseline_count",
        "candidate_count",
    )
    return {
        **{k: row[k] for k in keys},
        "liberty_sha256": DECK["content_hash"].removeprefix("sha256:"),
        "proof": {
            "status": "equivalent" if verdict == "equivalent" else "inconclusive"
        },
        "verdict": verdict,
        "exclusion_reason": reason,
    }


def recipe_results(sweep, directory, recipe, outcomes, pins=None):
    """Gate one recipe's pairs through the single-recipe report.

    An outcome is a string (the pair's exclusion reason) or a dict with
    optional areas, extra row fields, and a verdict with its reason; a dict
    without a verdict is proven.
    """
    directory.mkdir()
    rows, proofs = [], []
    for macro, outcome in outcomes.items():
        if isinstance(outcome, str):
            rows.append(
                {"macro": macro, "commit": "a" * 40, "exclusion_reason": outcome}
            )
            continue
        row = design(directory, macro, **outcome.get("areas", {}))
        row.update(outcome.get("row", {}))
        rows.append(row)
        proofs.append(
            proof(row, outcome.get("verdict", "equivalent"), outcome.get("reason"))
        )
    pairs = directory / "pairs.json"
    pairs.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shuttle": "tt06",
                "pins": pins or {"deck": DECK},
                "optimization": recipe.block(),
                "total": len(rows),
                "designs": rows,
            }
        )
    )
    verdicts = directory / "verdicts.json"
    verdicts.write_text(json.dumps({"designs": proofs}))
    output = directory / "results.json"
    assert (
        sweep.main(
            [
                "report",
                "--pairs",
                str(pairs),
                "--verdicts",
                str(verdicts),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    return output


def sweep_paths(sweep, tmp_path, recipes, changes=None):
    """A results.json per recipe under PLAN, with ``changes`` applied per recipe."""
    changes = changes or {}
    return [
        recipe_results(
            sweep,
            tmp_path / recipe.name,
            recipe,
            changes.get(recipe.name, PLAN[recipe.name]),
            **changes.get((recipe.name, "pins"), {}),
        )
        for recipe in recipes
    ]


def digest(macro, area):
    return hashlib.sha256(f"// {macro}: candidate {area}\n".encode()).hexdigest()


def test_report_names_the_smallest_proven_area_per_design(sweep, tmp_path, recipes):
    paths = sweep_paths(sweep, tmp_path, recipes)
    output = tmp_path / "recipes.json"
    reports = []
    for ordered in (paths, paths[::-1]):
        assert (
            sweep.main(
                [
                    "report",
                    "--recipe-results",
                    *map(str, ordered),
                    "--output",
                    str(output),
                ]
            )
            == 0
        )
        reports.append(json.loads(output.read_text()))
    assert reports[0] == reports[1]
    report = reports[0]
    assert (
        report["schema_version"],
        report["shuttle"],
        report["pins"],
        report["total"],
    ) == (1, "tt06", {"deck": DECK}, 5)
    assert [(r["name"], r["proven"], r["excluded"]) for r in report["recipes"]] == [
        ("abc-area-map", 2, 3),
        ("default", 4, 1),
        ("rewrite-area", 3, 2),
        ("delay-recovery", 2, 3),
    ]
    for entry, recipe in zip(report["recipes"], recipes, strict=True):
        block = {k: v for k, v in entry.items() if k not in ("proven", "excluded")}
        assert block == recipe.block()
    assert report["winners"] == {
        "sole": {
            "abc-area-map": 1,
            "default": 1,
            "rewrite-area": 1,
            "delay-recovery": 0,
        },
        "including_ties": {
            "abc-area-map": 2,
            "default": 1,
            "rewrite-area": 2,
            "delay-recovery": 0,
        },
        "decided": 4,
        "tied": 1,
        "smaller_than_default": 3,
    }
    order = ["sole", "tie", "kept", "abc_failed", "ingest"]
    assert [d["macro"] for d in report["designs"]] == order
    sole, tie, kept, failed, ingest = report["designs"]
    assert sole["winner"] == ["abc-area-map"]
    assert (sole["winner_area_um2"], sole["area_delta_um2"]) == (11.12, -4.39)
    assert (sole["baseline_area_um2"], sole["baseline_count"]) == (15.51, 100)
    assert sole["recipes"]["default"] == {
        "verdict": "equivalent",
        "candidate_sha256": digest("sole", 15.51),
        "count": 100,
        "area_um2": 15.51,
    }
    assert sole["recipes"]["abc-area-map"] == {
        "verdict": "equivalent",
        "candidate_sha256": digest("sole", 11.12),
        "count": 92,
        "area_um2": 11.12,
    }
    assert [(n, e["verdict"], e["area_um2"]) for n, e in sole["recipes"].items()] == [
        ("abc-area-map", "equivalent", 11.12),
        ("default", "equivalent", 15.51),
        ("rewrite-area", "equivalent", 12.0),
        ("delay-recovery", "equivalent", 13.0),
    ]
    assert tie["winner"] == ["abc-area-map", "rewrite-area"]
    assert (tie["winner_area_um2"], tie["area_delta_um2"]) == (11.12, -4.39)
    assert kept["winner"] == ["default"]
    assert (kept["winner_area_um2"], kept["area_delta_um2"]) == (15.51, 0.0)
    assert kept["recipes"]["abc-area-map"] == {
        "verdict": "unestablished",
        "exclusion_reason": "proof timed out",
        "candidate_sha256": digest("kept", 11.12),
    }
    assert kept["recipes"]["rewrite-area"] == kept["recipes"]["abc-area-map"]
    assert kept["recipes"]["delay-recovery"] == {
        "verdict": "not-equivalent",
        "exclusion_reason": "output mismatch",
        "candidate_sha256": digest("kept", 11.12),
    }
    assert failed["winner"] == ["rewrite-area"]
    assert (failed["winner_area_um2"], failed["area_delta_um2"]) == (12.0, -3.51)
    assert failed["recipes"]["abc-area-map"] == {
        "verdict": "unestablished",
        "exclusion_reason": ABC_FAILED,
    }
    assert failed["recipes"]["delay-recovery"]["verdict"] == "unestablished"
    assert ingest["winner"] == []
    undecidable = {"winner_area_um2", "area_delta_um2", "baseline_area_um2", "top"}
    assert not undecidable & ingest.keys()
    reasons = {
        n: (e["verdict"], e["exclusion_reason"]) for n, e in ingest["recipes"].items()
    }
    assert reasons == {r.name: ("unestablished", UPSTREAM) for r in recipes}


@pytest.fixture
def empty_cache_reports(sweep, tmp_path, recipes):
    work = tmp_path / "sweep"
    sweep.main(
        [
            "prepare",
            "--all-recipes",
            "--cache-dir",
            str(tmp_path / "empty-cache"),
            "--work-dir",
            str(work),
        ]
    )
    reports = {}
    for recipe in recipes:
        directory = work / recipe.name
        report = sweep.results(directory / "pairs.json", None)
        for row in report["designs"]:
            assert "baseline_area_um2" in row and "baseline_sha256" not in row
            assert row["source_sha256"] in row["exclusion_reason"]
        reports[recipe.name] = directory / "results.json"
        sweep.write_json(reports[recipe.name], report)
    return reports


def test_no_winner_when_no_recipe_reproduces_the_baseline(sweep, empty_cache_reports):
    report = sweep.recipe_report(list(empty_cache_reports.values()))
    assert report["winners"]["decided"] == 0
    assert all(
        r["proven"] == 0 and r["excluded"] == report["total"] for r in report["recipes"]
    )
    for row in report["designs"]:
        assert row["winner"] == []
        assert "baseline_area_um2" not in row and "winner_area_um2" not in row
        for entry in row["recipes"].values():
            assert entry["verdict"] == "unestablished"
            assert row["source_sha256"] in entry["exclusion_reason"]


def test_measured_recipe_still_competes_after_other_baselines_fail(
    sweep, empty_cache_reports
):
    measured = CORPUS / "tt_sky130_optimized.json"
    empty_cache_reports["abc-area-map"] = measured
    report = sweep.recipe_report(list(empty_cache_reports.values()))
    for row, proven in zip(
        report["designs"], json.loads(measured.read_text())["designs"], strict=True
    ):
        assert row["baseline_sha256"] == proven["baseline_sha256"]
        assert row["winner"] == ["abc-area-map"]
        assert row["winner_area_um2"] == proven["optimized_area_um2"]
        assert row["source_sha256"] in row["recipes"]["default"]["exclusion_reason"]


@pytest.mark.parametrize(
    ("key", "value"), [("top", "other"), ("baseline_sha256", "0" * 64)]
)
def test_completed_baselines_must_agree(sweep, tmp_path, recipes, key, value):
    paths = sweep_paths(sweep, tmp_path, recipes)
    changed = json.loads(paths[1].read_text())
    changed["designs"][0][key] = value
    sweep.write_json(paths[1], changed)
    with pytest.raises(ValueError, match=f"disagree on {key} for sole"):
        sweep.recipe_report(paths)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("missing", "no result file for recipe delay-recovery"),
        ("duplicate", "two result files for recipe abc-area-map"),
        ("pins", "same schema, shuttle and pins"),
        ("order", "same designs in the same order"),
        ("control", "default recipe measured a different area"),
        ("baseline", "disagree on baseline_area_um2"),
        ("sample", "disagree on repo"),
        ("foreign", "optimization block differs from recipe rewrite-area"),
        ("unrecorded", "not the result of a recorded recipe"),
    ],
)
def test_recipe_report_refuses_incomparable_results(
    sweep, tmp_path, recipes, change, message
):
    changes = {}
    if change == "pins":
        changes[("rewrite-area", "pins")] = {"pins": {"deck": DECK, "yosys": "other"}}
    elif change == "order":
        changes["rewrite-area"] = dict(reversed(list(PLAN["rewrite-area"].items())))
    elif change == "control":
        changes["default"] = {**PLAN["default"], "kept": {"areas": {"candidate": 14.0}}}
    elif change == "baseline":
        changes["rewrite-area"] = {
            **PLAN["rewrite-area"],
            "sole": {"areas": {"baseline": 15.0, "candidate": 12.0}},
        }
    elif change == "sample":
        changes["rewrite-area"] = {
            **PLAN["rewrite-area"],
            "sole": {
                "areas": {"candidate": 12.0},
                "row": {"repo": "https://x.example/a"},
            },
        }
    paths = sweep_paths(sweep, tmp_path, recipes, changes)
    if change == "missing":
        paths.pop()
    elif change == "duplicate":
        paths.append(paths[0])
    elif change in ("foreign", "unrecorded"):
        data = json.loads(paths[2].read_text())
        if change == "foreign":
            data["optimization"]["abc_script"]["sha256"] = "0" * 64
        else:
            data["optimization"]["name"] = "nope"
        paths[2] = tmp_path / "edited.json"
        paths[2].write_text(json.dumps(data))
    with pytest.raises(ValueError, match=message):
        sweep.recipe_report(paths)


def test_recipe_report_cli_rejects_misuse(sweep, tmp_path, recipes, capsys):
    paths = sweep_paths(sweep, tmp_path, recipes)
    output = tmp_path / "recipes.json"
    with pytest.raises(SystemExit) as exited:
        sweep.main(
            [
                "report",
                "--recipe-results",
                *map(str, paths),
                "--verdicts",
                str(paths[0]),
                "--output",
                str(output),
            ]
        )
    assert exited.value.code == 2
    assert "--verdicts applies to --pairs only" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exited:
        sweep.main(
            ["report", "--recipe-results", str(paths[0]), "--output", str(output)]
        )
    assert exited.value.code == 2
    assert (
        "no result file for recipe default, rewrite-area, delay-recovery"
        in capsys.readouterr().err
    )
    with pytest.raises(SystemExit) as exited:
        sweep.main(
            [
                "report",
                "--pairs",
                str(paths[0]),
                "--recipe-results",
                str(paths[1]),
                "--output",
                str(output),
            ]
        )
    assert exited.value.code == 2
    assert not output.exists()
