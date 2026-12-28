"""A child's physical variants in the macro-packing search and oracle (#9395).

A child may declare several realizable rectangles. The parent search picks
one per child alongside placement, under the same work limit and the same
legality oracle as Phase 1, and a matched group stays one fixed rectangle
unless its author supplies alternatives.
"""

from __future__ import annotations

import csv
import json
from collections import Counter

import pytest

from helpers import macro_packing_variants as fixtures

CASE, VERIFY = fixtures.CASE, fixtures.VERIFY
manifest, search, verify = fixtures.manifest, fixtures.search, fixtures.verify


def test_parent_box_shrinks_with_a_wider_shorter_variant_than_the_default(tmp_path):
    wide = search(CASE, "--work-limit", 16)
    assert wide["outcome"] == "verified_geometry"
    assert wide["variants"] == {"pad": "default", "pair": "wide"}
    assert wide["orientations"] == {"pad": "rotate_180", "pair": "mirror_x"}
    assert wide["verification"]["violations"] == []
    assert wide["verification"]["enclosing_area_nm2"] == 4000
    assert wide["verification"]["open_fraction"] == 0.35
    assert wide["verification"]["target_met"] is True

    flat = search(fixtures.without_variants(tmp_path / "flat.json"), "--work-limit", 16)
    assert flat["outcome"] == "budget_exhausted"
    assert flat["variants"] == {"pad": "default", "pair": "default"}
    assert flat["verification"]["enclosing_area_nm2"] == 6400
    assert flat["verification"]["target_met"] is False
    assert (
        wide["verification"]["enclosing_area_nm2"]
        < flat["verification"]["enclosing_area_nm2"]
    )

    # The same oracle accepts the selected rectangles standalone.
    witness = tmp_path / "wide.csv"
    assert search(CASE, "--work-limit", 16, "--csv", witness) == wide
    proc = verify(CASE, witness)
    assert (proc.returncode, proc.stderr) == (0, "")
    assert json.loads(proc.stdout) == wide["verification"]
    rows = {row["id"]: row for row in csv.DictReader(witness.open())}
    assert list(rows["pair"]) == fixtures.HEADER
    assert (rows["pair"]["width_nm"], rows["pair"]["height_nm"]) == ("50", "20")
    assert (rows["pad"]["width_nm"], rows["pad"]["height_nm"]) == ("80", "20")


@pytest.mark.parametrize("flexible_pad", [False, True])
@pytest.mark.parametrize("omit_leaves", [False, True])
def test_sealed_variant_with_optional_leaf_geometry(
    tmp_path, flexible_pad, omit_leaves
):
    doc = fixtures.document()
    doc["core_nm"] = [0, 0, 100, 50]
    if omit_leaves:
        del doc["footprints"]["pair"]["variants"][0]["leaves"]
    if flexible_pad:
        doc["footprints"]["pad"].update(
            flexible=True, leaves=[{"id": "p", "rect_nm": [0, 0, 80, 20]}]
        )
    case = manifest(tmp_path / "case.json", doc)
    witness = tmp_path / "wide.csv"
    result = search(case, "--work-limit", 16, "--csv", witness)
    assert result["variants"] == {"pad": "default", "pair": "wide"}
    verdict = verify(case, witness)
    assert verdict.returncode == 0
    assert json.loads(verdict.stdout) == result["verification"]


def test_explicitly_empty_sealed_inventory_drops_its_default_leaves(tmp_path):
    doc = fixtures.document()
    doc["core_nm"] = [0, 0, 100, 50]
    doc["footprints"]["pad"].update(
        flexible=True, leaves=[{"id": "p", "rect_nm": [0, 0, 80, 20]}]
    )
    doc["footprints"]["pair"]["variants"][0]["leaves"] = []
    case = manifest(tmp_path / "empty.json", doc)
    assert search(case, "--work-limit", 16)["placement"] is None
    witness = tmp_path / "empty.csv"
    witness.write_text(
        "id,x_nm,y_nm,width_nm,height_nm\npad,0,0,80,20\npair,0,30,50,20\n"
    )
    proc = verify(case, witness)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["violations"] == [
        dict(kind="missing_leaf", ids=["pair"], leaf=leaf) for leaf in ("m1", "m2")
    ]


@pytest.mark.parametrize("name", ["undeclared", "default"])
def test_named_seed_cannot_fall_back_to_a_different_variant(tmp_path, name):
    witness = tmp_path / "wide.csv"
    search(CASE, "--work-limit", 16, "--csv", witness)
    rows = fixtures.read_rows(witness)
    for row in rows:
        row["variant"] = name if row["id"] == "pair" else ""
    fixtures.write_rows(witness, rows, fixtures.NAMED)
    assert verify(CASE, witness).returncode == 1
    result = search(CASE, "--initial", witness, "--work-limit", 0)
    assert result["placement"] is None


def test_supplied_seed_seeds_the_assignment_whose_rectangles_it_carries(tmp_path):
    tall, wide = tmp_path / "tall.csv", tmp_path / "wide.csv"
    search(
        fixtures.without_variants(tmp_path / "flat.json"),
        "--work-limit",
        16,
        "--csv",
        tall,
    )
    search(CASE, "--work-limit", 16, "--csv", wide)
    seeded = search(CASE, "--initial", wide, "--work-limit", 0)
    assert (seeded["outcome"], seeded["best_trial"]) == ("verified_geometry", 0)
    assert seeded["verification"]["enclosing_area_nm2"] == 4000
    assert seeded["variants"] == {"pad": "default", "pair": "wide"}
    seeded = search(CASE, "--initial", tall, "--work-limit", 0)
    assert (seeded["outcome"], seeded["best_trial"]) == ("budget_exhausted", 0)
    assert seeded["verification"]["enclosing_area_nm2"] == 6400
    assert seeded["variants"] == {"pad": "default", "pair": "default"}


def test_matched_group_without_supplied_variants_is_never_reshaped(tmp_path):
    flat = fixtures.without_variants(tmp_path / "flat.json")
    doc = json.loads(flat.read_text())
    assert doc["footprints"]["pair"]["kind"] == "matched_group"
    witness = tmp_path / "flat.csv"
    result = search(flat, "--work-limit", 16, "--csv", witness)
    assert result["outcome"] == "budget_exhausted"
    assert result["variants"]["pair"] == "default"
    rows = list(csv.DictReader(witness.open()))
    pair = next(r for r in rows if r["id"] == "pair")
    assert (pair["width_nm"], pair["height_nm"]) == ("20", "50")

    # The oracle rejects the group at any rectangle its author did not supply.
    for placed, kind in (
        (("50", "20"), "orientation_changed"),
        (("30", "30"), "dimension_mismatch"),
    ):
        reshaped = tmp_path / f"{kind}.csv"
        edited = [
            dict(r, width_nm=placed[0], height_nm=placed[1]) if r["id"] == "pair" else r
            for r in rows
        ]
        with reshaped.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fixtures.HEADER)
            writer.writeheader()
            writer.writerows(edited)
        proc = verify(flat, reshaped)
        assert proc.returncode == 1
        verdict = json.loads(proc.stdout)
        assert verdict["geometry_legal"] is False
        assert verdict["violations"] == [
            {
                "kind": kind,
                "ids": ["pair"],
                "declared_nm": [20, 50],
                "placed_nm": [int(placed[0]), int(placed[1])],
            }
        ]


def test_quarter_turn_of_named_variant_with_square_default(tmp_path):
    doc = fixtures.document()
    doc["footprints"]["pair"]["width_nm"] = 50
    case = manifest(tmp_path / "case.json", doc)
    witness = tmp_path / "placement.csv"
    witness.write_text(
        "id,x_nm,y_nm,width_nm,height_nm,variant\n"
        "pad,0,0,80,20,default\npair,0,30,20,50,wide\n"
    )
    proc = verify(case, witness)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["violations"] == [
        dict(
            kind="orientation_changed",
            ids=["pair"],
            declared_nm=[50, 20],
            placed_nm=[20, 50],
        )
    ]


def test_variant_outcomes_classify_as_the_flat_search_does(tmp_path):
    unreachable = fixtures.document()
    unreachable["target"] = {"open_fraction_max": [1, 10]}
    missed = search(manifest(tmp_path / "miss.json", unreachable), "--work-limit", 16)
    assert missed["outcome"] == "budget_exhausted"
    assert missed["verification"]["target_met"] is False
    assert missed["variants"] == {"pad": "default", "pair": "wide"}
    assert missed["verification"]["enclosing_area_nm2"] == 4000

    tight = fixtures.document()
    tight["core_nm"] = [0, 0, 30, 30]
    proven = search(manifest(tmp_path / "proof.json", tight), "--work-limit", 16)
    assert proven["outcome"] == "proven_infeasible"
    assert proven["placement"] is None
    assert (proven["variants"], proven["pins"]) == (None, [])
    assert proven["proof"] == "footprint area exceeds core area"

    # Only a smaller variant fits where the default rectangles cannot.
    fits = {
        "schema_version": 1,
        "case_id": "fits",
        "core_nm": [0, 0, 15, 10],
        "regions_nm": {},
        "clearance_nm": 0,
        "target": {"open_fraction_max": [1, 5]},
        "footprints": {
            "a": {
                "kind": "leaf",
                "width_nm": 10,
                "height_nm": 10,
                "variants": [{"name": "small", "width_nm": 5, "height_nm": 5}],
            },
            "b": {"kind": "leaf", "width_nm": 10, "height_nm": 10},
        },
    }
    fits_path = manifest(tmp_path / "fits.json", fits)
    blocked = manifest(
        tmp_path / "blocked.json", dict(fits, regions_nm={"guard": fits["core_nm"]})
    )
    unplaced = search(blocked, "--work-limit", 0)
    assert (unplaced["outcome"], unplaced["proof"]) == ("budget_exhausted", None)
    rescued = search(fits_path, "--work-limit", 16)
    assert rescued["outcome"] == "verified_geometry"
    assert rescued["variants"] == {"a": "small", "b": "default"}
    assert rescued["verification"]["enclosing_area_nm2"] == 150
    del fits["footprints"]["a"]["variants"]
    still = search(manifest(tmp_path / "nofit.json", fits), "--work-limit", 16)
    assert still["outcome"] == "proven_infeasible"


@pytest.mark.parametrize("budget", [0, 64])
@pytest.mark.parametrize("corridor", [False, True])
def test_area_proof_covers_every_leaf_conserving_assignment(tmp_path, budget, corridor):
    def shape(*ids):
        return {
            "width_nm": 10 * len(ids),
            "height_nm": 10,
            "leaves": [
                {"id": leaf, "rect_nm": [10 * i, 0, 10 * (i + 1), 10]}
                for i, leaf in enumerate(ids)
            ],
        }

    doc = {
        "schema_version": 1,
        "case_id": "exchange",
        "core_nm": [0, 0, 20, 10],
        "clearance_nm": 0,
        "regions_nm": {},
        "target": {"open_fraction_max": [1, 5]},
        "footprints": {
            "west": dict(
                shape("a", "b"),
                kind="group",
                flexible=True,
                variants=[dict(shape("a"), name="give_b")],
            ),
            "east": dict(
                shape("c"),
                kind="group",
                flexible=True,
                variants=[dict(shape("c", "b"), name="take_b")],
            ),
        },
    }
    area = "footprint area"
    if corridor:
        doc["core_nm"] = [0, 0, 30, 10]
        control = search(manifest(tmp_path / "fits.json", doc), "--work-limit", budget)
        assert control["outcome"] == "verified_geometry"
        doc["routing"] = {"corridors_nm": {"rail": [0, 0, 1, 10]}}
        area = "footprint and corridor area"
    result = search(manifest(tmp_path / "case.json", doc), "--work-limit", budget)
    assert result["placement"] is None
    assert result["outcome"] == "proven_infeasible"
    assert (
        result["proof"] == f"{area} exceeds core area for every admissible assignment"
    )


def test_core_area_proof_measures_each_case_once(tmp_path, monkeypatch):
    """The driver takes the proof for the case and for each distinct
    assignment; the fixed search never repeats the sum, and a case without a
    core sums nothing."""
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_hierarchy as hierarchy
    import search_macro_packing as floorplan
    import verify_macro_packing as verifier

    measured = []
    covered_area = hierarchy.covered_area

    def counting(fp, variant):
        measured.append((fp.id, variant.name))
        return covered_area(fp, variant)

    monkeypatch.setattr(hierarchy, "covered_area", counting)

    def measure(doc, name):
        measured.clear()
        result = floorplan.search(
            verifier.load_case(manifest(tmp_path / name, doc)), seed=9278, work_limit=16
        )
        return result, Counter(measured)

    # Without variants the planner hands back the case itself: one sum.
    fixed = fixtures.document()
    del fixed["footprints"]["pair"]["variants"]
    result, calls = measure(fixed, "fixed.json")
    assert result.outcome == "budget_exhausted"
    assert calls == {("pad", "default"): 1, ("pair", "default"): 1}

    # Every declared rectangle once for the case, then each assignment's
    # rectangles once: an assignment is a case of one rectangle per footprint.
    # The default rectangles overrun the core, so only the second assignment
    # is searched and costs attempts.
    fits = {
        "schema_version": 1,
        "case_id": "fits",
        "core_nm": [0, 0, 15, 10],
        "regions_nm": {},
        "clearance_nm": 0,
        "target": {"open_fraction_max": [1, 5]},
        "footprints": {
            "a": {
                "kind": "leaf",
                "width_nm": 10,
                "height_nm": 10,
                "variants": [{"name": "small", "width_nm": 5, "height_nm": 5}],
            },
            "b": {"kind": "leaf", "width_nm": 10, "height_nm": 10},
        },
    }
    result, calls = measure(fits, "fits.json")
    assert (result.outcome, result.attempts_to_best) == ("verified_geometry", 0)
    assert result.plan.selection == {"a": "small", "b": "default"}
    assert calls == {("a", "default"): 3, ("a", "small"): 1, ("b", "default"): 3}

    # No core, no bound to compare against.
    open_case = fixtures.document()
    del open_case["core_nm"]
    open_case["aspect_ratio_range"] = ["1/3", "3"]
    result, calls = measure(open_case, "open.json")
    assert result.verification["geometry_legal"]
    assert calls == {}


def test_a_target_hit_outranks_a_denser_miss(tmp_path):
    """Two touching rectangles leave no open area; the tiny variant packs
    tighter but, holding 125 of 150 nm2, misses a 10% target."""
    dense = {
        "schema_version": 1,
        "case_id": "hit",
        "core_nm": [0, 0, 20, 20],
        "regions_nm": {},
        "clearance_nm": 0,
        "target": {"open_fraction_max": [1, 10]},
        "footprints": {
            "a": {"kind": "leaf", "width_nm": 10, "height_nm": 10},
            "b": {
                "kind": "leaf",
                "width_nm": 8,
                "height_nm": 10,
                "variants": [{"name": "tiny", "width_nm": 5, "height_nm": 5}],
            },
        },
    }
    result = search(manifest(tmp_path / "hit.json", dense), "--work-limit", 16)
    assert result["outcome"] == "verified_geometry"
    assert result["variants"] == {"a": "default", "b": "default"}
    assert result["verification"]["enclosing_area_nm2"] == 180


def test_pin_csv_offsets_cannot_score_a_variant(tmp_path):
    pins = tmp_path / "pins.csv"
    pins.write_text("net,id,pin,x_nm,y_nm\nn,pair,A,0,10\n")
    proc = fixtures.run(
        fixtures.SEARCH, CASE, "--pins", pins, "--work-limit", 0, check=False
    )
    assert proc.returncode == 2
    assert "not a variant's" in proc.stderr


# --- declarations that cannot be evaluated ---------------------------------------


def _invalid(tmp_path, doc: dict, code: str, message: str) -> None:
    proc = verify(manifest(tmp_path / "bad.json", doc), tmp_path / "none.csv")
    assert (proc.returncode, proc.stdout) == (2, "")
    error = json.loads(proc.stderr)["error"]
    assert (error["code"], error["command"]) == (code, "verify_macro_packing")
    assert message in error["message"]


def _wide(doc: dict) -> dict:
    """The matched group's declared ``wide`` variant."""
    return doc["footprints"]["pair"]["variants"][0]


@pytest.mark.parametrize(
    ("mutate", "code", "message"),
    [
        (
            lambda d: _wide(d).update(name="default"),
            "invalid_variants",
            "own rectangle",
        ),
        (
            lambda d: d["footprints"]["pair"]["variants"].append(dict(_wide(d))),
            "invalid_variants",
            "repeats",
        ),
        (lambda d: _wide(d).update(width_nm=0), "invalid_variants", "positive"),
        (lambda d: _wide(d)["ports"][0].update(x_nm=60), "invalid_ports", "outside"),
        (lambda d: _wide(d)["ports"][0].update(y_nm=60), "invalid_ports", "outside"),
        (lambda d: _wide(d)["ports"][0].update(y_nm=-5), "invalid_ports", "outside"),
        (
            lambda d: _wide(d)["ports"][0].update(x_nm=60, y_nm=60),
            "invalid_ports",
            "outside",
        ),
        (
            lambda d: _wide(d)["ports"][0].update(direction_deg=45),
            "invalid_ports",
            "direction_deg",
        ),
        (
            lambda d: _wide(d)["ports"].append(dict(_wide(d)["ports"][0])),
            "invalid_ports",
            "repeats",
        ),
        (
            lambda d: _wide(d)["leaves"][1].update(rect_nm=[0, 0, 60, 20]),
            "invalid_leaves",
            "outside",
        ),
        (
            lambda d: _wide(d)["leaves"][0].update(rect_nm=[0, 0, 0, 20]),
            "invalid_leaves",
            "x0 < x1",
        ),
        (lambda d: _wide(d)["layout"].pop("cell_name"), "invalid_layout", "cell_name"),
        (
            lambda d: _wide(d)["ports"].pop(),
            "invalid_pins",
            "'wide' of 'pair' declares no port 'B'",
        ),
        (
            lambda d: d["pins"].append({"net": "X", "block": "nope", "port": "A"}),
            "invalid_pins",
            "unknown footprint",
        ),
        (lambda d: d.update(pdk="sky130A"), "invalid_pdk", "object"),
    ],
    ids=[
        "reserved name",
        "repeated variant",
        "zero width",
        "port outside",
        "port above",
        "port below",
        "port outside on both axes",
        "diagonal port",
        "repeated port",
        "leaf outside",
        "empty leaf",
        "layout without cell",
        "pin missing on a variant",
        "pin on unknown block",
        "pdk not an object",
    ],
)
def test_invalid_variant_declarations_give_no_verdict(tmp_path, mutate, code, message):
    doc = fixtures.document()
    mutate(doc)
    _invalid(tmp_path, doc, code, message)
