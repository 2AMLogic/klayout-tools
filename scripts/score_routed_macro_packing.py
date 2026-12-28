#!/usr/bin/env python3
"""Join observed runs to a frozen corpus and replay their evidence offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from pathlib import Path

from verify_macro_packing import InputError, load_case, load_placement, verify


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def read_json(path: Path) -> dict:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return doc


def valid_seconds(value) -> bool:
    if type(value) is int:
        return value >= 0
    return type(value) is float and math.isfinite(value) and value >= 0


def geometry(case, placement):
    if placement is None:
        return {}
    try:
        return verify(case, load_placement(placement))
    except InputError as exc:
        return {"error": str(exc)}


def report(path):
    if not path or not path.is_file():
        return {}
    try:
        return read_json(path)
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}


def hash_field(doc, field):
    value = doc
    for key in field.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value.removeprefix("sha256:") if isinstance(value, str) else None


def check_verdict(spec, native, output_hash, netlist_hash):
    if not native:
        return "missing"
    if not output_hash or hash_field(native, spec["layout_hash_field"]) != output_hash:
        return "unverified"
    ref = spec.get("netlist_hash_field")
    if ref and hash_field(native, ref) != netlist_hash:
        return "unverified"
    return "pass" if native.get("status") == spec["pass_status"] else "fail"


def route_verdict(design, route, placement_hash, output_hash):
    status = route.get("status", "unverified" if route else "missing")
    if status != "complete":
        return status
    bound = (
        placement_hash
        and output_hash
        and route.get("design_id") == design["id"]
        and route.get("revision") == design["revision"]
        and route.get("placement_sha256") == placement_hash
        and route.get("output_sha256") == output_hash
    )
    return "complete" if bound else "unverified"


def frozen_case(root, design, manifest_hash, run):
    """Validate the experiment definition before using evidence for this design."""
    case_file = root / design["case"]
    case = load_case(case_file)
    if case.case_id != design["id"] or case.target != (3, 100):
        raise ValueError(
            f"{case_file}: expected matching design ID and strict [3, 100]"
        )
    for key in ("netlist", "recipe"):
        if digest(root / design[key]) != design[f"{key}_sha256"]:
            raise ValueError(f"{design['id']}: frozen {key} digest mismatch")
    if not design["required_checks"]:
        raise ValueError(f"{design['id']}: no required checks declared")
    if run and (
        run.get("manifest_sha256") != manifest_hash
        or run.get("case_sha256") != digest(case_file)
    ):
        raise ValueError(f"{design['id']}: run is from a different manifest or case")

    return case


def score_design(root, design, manifest_hash, budget, run_path, run):
    case = frozen_case(root, design, manifest_hash, run)

    def artifact(name):
        return run_path.parent / name if name else None

    def link(path):
        return os.path.relpath(path, root) if path else None

    placement = artifact(run.get("placement"))
    output = artifact(run.get("output"))
    route = artifact(run.get("route"))
    geo = geometry(case, placement)
    output_hash = digest(output) if output and output.is_file() else None
    placement_hash = digest(placement) if placement and placement.is_file() else None
    routing = route_verdict(design, report(route), placement_hash, output_hash)
    checks = {}
    for name, spec in design["required_checks"].items():
        path = artifact(run.get("checks", {}).get(name))
        native = report(path)
        checks[name] = {
            "report": link(path),
            "status": native.get("status"),
            "verdict": check_verdict(
                spec, native, output_hash, design["netlist_sha256"]
            ),
        }
    elapsed = run.get("elapsed_seconds")
    if elapsed is not None and not valid_seconds(elapsed):
        raise ValueError(f"{design['id']}: invalid elapsed_seconds")
    hit = (
        geo.get("geometry_legal") is True
        and geo.get("target_met") is True
        and routing == "complete"
        and all(c["verdict"] == "pass" for c in checks.values())
        and run.get("outcome") == "finished"
        and run.get("stage_reached") == "checks"
        and elapsed is not None
        and elapsed <= budget
    )
    return {
        "id": design["id"],
        "revision": design["revision"],
        "case": design["case"],
        "recipe": design["recipe"],
        "netlist": design["netlist"],
        "observation": link(run_path),
        "stage_reached": run.get(
            "stage_reached", "no_result" if run_path is None else "unknown"
        ),
        "outcome": run.get("outcome", "missing"),
        "error": run.get("error"),
        "elapsed_seconds": elapsed,
        "placement": link(placement),
        "open_fraction": geo.get("open_fraction"),
        "geometry_legal": geo.get("geometry_legal"),
        "target_met": geo.get("target_met"),
        "geometry_error": geo.get("error"),
        "route_verdict": routing,
        "route_report": link(route),
        "output": link(output),
        "checks": checks,
        "hit": hit,
    }


def score(manifest_path, run_paths):
    manifest = read_json(manifest_path)
    budget = manifest["budget_seconds"]
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ValueError("unsupported manifest schema_version")
    if not valid_seconds(budget) or budget == 0:
        raise ValueError("expected a positive finite budget_seconds")
    designs = manifest["designs"]
    ids = {design["id"] for design in designs}
    if len(ids) != len(designs):
        raise ValueError("duplicate design ID in manifest")
    runs = {}
    for path in run_paths:
        run = read_json(path)
        name = run["id"]
        if name not in ids:
            raise ValueError(f"unknown result ID: {name}")
        if name in runs:
            raise ValueError(f"duplicate result ID: {name}")
        runs[name] = (path, run)

    root = manifest_path.parent
    manifest_hash = digest(manifest_path)
    rows = [
        score_design(
            root, design, manifest_hash, budget, *runs.get(design["id"], (None, {}))
        )
        for design in designs
    ]
    hits = sum(row["hit"] for row in rows)
    return {
        "schema_version": 1,
        "manifest_sha256": manifest_hash,
        "budget_seconds": budget,
        "hits": hits,
        "sample_size": len(rows),
        "rate": hits / len(rows) if rows else None,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument(
        "run", nargs="*", type=Path, help="one observation JSON per design"
    )
    args = parser.parse_args()
    try:
        result = score(args.manifest, args.run)
    except (OSError, ValueError, TypeError, KeyError, InputError) as exc:
        parser.exit(2, f"cannot score corpus: {exc}\n")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    sys.exit(main())
