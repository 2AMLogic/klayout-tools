#!/usr/bin/env python3
"""Run the single frozen sky130A trial in a new directory and retain its evidence."""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import signal
import subprocess
import sys
import sysconfig
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

import klayout.db as kdb

import klayout_tools
from klayout_tools.gen_compose import compose
from klayout_tools.pdk import find_pdk

BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH.parents[2] / "scripts"))
from design_agent_benchmark_layout import run_recipe  # noqa: E402
from score_routed_macro_packing import digest, read_json  # noqa: E402
from verify_macro_packing import CSV_COLUMNS, load_case, load_placement, verify  # noqa: E402


def save(path, doc):
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def generate_and_route(recipe, output, run):
    """Reuse the frozen generator steps, including the design's own pin pairs."""
    children, final = recipe["steps"][:-1], recipe["steps"][-1]
    request = final["request"]
    request["placement"]["strategy"] = "compact"
    request["pdk"] = {"variant": recipe["pdk"]}
    request["options"] = {"cell_name": final["cell_name"], "output": str(output)}
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        run["stage_reached"] = "block_generation"
        run_recipe({**recipe, "steps": children}, work)
        for block in request["blocks"]:
            step = block.pop("step")
            block["generator_report"] = str(work / f"{step}.json")
        run["stage_reached"] = "placement_and_routing"
        composition = compose(request, request_dir=str(work))
    return composition, request["connectivity"]


def read_placement(output, composition, placement):
    """Read actual top-level instance boxes in nm (including local bbox origins)."""
    ids = {b["placed_cell_name"]: b["id"] for b in composition["blocks"]}
    layout = kdb.Layout()
    layout.read(str(output))
    if layout.dbu != 0.001 or layout.top_cell().name != composition["cell_name"]:
        raise ValueError("unexpected routed GDS grid or top cell")
    with placement.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        for inst in layout.top_cell().each_inst():
            if (
                inst.is_regular_array()
                or inst.cplx_trans.is_complex()
                or inst.trans.rot
            ):
                raise ValueError("expected one translation-only instance per block")
            box = inst.bbox()
            writer.writerow(
                [ids[inst.cell.name], box.left, box.bottom, box.width(), box.height()]
            )


def record_route(out, design, run, composition, declared):
    run["output"] = "routed.gds"
    run["stage_reached"] = "geometry"
    placement = out / "placement.csv"
    read_placement(out / run["output"], composition, placement)
    run["placement"] = placement.name
    case = load_case(BENCH / design["case"])
    save(out / "geometry.json", verify(case, load_placement(placement)))
    fields = ("net", "pins", "status", "routed", "landed_on_block")
    nets = [{key: net[key] for key in fields} for net in composition["nets"]]
    expected = {net["net"]: net["pins"] for net in declared}
    complete = (
        len(nets) == len(expected)
        and {net["net"]: net["pins"] for net in nets} == expected
        and not composition["unrouted_nets"]
        and all(
            net["status"] == "routed"
            and net["routed"] is True
            and net["landed_on_block"] is True
            for net in nets
        )
    )
    route = {
        "design_id": design["id"],
        "revision": design["revision"],
        "status": "complete" if complete else "incomplete",
        "placement_sha256": digest(placement),
        "output_sha256": digest(out / run["output"]),
        "unrouted_nets": composition["unrouted_nets"],
        "nets": nets,
    }
    save(out / "route.json", route)
    run["route"] = "route.json"


def run_check(out, name, args):
    klt = Path(sysconfig.get_path("scripts")) / "klt"
    proc = subprocess.run(
        [klt, name, *args, "--format", "json"], cwd=out, capture_output=True, text=True
    )
    native = json.loads(proc.stdout or proc.stderr)
    # Retain native verdict and provenance fields verbatim. Other report fields
    # include machine-local paths and are unnecessary for offline scoring.
    if "status" not in native:
        return {"error": native.get("error"), "exit_code": proc.returncode}
    if name == "drc":
        return {
            "status": native["status"],
            "violations": native.get("violations"),
            "provenance": {
                "input": {"content_hash": native["provenance"]["input"]["content_hash"]}
            },
        }
    return {
        "status": native["status"],
        "environment": {
            k: native["environment"][k] for k in ("layout_sha256", "reference_sha256")
        },
    }


def evaluate(out, design, run):
    recipe = read_json(BENCH / design["recipe"])
    composition, declared = generate_and_route(recipe, out / "routed.gds", run)
    record_route(out, design, run, composition, declared)
    top = composition["cell_name"]
    save(
        out / "lvs-request.json",
        {
            "schema": "klt.lvs.request/1",
            "layout": {"file": "routed.gds", "deck": "sky130", "top": top},
            "reference": {
                "netlist": os.path.relpath(BENCH / design["netlist"], out),
                "top": top,
            },
        },
    )
    commands = {"drc": ["routed.gds", "--deck", "sky130"], "lvs": ["lvs-request.json"]}
    for name, args in commands.items():
        run["stage_reached"] = name
        save(out / f"{name}.json", run_check(out, name, args))
        run["checks"][name] = f"{name}.json"
    run.update(stage_reached="checks", outcome="finished")


def deadline(_signum, _frame):
    raise TimeoutError("design budget exhausted")


def verify_environment(tools):
    """A replay can run from a newer commit if the pinned engine is unchanged."""
    repo = BENCH.parents[2]
    if Path(klayout_tools.__file__).resolve().parent != repo / "src/klayout_tools":
        raise ValueError("install this checkout with uv sync --frozen --extra dev")
    subprocess.run(
        [
            "git",
            "diff",
            "--exit-code",
            "--quiet",
            tools["klayout-tools"],
            "--",
            "src/klayout_tools",
            "uv.lock",
            "scripts/design_agent_benchmark*.py",
            "scripts/verify_macro_packing.py",
        ],
        cwd=repo,
        check=True,
    )
    actual = {
        "python": platform.python_version(),
        "klayout": version("klayout"),
        "open_pdks_sky130A": find_pdk(variant="sky130A")["version"].removeprefix(
            "open_pdks "
        ),
    }
    for tool, value in actual.items():
        if value != tools[tool]:
            raise ValueError(f"{tool}: expected {tools[tool]}, found {value}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outdir", type=Path, help="new directory for this run")
    out = parser.parse_args().outdir.resolve()
    manifest = read_json(BENCH / "manifest.json")
    verify_environment(manifest["tools"])
    design = next(d for d in manifest["designs"] if d["id"] == "five-transistor-ota")
    for key in ("recipe", "netlist"):
        if digest(BENCH / design[key]) != design[f"{key}_sha256"]:
            parser.error(f"{key} differs from frozen inputs")
    out.mkdir(parents=True, exist_ok=False)
    run = {
        "id": design["id"],
        "manifest_sha256": digest(BENCH / "manifest.json"),
        "case_sha256": digest(BENCH / design["case"]),
        "stage_reached": "setup",
        "checks": {},
    }
    signal.signal(signal.SIGALRM, deadline)
    start = time.monotonic()
    signal.setitimer(signal.ITIMER_REAL, manifest["budget_seconds"])
    try:
        evaluate(out, design, run)
    except TimeoutError:
        run["outcome"] = "timeout"
    except Exception as exc:
        run.update(outcome="failed", error=str(exc))
        raise
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        run["elapsed_seconds"] = time.monotonic() - start
        save(out / "run.json", run)


if __name__ == "__main__":
    main()
