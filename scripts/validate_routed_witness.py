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
PAD_BUSES = ("F1", "S1", "F2", "S2", "F3", "S3", "F4", "S4", "GUARD")
BUS_BANK_COUNTS = dict(zip(PAD_BUSES, (29, 29, 29, 29, 23, 23, 11, 11, 0), strict=True))
FAULT_CONTROLS = {"cut_riser", "trunk_short"}
SUPPLY_LAYERS = {"Metal2", "Metal3", "Metal4", "Metal5"}
LOADING_CLASSES = {
    "fet_substrate",
    "fet",
    "moscap_substrate",
    "moscap_body",
    "moscap_substrate_body",
    "diode",
    "mim",
    "pres",
    "meander",
    "via_chain",
    "ro",
}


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
    pads = floor.get("pads", [])
    expected_pads = set(enumerate(PAD_BUSES))
    observed_pads = {(p.get("analog_pad"), p.get("bus")) for p in pads}
    landed = (
        len(pads) == len(expected_pads)
        and observed_pads == expected_pads
        and bool(fingers)
        and all(
            "landing_nm" in p and _landing_spans(p, fingers, floor["pad_y0_nm"])
            for p in pads
        )
    )
    pins = {net: _kelvin(net, r["pins"]) for net, r in reach.items()}
    expected = {f"{side}_{code}" for side in ("F1", "F2") for code in floor["mim"]}
    passed = set(reach) == expected and all(pins.values()) and landed
    return {
        "verdict": "pass" if passed else "fail",
        "mim_nets": len(reach),
        "pins_reached": sum(len(r["pins"]) for r in reach.values()),
        "pad_landings": sum("landing_nm" in p for p in pads),
        "landings_span_the_fingers": landed,
        "missing_pads": sorted(bus for index, bus in expected_pads - observed_pads),
        "unreached": sorted(n for n, ok in pins.items() if not ok),
    }


def connectivity(record: dict) -> dict:
    """Each bus is one net from its landing to every bank that carries it, the
    probe is clean, and it reports both deliberate faults."""
    connections = record["connectivity"]
    buses = connections.get("buses", {})
    controls = {
        name: c["probe_count"] for name, c in record.get("controls", {}).items()
    }
    banks = set(record["floorplan"]["banks"])
    mim = connections.get("mim", {})
    whole = {
        bus: {
            "banks": len(e["banks"]),
            "pins_on_net": e["pins_on_net"],
            "one_net": (
                len(e["banks"]) == BUS_BANK_COUNTS.get(bus)
                and len(set(e["banks"])) == len(e["banks"])
                and set(e["banks"]) <= banks
                and e["pins_on_net"] == 1 + len(e["banks"])
            ),
        }
        for bus, e in buses.items()
    }
    clean = (
        not record["probe"]
        and set(buses) == set(PAD_BUSES)
        and all(b["one_net"] for b in whole.values())
        and set(mim) == set(record["mim_reach"])
    )
    return {
        "verdict": "pass"
        if clean
        and FAULT_CONTROLS <= controls.keys()
        and all(n > 0 for n in controls.values())
        else "fail",
        "probe": record["probe"],
        "buses": whole,
        "mim_nets": len(mim),
        "missing_buses": sorted(set(PAD_BUSES) - buses.keys()),
        "missing_controls": sorted(FAULT_CONTROLS - controls.keys()),
        "controls": controls,
    }


def _verified_mesh(mesh: dict) -> bool:
    """Require measured clearance, contact readback and both fault controls."""
    checked = mesh.get("clearance_checked_nm", {})
    built = mesh.get("as_built", {})
    opened = mesh.get("opened_bank_03_vdd", {})
    bridged = mesh.get("bridged_mesh", {})
    return (
        set(checked) == SUPPLY_LAYERS
        and all(distance >= 2000 for distance in checked.values())
        and built.get("controller_contacts") == {"VDD": 2, "VSS": 3}
        and built.get("connected_supply_contacts") == 87
        and built.get("missing") == []
        and built.get("rails_bridged") is False
        and built.get("signal_contacts") == 2479
        and built.get("signal_faults") == []
        and opened
        == {
            **built,
            "connected_supply_contacts": 86,
            "missing": [["sw_bank_03", "vdd"]],
        }
        and bridged == {**built, "rails_bridged": True}
    )


def power_grid(record: dict, facts: dict, mesh: dict | None = None) -> dict:
    """Keep the pinned signal clearances and the later routed mesh evidence."""
    floor = record["floorplan"]
    joined = record["name_joined"]["nets"]
    clearance = {
        name: e["min_distance_um"] for name, e in record.get("clearance", {}).items()
    }
    sense_clear = set(clearance) == {"decoder", "oscillator"} and all(
        d > 0 for d in clearance.values()
    )
    corridors_kept = facts["min_bank_gap_nm"] >= SUPPLY_CORRIDOR_NM
    pinned = "not_routed" if {"vdd", "vss"} & set(joined) else "unverified"
    verdict = pinned
    if mesh is not None:
        verdict = (
            "pass"
            if _verified_mesh(mesh) and sense_clear and corridors_kept
            else "fail"
        )
    return {
        "verdict": verdict,
        "signal_record_verdict": pinned,
        "name_joined": joined,
        "reason": record["name_joined"]["reason"],
        "min_bank_gap_nm": facts["min_bank_gap_nm"],
        "supply_corridor_nm": SUPPLY_CORRIDOR_NM,
        "supply_corridor_kept": corridors_kept,
        "row_channel_nm": floor["row_channel_nm"],
        "sense_clearance_um": clearance,
        "sense_clearance_positive": sense_clear,
        "routed_mesh": mesh,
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
    classes = record.get("loading", {}).get("classes", {})
    within = sorted(
        n for n, c in classes.items() if 0 <= c["loading_pa"] <= c["allocation_pa"]
    )
    return {
        "verdict": "within"
        if set(within) == LOADING_CLASSES == classes.keys()
        else "miss",
        "within": within,
        "missed": sorted(n for n in classes if n not in within),
        "missing": sorted(LOADING_CLASSES - classes.keys()),
        "classes": {
            n: {
                "loading_pa": c["loading_pa"],
                "allocation_pa": c["allocation_pa"],
                "off_branches": c["worst"]["off_branches"],
            }
            for n, c in classes.items()
        },
    }


def validate(record: dict, case, witness: dict, mesh: dict | None = None) -> dict:
    """Every category with its verdict and evidence, and the inputs it rests on."""
    facts = geometry(record, case)
    checks = {
        "pin_entry": pin_entry(record),
        "connectivity": connectivity(record),
        "power_grid": power_grid(record, facts, mesh),
        "design_rules": design_rules(record),
        "parasitic_limits": parasitic_limits(record),
    }
    verdicts = {name: checks[name]["verdict"] for name in CATEGORIES}
    routed = verdicts["pin_entry"] == verdicts["connectivity"] == "pass"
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
        "verdicts": verdicts,
        "signals_verified": routed,
        "verified": routed
        and facts["sizes_match_case"]
        and facts["core_matches_case"]
        and not facts["outside_core"]
        and verdicts["power_grid"] == "pass"
        and verdicts["design_rules"] == "pass"
        and verdicts["parasitic_limits"] == "within",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("case", type=Path)
    parser.add_argument("--repo", default="2AMLogic/gf180-cryo-char")
    parser.add_argument("--commit", required=True, help="the record's pinned revision")
    parser.add_argument(
        "--power-grid", type=Path, help="the supplemental routed mesh measurement"
    )
    args = parser.parse_args()
    try:
        record = json.loads(args.record.read_text(encoding="utf-8"))
        case = load_case(args.case)
        mesh = (
            json.loads(args.power_grid.read_text(encoding="utf-8"))
            if args.power_grid
            else None
        )
    except (OSError, ValueError, InputError) as exc:
        parser.error(str(exc))
    digest = hashlib.sha256(args.record.read_bytes()).hexdigest()
    witness = {
        "repo": args.repo,
        "commit": args.commit,
        "record": args.record.name,
        "record_sha256": digest,
    }
    print(json.dumps(validate(record, case, witness, mesh), indent=2))


if __name__ == "__main__":
    main()
