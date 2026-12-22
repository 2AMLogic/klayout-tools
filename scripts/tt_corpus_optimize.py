#!/usr/bin/env python3
r"""Compare recorded ABC mapping recipes with the pinned tt06 sky130 baseline.

Populate the Phase 1 cache as in tt_corpus_baseline.py. With the baseline's
tools and Liberty on PATH / PDK_ROOT, run from the repository root:

    python scripts/tt_corpus_optimize.py prepare --work-dir run
    libdir="$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/lib"
    python scripts/tt_corpus_equiv.py --pairs run/pairs.json --output verdicts.json \
        --liberty "$libdir/sky130_fd_sc_hd__tt_025C_1v80.lib"
    python scripts/tt_corpus_optimize.py report --pairs run/pairs.json \
        --verdicts verdicts.json --output results.json

prepare requires a fresh directory and retains both requests, reports and
mapped netlists. Artifact paths are relative to pairs.json. candidate_count
is raw synthesis evidence for the checker. Only report emits optimized_count
and delta. Without --verdicts it records every design as excluded.

After each side maps, prepare also times a digest-checked copy of its netlist
with klt sta under the clock rate the sample records, and keeps the report
as <side>_sta_report or the reason as <side>_timing_exclusion_reason; a timing
failure never excludes the pair. report re-verifies those reports and emits
baseline_worst_slack_ns on every row it can, and optimized_worst_slack_ns with
slack_delta_ns only for a proven pair. OpenROAD must be on PATH.

prepare maps with recipe one of tests/corpus/synth_recipes/manifest.json
unless --recipe names another; --all-recipes maps every recorded recipe into
<work-dir>/<recipe>. Prove and report each recipe directory as above, then

    python scripts/tt_corpus_optimize.py report --recipe-results \
        run/*/results.json --output recipes.json

names the winning recipe of every design by area; see tt_corpus_recipes.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import tempfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import tt_corpus_baseline as baseline
import yaml
from tt_corpus_fetch import safe_macro
from tt_corpus_recipes import Recipe, load_recipes, recipe_report

SNAPSHOT = baseline.SAMPLE.with_name("tt_sky130_baseline.json")
SIDES = ("baseline", "candidate")
CANDIDATE_SLACK = "optimized_worst_slack_ns"


def write_json(path: Path, value: dict) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_text(json.dumps(value, indent=2) + "\n")
        staged.replace(path)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pinned_openroad(pins: dict) -> str:
    """The OpenROAD the baseline's slacks were measured with."""
    version = (pins or {}).get("openroad")
    if not isinstance(version, str) or not version:
        raise ValueError("baseline pins lack an OpenROAD identity")
    return version


def map_design(
    run: Path, row: dict, blob: Path, pins: dict, side: str, recipe: Recipe
) -> dict:
    work = run / row["macro"] / side
    work.mkdir(parents=True)
    top = baseline.write_request(blob, work)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top):
        raise ValueError(f"invalid top module {top!r}")
    if side == "candidate":
        request = work / "request.json"
        write_json(
            request, {**json.loads(request.read_text()), **recipe.request_difference}
        )
        if recipe.script is not None:
            (work / recipe.script).write_bytes(recipe.contents)
    report = baseline.synthesize(work, top)
    report_file = work / "report.json"
    write_json(report_file, report)
    if baseline.report_pins(report) != pins:
        raise ValueError(f"{side} synthesis pins differ from pinned baseline")
    if (
        side == "candidate"
        and (report.get("synthesis") or {}).get("abc_script") != recipe.abc_script
    ):
        raise ValueError("candidate report has a different ABC script")
    count = report["instance_count"]
    if side == "baseline" and count != row["baseline_count"]:
        raise ValueError("baseline synthesis did not reproduce pinned instance_count")
    area = baseline.measured_area(report)
    if (
        side == "baseline"
        and "baseline_area_um2" in row
        and row["baseline_area_um2"] != area
    ):
        raise ValueError("baseline synthesis did not reproduce pinned area_um2")
    netlist = baseline.mapped_netlist(work, report, top)
    return {
        "top": top,
        f"{side}_netlist": netlist.relative_to(run).as_posix(),
        f"{side}_sha256": report["netlist_sha256"],
        f"{side}_report": report_file.relative_to(run).as_posix(),
        f"{side}_count": count,
        f"{side}_area_um2": area,
    }


def time_side(run: Path, row: dict, side: str, pins: dict) -> dict:
    """Time one mapped side under the indexed clock, keeping the klt sta report."""
    key = f"{side}_timing_exclusion_reason"
    period = baseline.clock_period_ns(row.get("clock_hz"))
    if period is None:
        return {key: "no positive indexed clock_hz"}
    sta_dir = run / row["macro"] / f"{side}_sta"
    try:
        digest = row[f"{side}_sha256"]
        openroad = pinned_openroad(pins)
        sta_report = baseline.time_netlist(
            run / row[f"{side}_netlist"], digest, row["top"], period, sta_dir
        )
        baseline.admitted_slack(sta_report, row["top"], digest, pins, openroad)
    except baseline.EXCLUSIONS as exc:
        return {key: str(exc).replace(str(run) + "/", "")}
    report_file = sta_dir / "report.json"
    write_json(report_file, sta_report)
    return {f"{side}_sta_report": report_file.relative_to(run).as_posix()}


def prepare(snapshot: dict, cache: Path, run: Path, recipe: Recipe) -> dict:
    run.mkdir(parents=True)
    rows = []
    # The baseline's OpenROAD times; it does not synthesize.
    synthesis_pins = {k: v for k, v in snapshot["pins"].items() if k != "openroad"}
    for project in snapshot["designs"]:
        row = project.copy()
        rows.append(row)
        if "instance_count" in row:
            row["baseline_count"] = row.pop("instance_count")
        if "area_um2" in row:
            row["baseline_area_um2"] = row.pop("area_um2")
        if "exclusion_reason" in row:
            continue
        try:
            if not safe_macro(row["macro"]):
                raise ValueError("invalid macro in baseline")
            digest = row["source_sha256"]
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("invalid pinned source archive digest")
            for side in SIDES:
                row.update(
                    map_design(
                        run,
                        row,
                        cache / "blobs" / digest,
                        synthesis_pins,
                        side,
                        recipe,
                    )
                )
                row.update(time_side(run, row, side, snapshot["pins"]))
        except (
            OSError,
            KeyError,
            ValueError,
            TypeError,
            tarfile.TarError,
            EOFError,
            yaml.YAMLError,
            subprocess.TimeoutExpired,
        ) as exc:
            row["exclusion_reason"] = str(exc).replace(str(run) + "/", "")
    return {
        "schema_version": 1,
        "shuttle": snapshot["shuttle"],
        "pins": snapshot["pins"],
        "optimization": recipe.block(),
        "total": len(rows),
        "designs": rows,
    }


def matching_verdict(
    pair: dict, proofs: list[dict], directory: Path, deck: str
) -> dict:
    if not proofs:
        raise ValueError("missing formal verdict")
    for side in SIDES:
        if sha256(directory / pair[f"{side}_netlist"]) != pair[f"{side}_sha256"]:
            raise ValueError(f"{side} netlist changed since synthesis")
    identity = {
        "baseline_sha256": pair["baseline_sha256"],
        "candidate_sha256": pair["candidate_sha256"],
        "top": pair["top"],
        "liberty_sha256": deck.removeprefix("sha256:"),
    }
    matches = [p for p in proofs if all(p.get(k) == v for k, v in identity.items())]
    if not matches:
        reason = "formal verdict does not match this netlist pair, top or Liberty"
        if len(proofs) == 1 and proofs[0].get("exclusion_reason"):
            reason += f": {proofs[0]['exclusion_reason']}"
        raise ValueError(reason)
    if len(matches) > 1:
        raise ValueError("ambiguous formal verdicts for this netlist pair")
    return matches[0]


def measurement(pair: dict, side: str, directory: Path) -> tuple[int, float]:
    report = json.loads((directory / pair[f"{side}_report"]).read_text())
    count = report["instance_count"]
    if type(count) is not int or count < 0 or count != pair[f"{side}_count"]:
        raise ValueError(f"{side} instance_count differs from synthesis evidence")
    if report["netlist_sha256"] != pair[f"{side}_sha256"]:
        raise ValueError(f"{side} synthesis report describes a different netlist")
    area = baseline.measured_area(report)
    key = f"{side}_area_um2"
    if key in pair and pair[key] != area:
        raise ValueError(f"{side} area differs from synthesis evidence")
    return count, area


def accepted_measurements(pair: dict, checked: dict, directory: Path) -> dict:
    if checked["proof"]["status"] != "equivalent":
        raise ValueError("gate lacks a final equivalent proof")
    original, original_area = measurement(pair, "baseline", directory)
    optimized, optimized_area = measurement(pair, "candidate", directory)
    # Phase 2.C excludes a proven zero baseline from its percentage mean.
    # An absolute difference in instances is still defined for that pair.
    zero_baseline = original == 0 and checked.get("exclusion_reason") == (
        "percentage undefined for a zero baseline"
    )
    if checked.get("exclusion_reason") and not zero_baseline:
        raise ValueError(checked["exclusion_reason"])
    if checked["baseline_count"] != original:
        raise ValueError("gate baseline count differs from synthesis evidence")
    if not zero_baseline and checked.get("candidate_count") != optimized:
        raise ValueError("gate candidate count differs from synthesis evidence")
    for side, area in (("baseline", original_area), ("candidate", optimized_area)):
        key = f"{side}_area_um2"
        if key in checked and checked[key] != area:
            raise ValueError(f"gate {side} area differs from synthesis evidence")
    return {
        "optimized_count": optimized,
        "delta": optimized - original,
        "baseline_area_um2": original_area,
        "optimized_area_um2": optimized_area,
        "area_delta_um2": float(
            Decimal(str(optimized_area)) - Decimal(str(original_area))
        ),
    }


def verified_slack(pair: dict, side: str, directory: Path, pins: dict) -> float:
    """Re-verify one stored klt sta report against its netlist digest and the pins."""
    reason = pair.get(f"{side}_timing_exclusion_reason")
    path = pair.get(f"{side}_sta_report")
    if not isinstance(path, str) or not path:
        raise ValueError(reason or f"missing {side} timing report")
    digest = pair[f"{side}_sha256"]
    report_path = directory / path
    if baseline.sha256(report_path.parent / baseline.STA_NETLIST) != digest:
        raise ValueError(f"{side} timing netlist changed since klt sta")
    sta_report = json.loads(report_path.read_text())
    slack, _ = baseline.admitted_slack(
        sta_report, pair["top"], digest, pins, pinned_openroad(pins)
    )
    return slack


def timing_fields(pair: dict, directory: Path, pins: dict, verdict: str) -> dict:
    """Worst setup slack beside the counts, from the stored klt sta reports.

    The baseline slack stands on its own. The candidate slack and the signed
    delta, candidate minus baseline, are admitted only for a proven pair; any
    other outcome names what is missing in timing_exclusion_reason.
    """
    slacks = {}
    reasons = []
    for side in SIDES:
        try:
            slacks[side] = verified_slack(pair, side, directory, pins)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            reasons.append(f"{side}: {exc}")
    if verdict != "equivalent":
        reasons.append(
            f"candidate: slack withheld for a pair whose verdict is {verdict}"
        )
    fields = {}
    if "baseline" in slacks:
        fields["baseline_worst_slack_ns"] = slacks["baseline"]
    if reasons:
        return {**fields, "timing_exclusion_reason": "; ".join(reasons)}
    delta = Decimal(str(slacks["candidate"])) - Decimal(str(slacks["baseline"]))
    return {
        **fields,
        CANDIDATE_SLACK: slacks["candidate"],
        "slack_delta_ns": float(delta),
    }


def result_row(
    pair: dict, proofs: list[dict], directory: Path, deck: str, pins: dict
) -> dict:
    keys = (
        "macro",
        "repo",
        "commit",
        "license",
        "source_sha256",
        "clock_hz",
        "top",
        "baseline_count",
        "baseline_area_um2",
        "baseline_sha256",
        "candidate_sha256",
    )
    row = {k: pair[k] for k in keys if k in pair}
    row["verdict"] = "unestablished"
    if "exclusion_reason" in pair:
        return {**row, "exclusion_reason": pair["exclusion_reason"]}
    try:
        proof = matching_verdict(pair, proofs, directory, deck)
        verdict = proof["verdict"]
        if verdict not in ("equivalent", "not-equivalent", "unestablished"):
            raise ValueError(f"unknown formal verdict: {verdict!r}")
        timing = timing_fields(pair, directory, pins, verdict)
        if verdict != "equivalent":
            return {
                **row,
                "verdict": verdict,
                "exclusion_reason": proof.get("exclusion_reason") or verdict,
                **timing,
            }
        return {
            **row,
            "verdict": verdict,
            **accepted_measurements(pair, proof, directory),
            **timing,
        }
    except (OSError, KeyError, ValueError, TypeError) as exc:
        row["exclusion_reason"] = str(exc)
        return row


def results(pairs: Path, verdicts: Path | None) -> dict:
    manifest = json.loads(pairs.read_text())
    proofs = defaultdict(list)
    if verdicts is not None and verdicts.exists():
        for proof in json.loads(verdicts.read_text())["designs"]:
            proofs[proof["macro"], proof["commit"]].append(proof)
    deck = ((manifest["pins"] or {}).get("deck") or {}).get("content_hash", "")
    rows = [
        result_row(
            pair,
            proofs[pair["macro"], pair["commit"]],
            pairs.parent,
            deck,
            manifest["pins"],
        )
        for pair in manifest["designs"]
    ]
    reported = sum("optimized_count" in row for row in rows)
    timed = sum(CANDIDATE_SLACK in row for row in rows)
    return {
        **manifest,
        "reported": reported,
        "excluded": len(rows) - reported,
        "timing_reported": timed,
        "timing_excluded": len(rows) - timed,
        "designs": rows,
    }


def select_recipes(name: str | None, everything: bool) -> list[Recipe]:
    recipes = load_recipes()
    if everything:
        return recipes
    if name is None:
        return recipes[:1]
    for recipe in recipes:
        if recipe.name == name:
            return [recipe]
    raise ValueError(
        f"unknown recipe {name!r}; recorded: " + ", ".join(r.name for r in recipes)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser(
        "prepare", help="synthesize both sides into a fresh directory"
    )
    prep.add_argument("--baseline", type=Path, default=SNAPSHOT)
    prep.add_argument("--cache-dir", type=Path, default=Path(".cache/tt-corpus"))
    choice = prep.add_mutually_exclusive_group()
    choice.add_argument("--recipe", help="recorded recipe to map (default: recipe one)")
    choice.add_argument(
        "--all-recipes",
        action="store_true",
        help="map every recorded recipe into <work-dir>/<recipe>",
    )
    prep.add_argument("--work-dir", type=Path, required=True)
    report = sub.add_parser("report", help="admit exact pairs with equivalent verdicts")
    source = report.add_mutually_exclusive_group(required=True)
    source.add_argument("--pairs", type=Path)
    source.add_argument(
        "--recipe-results",
        type=Path,
        nargs="+",
        metavar="RESULTS",
        help="one single-recipe results.json per recorded recipe",
    )
    report.add_argument("--verdicts", type=Path)
    report.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        try:
            recipes = select_recipes(args.recipe, args.all_recipes)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        if args.work_dir.exists():
            parser.error("--work-dir must be a new directory")
        snapshot = json.loads(args.baseline.read_text())
        for recipe in recipes:
            root = args.work_dir / recipe.name if args.all_recipes else args.work_dir
            write_json(
                root / "pairs.json", prepare(snapshot, args.cache_dir, root, recipe)
            )
    elif args.pairs is not None:
        write_json(args.output, results(args.pairs, args.verdicts))
    else:
        if args.verdicts is not None:
            parser.error("--verdicts applies to --pairs only")
        try:
            data = recipe_report(args.recipe_results)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            parser.error(str(exc))
        write_json(args.output, data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
