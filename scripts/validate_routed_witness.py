#!/usr/bin/env python3
"""Validate a routed analog design's record against Phase 4's categories (#10005).

The concrete integration witness of Epic #8890's Phase 4 is the GF180
CryoChar selection routing: ``layout/selection/route.py`` at the pinned
revision places the 29 switch banks and four MIM specimens under the north
edge, routes every bus to its pad and the MIM pins through bank 28, extracts
and probes the result, measures clearances, runs two DRC decks and records
all of it in ``routing.json``. This script reads that record, cross-checks
its floorplan against the geometry case this repo keeps for the same
footprints, and reports each acceptance category with the evidence it rests
on: pin entry, connectivity, power-grid clearance, design-rule checks and
parasitic limits. It judges what the record holds and names what it does
not: a category the witness did not route is reported as such, never as
passed. Standard library only; the record is read as data, nothing is re-run.

    python3 scripts/validate_routed_witness.py RECORD CASE --commit SHA
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_macro_packing import InputError, load_case

CATEGORIES = (
    "pin_entry",
    "connectivity",
    "power_grid",
    "design_rules",
    "parasitic_limits",
)
#: The whole-top density rules the native deck reports for a macro before die fill.
DENSITY = {"DCF.1b", "M1.4", "M2.4", "M3.4", "M4.4", "M5.4", "MT.3", "PL.8"}
#: The gap the witness keeps between banks for the supply straps of a later stage.
SUPPLY_CORRIDOR_NM = 4000


def _gap(a: list[int], b: list[int]) -> int:
    """The axis-aligned gap between two ``[x0, y0, x1, y1]`` boxes.

    Negative when they overlap on both axes.
    """
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def _boxes(floor: dict) -> dict[str, list[int]]:
    """Every placed footprint of the floorplan as a box in nm."""
    banks = {
        n: [b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]]
        for n, b in floor["banks"].items()
    }
    mims = {
        code: [
            m["x_nm"],
            m["y_nm"],
            m["x_nm"] + m["size_nm"][0],
            m["y_nm"] + m["size_nm"][1],
        ]
        for code, m in floor["mim"].items()
    }
    return {**banks, **mims}


def _outside(box: list[int], core) -> bool:
    return box[0] < core.x0 or box[1] < core.y0 or box[2] > core.x1 or box[3] > core.y1


def geometry(record: dict, case) -> dict:
    """The record's floorplan against the geometry case, and its own open area."""
    floor = record["floorplan"]
    boxes = _boxes(floor)
    sizes = {n: (b[2] - b[0], b[3] - b[1]) for n, b in boxes.items()}
    declared = {n: (fp.width, fp.height) for n, fp in case.footprints.items()}
    x0, y0 = (min(b[i] for b in boxes.values()) for i in (0, 1))
    x1, y1 = (max(b[i] for b in boxes.values()) for i in (2, 3))
    enclosing, occupied = (x1 - x0) * (y1 - y0), sum(w * h for w, h in sizes.values())
    banks = [boxes[n] for n in floor["banks"]]
    gaps = {_gap(a, b) for a, b in combinations(banks, 2)}
    return {
        "footprints": len(boxes),
        "declared_footprints": len(declared),
        "sizes_match_case": sizes == declared,
        "core_nm": list(floor["core_nm"]),
        "core_matches_case": list(floor["core_nm"])
        == [case.core.x0, case.core.y0, case.core.x1, case.core.y1],
        "regions_nm": {k: list(v) for k, v in floor["regions_nm"].items()},
        "bbox_nm": [x0, y0, x1, y1],
        "occupied_area_nm2": occupied,
        "enclosing_area_nm2": enclosing,
        "open_area_nm2": enclosing - occupied,
        "open_fraction": (enclosing - occupied) / enclosing,
        "target_met": 100 * (enclosing - occupied) < 3 * enclosing,
        "min_bank_gap_nm": min(gaps),
        "outside_core": sorted(n for n, b in boxes.items() if _outside(b, case.core)),
    }


def _landing_spans(pad: dict, fingers: list[list[int]], pad_y0: int) -> bool:
    """A landing reaches from below the pad's south edge across all its fingers."""
    landing = pad["landing_nm"]
    return (
        landing[1] < pad_y0 <= landing[3]
        and landing[0] <= pad["x0_nm"] + fingers[0][0]
        and landing[2] >= pad["x0_nm"] + fingers[-1][1]
    )


def _kelvin(net: str, pins: dict) -> bool:
    """A MIM net reaches both its force and its Kelvin sense pin, by name."""
    pair = net[1]
    return set(pins) == {f"F{pair}", f"S{pair}"} and all(pins.values())


def pin_entry(record: dict) -> dict:
    """Every MIM net reaches its force and Kelvin pins; each landing
    spans its pad's fingers."""
    reach, floor = record["mim_reach"], record["floorplan"]
    fingers = floor["fingers_x_nm"]
    landed = [_landing_spans(p, fingers, floor["pad_y0_nm"]) for p in floor["pads"]]
    pins = {net: _kelvin(net, r["pins"]) for net, r in reach.items()}
    expected = {f"{side}_{code}" for side in ("F1", "F2") for code in floor["mim"]}
    passed = set(reach) == expected and all(pins.values()) and all(landed)
    return {
        "verdict": "pass" if passed else "fail",
        "mim_nets": len(reach),
        "pins_reached": sum(len(r["pins"]) for r in reach.values()),
        "pad_landings": len(landed),
        "landings_span_the_fingers": all(landed),
        "unreached": sorted(n for n, ok in pins.items() if not ok),
    }


def connectivity(record: dict) -> dict:
    """Each bus is one net from its landing to every bank that carries it, the
    probe is clean, and it reports both deliberate faults."""
    buses = record["connectivity"]["buses"]
    controls = {name: c["probe_count"] for name, c in record["controls"].items()}
    whole = {
        bus: {
            "banks": len(e["banks"]),
            "pins_on_net": e["pins_on_net"],
            "one_net": e["pins_on_net"] == 1 + len(e["banks"]),
        }
        for bus, e in buses.items()
    }
    clean = not record["probe"] and all(b["one_net"] for b in whole.values())
    return {
        "verdict": "pass" if clean and all(controls.values()) else "fail",
        "probe": record["probe"],
        "buses": whole,
        "mim_nets": len(record["connectivity"]["mim"]),
        "controls": controls,
    }


def power_grid(record: dict, facts: dict) -> dict:
    """The supplies are name-joined at this revision; the corridors they
    need are kept, and the routed sense metal clears the reserved regions."""
    floor = record["floorplan"]
    joined = record["name_joined"]["nets"]
    clearance = {name: e["min_distance_um"] for name, e in record["clearance"].items()}
    return {
        "verdict": "not_routed" if {"vdd", "vss"} <= set(joined) else "pass",
        "name_joined": joined,
        "reason": record["name_joined"]["reason"],
        "min_bank_gap_nm": facts["min_bank_gap_nm"],
        "supply_corridor_nm": SUPPLY_CORRIDOR_NM,
        "supply_corridor_kept": facts["min_bank_gap_nm"] >= SUPPLY_CORRIDOR_NM,
        "row_channel_nm": floor["row_channel_nm"],
        "sense_clearance_um": clearance,
        "sense_clearance_positive": all(d > 0 for d in clearance.values()),
    }


def design_rules(record: dict) -> dict:
    """The curated deck is clean; the native deck holds the whole-top density
    rules alone and saw its own spacing control."""
    native, curated = record["drc"]["native"], record["drc"]["curated"]
    rules = set(native["rule_counts"])
    passed = (
        curated["status"] == "clean" and rules <= DENSITY and native["control"]["rules"]
    )
    return {
        "verdict": "pass" if passed else "fail",
        "curated": {
            "status": curated["status"],
            "violations": curated["violations"],
            "rules": curated["rules"],
        },
        "native": {
            "status": native["status"],
            "violations": native["violations"],
            "rule_counts": native["rule_counts"],
            "density_rules_only": rules <= DENSITY,
            "control": native["control"],
        },
    }


def parasitic_limits(record: dict) -> dict:
    """Per measurement class: the off-branch loading against its allocation."""
    classes = record["loading"]["classes"]
    within = sorted(n for n, c in classes.items() if c["verdict"] == "within")
    return {
        "verdict": "within" if len(within) == len(classes) else "miss",
        "within": within,
        "missed": sorted(n for n in classes if n not in within),
        "classes": {
            n: {
                "loading_pa": c["loading_pa"],
                "allocation_pa": c["allocation_pa"],
                "off_branches": c["worst"]["off_branches"],
            }
            for n, c in classes.items()
        },
    }


def validate(record: dict, case, witness: dict) -> dict:
    """Every category with its verdict and evidence, and the inputs it rests on."""
    facts = geometry(record, case)
    checks = {
        "pin_entry": pin_entry(record),
        "connectivity": connectivity(record),
        "power_grid": power_grid(record, facts),
        "design_rules": design_rules(record),
        "parasitic_limits": parasitic_limits(record),
    }
    passed = ("pin_entry", "connectivity", "design_rules")
    sources = {
        **witness,
        **record["sources"],
        "gds_sha256": record["files"]["gds_sha256"],
    }
    return {
        "schema_version": 1,
        "witness": sources,
        "geometry": facts,
        "checks": checks,
        "verdicts": {name: checks[name]["verdict"] for name in CATEGORIES},
        "routed": all(checks[name]["verdict"] == "pass" for name in passed),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("case", type=Path)
    parser.add_argument("--repo", default="2AMLogic/gf180-cryo-char")
    parser.add_argument("--commit", required=True, help="the record's pinned revision")
    args = parser.parse_args()
    try:
        record = json.loads(args.record.read_text(encoding="utf-8"))
        case = load_case(args.case)
    except (OSError, ValueError, InputError) as exc:
        parser.error(str(exc))
    digest = hashlib.sha256(args.record.read_bytes()).hexdigest()
    witness = {
        "repo": args.repo,
        "commit": args.commit,
        "record": args.record.name,
        "record_sha256": digest,
    }
    print(json.dumps(validate(record, case, witness), indent=2))


if __name__ == "__main__":
    main()
