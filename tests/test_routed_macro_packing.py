"""Offline contracts for the held-out benchmark, including misses in the denominator."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCORE = ROOT / "scripts/score_routed_macro_packing.py"
BENCH = ROOT / "benchmarks/macro-packing/routed"


def write(path, data):
    path.write_text(json.dumps(data) + "\n")
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def invoke(manifest, *runs):
    return subprocess.run(
        [sys.executable, SCORE, manifest, *runs], text=True, capture_output=True
    )


def make_design(root, name, bad=None):
    d = root / name
    d.mkdir()
    gap = 30 if bad == "boundary" else 29
    width = 500 - gap
    core_width = 999 if bad == "illegal" else 1000
    case = write(
        d / "case.json",
        {
            "schema_version": 1,
            "case_id": name,
            "core_nm": [0, 0, core_width, 10],
            "clearance_nm": 0,
            "target": {"open_fraction_max": [3, 100]},
            "footprints": {
                key: {"width_nm": w, "height_nm": 10, "kind": "macro"}
                for key, w in (("1", 500), ("2", width))
            },
        },
    )
    layout = d / "candidate.gds"
    layout.write_bytes(name.encode())
    placement = d / "placement.csv"
    placement.write_text(
        f"id,x_nm,y_nm,width_nm,height_nm\n1,0,0,500,10\n2,{500 + gap},0,{width},10\n"
    )
    inputs = write(d / "inputs.json", {"design": name})
    check = {
        "command": "check candidate",
        "pass_status": "match",
        "layout_hash_field": "environment.layout_sha256",
        "netlist_hash_field": "environment.reference_sha256",
    }
    design = {
        "id": name,
        "revision": "revision-" + name,
        "case": f"{name}/case.json",
        "netlist": f"{name}/inputs.json",
        "recipe": f"{name}/inputs.json",
        "netlist_sha256": digest(inputs),
        "recipe_sha256": digest(inputs),
        "required_checks": {"lvs": check, "child_lvs": check},
    }
    write(
        d / "route.json",
        {
            "design_id": name,
            "revision": "revision-" + name,
            "status": {"guides": "global_guides", "unrouted": "incomplete"}.get(
                bad, "complete"
            ),
            "placement_sha256": "other"
            if bad == "wrong-placement"
            else digest(placement),
            "output_sha256": "other" if bad == "wrong-route" else digest(layout),
        },
    )
    for kind in ("lvs", "child_lvs"):
        write(
            d / f"{kind}.json",
            {
                "status": "mismatch"
                if bad == "check" and kind == "child_lvs"
                else "match",
                "environment": {
                    "layout_sha256": "other"
                    if bad == "wrong-output"
                    else digest(layout),
                    "reference_sha256": "other"
                    if bad == "wrong-netlist"
                    else digest(inputs),
                },
            },
        )
    checks = {"lvs": "lvs.json", "child_lvs": "child_lvs.json"}
    if bad == "unchecked":
        checks.pop("child_lvs")
    run = {
        "id": name,
        "case_sha256": digest(case),
        "stage_reached": "checks",
        "outcome": "timeout" if bad == "timeout" else "finished",
        "elapsed_seconds": 61 if bad == "over-budget" else 60,
        "placement": "placement.csv",
        "output": "candidate.gds",
        "route": "route.json",
        "checks": checks,
    }
    return design, run


def fixture(root, defect):
    a, run_a = make_design(root, "a")
    b, run_b = make_design(root, "b", defect)
    manifest = write(
        root / "manifest.json",
        {"schema_version": 1, "budget_seconds": 60, "designs": [a, b]},
    )
    paths = []
    for run in (run_a, run_b):
        run["manifest_sha256"] = digest(manifest)
        paths.append(write(root / run["id"] / "run.json", run))
    return manifest, paths


@pytest.mark.parametrize(
    "defect",
    [
        "check",
        "timeout",
        "over-budget",
        "guides",
        "unrouted",
        "absent",
        "unchecked",
        "boundary",
        "illegal",
        "wrong-placement",
        "wrong-route",
        "wrong-output",
        "wrong-netlist",
    ],
)
def test_count_every_frozen_design(tmp_path, defect):
    manifest, runs = fixture(tmp_path, defect)
    proc = invoke(manifest, *(runs[:1] if defect == "absent" else reversed(runs)))
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert (result["hits"], result["sample_size"], result["rate"]) == (1, 2, 0.5)
    a, b = result["rows"]
    assert (a["id"], a["open_fraction"], a["hit"]) == ("a", 0.029, True)
    assert (b["id"], b["hit"]) == ("b", False)
    if defect == "boundary":
        assert (b["geometry_legal"], b["open_fraction"], b["target_met"]) == (
            True,
            0.03,
            False,
        )
    if defect == "absent":
        assert b["stage_reached"] == "no_result"
        assert b["elapsed_seconds"] is None
    if defect == "unchecked":
        assert b["checks"]["child_lvs"]["verdict"] == "missing"


def test_empty_corpus(tmp_path):
    manifest = write(
        tmp_path / "empty.json",
        {"schema_version": 1, "budget_seconds": 60, "designs": []},
    )
    proc = invoke(manifest)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert (result["hits"], result["sample_size"], result["rate"], result["rows"]) == (
        0,
        0,
        None,
        [],
    )


def test_reject_ambiguous_ids_and_loose_verifier_target(tmp_path):
    manifest, runs = fixture(tmp_path, None)
    duplicate = invoke(manifest, *runs, runs[0])
    assert duplicate.returncode != 0 and "duplicate" in duplicate.stderr
    unknown = write(tmp_path / "other.json", {"id": "other"})
    proc = invoke(manifest, unknown)
    assert proc.returncode != 0 and "unknown" in proc.stderr
    case = tmp_path / "a/case.json"
    doc = json.loads(case.read_text())
    doc["target"]["open_fraction_max"] = [4, 100]
    write(case, doc)
    proc = invoke(manifest, *runs)
    assert proc.returncode != 0 and "strict" in proc.stderr


def test_published_summary_replays():
    proc = invoke(BENCH / "manifest.json", BENCH / "five-transistor-ota/run.json")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == (BENCH / "results.json").read_text()


@pytest.mark.parametrize(
    "damage", ["changed-layout", "missing-placement", "truncated-check"]
)
def test_unusable_artifact_keeps_design_in_sample(tmp_path, damage):
    manifest, runs = fixture(tmp_path, None)
    directory = runs[1].parent
    if damage == "changed-layout":
        (directory / "candidate.gds").write_bytes(b"different layout after checks")
    elif damage == "missing-placement":
        (directory / "placement.csv").unlink()
    else:
        (directory / "child_lvs.json").write_text("{")
    proc = invoke(manifest, *runs)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert (result["hits"], result["sample_size"], result["rate"]) == (1, 2, 0.5)
