"""The GF180 CryoChar routing record validated for Phase 4 (issue #10005).

The concrete integration witness of Epic #8890's Phase 4 is the selection
routing of 2AMLogic/gf180-cryo-char at the pinned revision. Its record is read
as data: every verdict names the evidence it rests on, and a category the
witness did not route is reported as such rather than passed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers import macro_packing_variants as fixtures

DATA = fixtures.ROOT / "benchmarks" / "macro-packing"
WITNESS = DATA / "routed" / "cryochar-witness"
RECORD, VALIDATION = WITNESS / "routing.json", WITNESS / "validation.json"
CASE = DATA / "gf180-case.json"
SCRIPT = fixtures.SCRIPTS / "validate_routed_witness.py"
COMMIT = "13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b"
RECORD_SHA256 = "148579e859aa5b22c66b9ecf53fb60e5af4d9cd0506d464b5a03b063921a4ea0"


def _validate(record: dict, case: Path = CASE) -> dict:
    import sys

    sys.path.insert(0, str(fixtures.SCRIPTS))
    import validate_routed_witness as validator
    import verify_macro_packing as oracle

    witness = {"commit": COMMIT, "record_sha256": RECORD_SHA256}
    return validator.validate(record, oracle.load_case(case), witness)


def _record() -> dict:
    return json.loads(RECORD.read_text())


def _mutate(path: list, value) -> dict:
    record = _record()
    at = record
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return record


def test_the_record_is_the_pinned_source_of_the_geometry_case():
    """The same bytes gave the 33 footprints of #8889's case and this validation."""
    digest = hashlib.sha256(RECORD.read_bytes()).hexdigest()
    assert digest == RECORD_SHA256
    source = json.loads(CASE.read_text())["source"]
    assert (source["commit"], source["sha256"]) == (COMMIT, digest)


def test_the_validation_replays_byte_for_byte():
    proc = fixtures.run(SCRIPT, RECORD, CASE, "--commit", COMMIT)
    assert proc.stdout == VALIDATION.read_text()


def test_each_category_names_its_verdict_and_its_evidence():
    doc = json.loads(VALIDATION.read_text())
    assert doc["verdicts"] == {
        "pin_entry": "pass",
        "connectivity": "pass",
        "power_grid": "not_routed",
        "design_rules": "pass",
        "parasitic_limits": "miss",
    }
    assert doc["routed"] is True
    geometry = doc["geometry"]
    assert (geometry["footprints"], geometry["sizes_match_case"]) == (33, True)
    assert geometry["occupied_area_nm2"] == 3_406_814_400_000
    assert geometry["open_fraction"] == 1_087_233_600_000 / 4_494_048_000_000
    assert (geometry["target_met"], geometry["outside_core"]) == (False, [])
    pin_entry = doc["checks"]["pin_entry"]
    assert (pin_entry["mim_nets"], pin_entry["pins_reached"]) == (8, 16)
    assert (pin_entry["pad_landings"], pin_entry["landings_span_the_fingers"]) == (
        9,
        True,
    )
    buses = doc["checks"]["connectivity"]["buses"]
    assert {b: e["pins_on_net"] for b, e in buses.items()}["F1"] == 30
    assert all(e["one_net"] for e in buses.values())
    assert doc["checks"]["connectivity"]["controls"] == {
        "cut_riser": 1,
        "trunk_short": 30,
    }
    grid = doc["checks"]["power_grid"]
    assert (grid["name_joined"], grid["supply_corridor_kept"]) == (
        ["vdd", "vss", "men<m>", "men_b<m>"],
        True,
    )
    assert grid["sense_clearance_um"] == {"decoder": 957.33, "oscillator": 497.89}
    rules = doc["checks"]["design_rules"]
    assert (rules["curated"]["status"], rules["curated"]["rules"]) == ("clean", 67)
    assert rules["native"]["density_rules_only"] is True
    assert rules["native"]["control"]["rules"] == {"M2.2a": 4, "M2.4": 1}
    parasitic = doc["checks"]["parasitic_limits"]
    assert (parasitic["within"], len(parasitic["missed"])) == (["ro"], 10)
    assert doc["witness"]["gds_sha256"] == _record()["files"]["gds_sha256"]


@pytest.mark.parametrize(
    ("record", "category", "verdict"),
    [
        (_mutate(["mim_reach", "F1_452", "pins", "S1"], False), "pin_entry", "fail"),
        (_mutate(["mim_reach", "F1_452"], {"pins": {"F1": True}}), "pin_entry", "fail"),
        (
            _mutate(
                ["probe"],
                ["bank 05: F1 must be reached through exactly one isolation switch"],
            ),
            "connectivity",
            "fail",
        ),
        (
            _mutate(["controls", "trunk_short", "probe_count"], 0),
            "connectivity",
            "fail",
        ),
        (
            _mutate(["connectivity", "buses", "F1", "pins_on_net"], 29),
            "connectivity",
            "fail",
        ),
        (_mutate(["drc", "curated", "status"], "violations"), "design_rules", "fail"),
        (_mutate(["drc", "native", "rule_counts", "M2.2a"], 1), "design_rules", "fail"),
        (_mutate(["drc", "native", "control", "rules"], {}), "design_rules", "fail"),
    ],
)
def test_a_fault_in_the_record_flips_its_category(record, category, verdict):
    assert _validate(record)["verdicts"][category] == verdict


def test_a_resized_footprint_is_reported_against_the_case(tmp_path):
    doc = json.loads(CASE.read_text())
    doc["footprints"]["00"]["width_nm"] += 1000
    case = tmp_path / "case.json"
    case.write_text(json.dumps(doc))
    geometry = _validate(_record(), case)["geometry"]
    assert (geometry["sizes_match_case"], geometry["declared_footprints"]) == (
        False,
        33,
    )


def test_a_routed_supply_grid_and_met_allocations_would_pass(tmp_path):
    record = _record()
    record["name_joined"]["nets"] = ["men<m>", "men_b<m>"]
    for entry in record["loading"]["classes"].values():
        entry["verdict"] = "within"
    verdicts = _validate(record)["verdicts"]
    assert (verdicts["power_grid"], verdicts["parasitic_limits"]) == ("pass", "within")
