"""Flexible groups in the macro-packing search and oracle (issue #9985, Phase 3).

A group declared ``flexible`` is placed and judged by the leaves of the
rectangle it takes, so two L-shaped groups interlock where a straight cut
cannot. Adjacent groups trade blocks through their alternatives, never a
fixed analog group's, and a placement row names its rectangle when two of a
group's share a size. The searches and every verdict here run the same
scripts a clean checkout runs, and the leaf geometry is recomputed from the
manifest, never from a search's own report.
"""

from __future__ import annotations

import json

import pytest

from helpers import macro_packing_variants as fixtures

INTERLOCK, NAMED = fixtures.INTERLOCK, fixtures.NAMED
box_of, gap, overlaps = fixtures.box_of, fixtures.gap, fixtures.overlaps
#: The interlock fixture's numbers: two L-shaped groups of 500 nm² in boxes of
#: 960 and 900 nm², and an analog pair of 128 nm² in a 16 x 8 nm box.
LEAF_AREA, BOX_AREA, CLEARANCE = 1128, 1988, 2


def _edit(rows: list[dict], **by_id: dict) -> list[dict]:
    """The rows with the given fields replaced on the named IDs."""
    return [
        dict(row, **by_id[row["id"]]) if row["id"] in by_id else row for row in rows
    ]


def _verdict(case, rows: list[dict], path) -> tuple[int, dict]:
    proc = fixtures.verify(case, fixtures.write_rows(path, rows, NAMED))
    return proc.returncode, json.loads(proc.stdout)


# --- interlocking -----------------------------------------------------------------


def test_flexible_groups_interlock_where_straight_cuts_miss(tmp_path):
    case = INTERLOCK / "interlock-case.json"
    witness = tmp_path / "interlock.csv"
    flexible = fixtures.search(case, "--work-limit", 64, "--csv", witness)
    assert flexible["outcome"] == "verified_geometry"
    assert flexible["variants"] == {
        "ana": "default",
        "ctl": "open_tl",
        "dll": "open_br",
    }
    assert flexible["verification"]["violations"] == []
    assert flexible["verification"]["occupied_area_nm2"] == LEAF_AREA
    assert flexible["verification"]["open_fraction"] == (1344 - LEAF_AREA) / 1344
    assert flexible["verification"]["target_met"] is True

    # The same oracle accepts the saved placement standalone, names and all.
    proc = fixtures.verify(case, witness)
    assert (proc.returncode, proc.stderr) == (0, "")
    assert json.loads(proc.stdout) == flexible["verification"]

    # The groups' boxes interlock while every leaf keeps the clearance.
    rows = fixtures.read_rows(witness)
    assert [row["variant"] for row in rows] == ["default", "open_tl", "open_br"]
    boxes = {row["id"]: box_of(row) for row in rows}
    assert overlaps(boxes["ctl"], boxes["dll"])
    assert overlaps(boxes["ana"], boxes["ctl"])
    leaves = fixtures.placed_leaves(fixtures.interlock(), rows)
    assert fixtures.worst_gap(leaves) == CLEARANCE

    # Sealed into rectangles, a straight cut cannot attain the target: the
    # boxes hold 1,988 nm² where the leaves hold 1,128, so every legal
    # arrangement leaves at least 860 / 1,988 = 43.3% open, above the 40% cap.
    sealed = fixtures.manifest(
        tmp_path / "sealed.json", fixtures.sealed(fixtures.interlock())
    )
    straight = fixtures.search(sealed, "--work-limit", 64)
    assert straight["verification"]["occupied_area_nm2"] == BOX_AREA
    enclosure = straight["verification"]["enclosing_area_nm2"]
    assert enclosure >= BOX_AREA
    assert (enclosure - LEAF_AREA) / enclosure > 0.4

    # A core the interlock fills leaves a straight cut no room at all.
    snug = fixtures.search(INTERLOCK / "snug-case.json", "--work-limit", 64)
    assert (snug["outcome"], snug["verification"]["target_met"]) == (
        "verified_geometry",
        True,
    )
    assert snug["verification"]["bbox_nm"] == [0, 0, 42, 32]
    tight = fixtures.manifest(
        tmp_path / "tight.json", fixtures.sealed(fixtures.interlock("snug"))
    )
    proof = fixtures.search(tight, "--work-limit", 64)
    assert (proof["outcome"], proof["proof"]) == (
        "proven_infeasible",
        "footprint area exceeds core area",
    )


def test_leaves_answer_for_the_core_and_the_keepouts(tmp_path):
    doc = fixtures.interlock()
    doc["regions_nm"] = {"guard": [34, 0, 62, 22]}
    case = fixtures.manifest(tmp_path / "guard.json", doc)
    kept = fixtures.search(case, "--work-limit", 64, "--csv", tmp_path / "kept.csv")
    assert (kept["outcome"], kept["verification"]["violations"]) == (
        "verified_geometry",
        [],
    )
    rows = fixtures.read_rows(tmp_path / "kept.csv")
    assert fixtures.worst_gap(fixtures.placed_leaves(doc, rows)) == CLEARANCE

    # A leaf inside the keepout, or outside the core, is reported by name.
    for moved, kinds, by_leaf in (
        ({"ctl": {"x_nm": "30", "y_nm": "0"}}, ("reserved_region",) * 2, True),
        (
            {"ctl": {"x_nm": "40", "y_nm": "40"}},
            ("core_containment",) * 2,
            True,
        ),
        ({"ana": {"x_nm": "40", "y_nm": "4"}}, ("reserved_region",), False),
    ):
        code, verdict = _verdict(case, _edit(rows, **moved), tmp_path / "in.csv")
        named = [v for v in verdict["violations"] if v["kind"] in kinds]
        assert code == 1
        assert [v["kind"] for v in named] == list(kinds)
        assert {v["ids"][0] for v in named} == set(moved)
        # A flexible group's leaf is named; the analog pair is one rectangle.
        assert all(("leaf" in v) == by_leaf for v in named)


# --- exchanging blocks -------------------------------------------------------------


def test_adjacent_groups_exchange_blocks_but_never_a_fixed_one(tmp_path, monkeypatch):
    case = INTERLOCK / "exchange-case.json"
    result = fixtures.search(case, "--work-limit", 64, "--csv", tmp_path / "x.csv")
    assert result["outcome"] == "verified_geometry"
    assert result["variants"] == {
        "ana": "default",
        "east": "east_row",
        "west": "west_row",
    }
    assert result["verification"]["target_met"] is True

    # With the default split a column and a row cannot both fit beside the
    # analog column; trading ``dd`` for ``db`` makes two rows of them.
    only = fixtures.interlock("exchange")
    for block in only["footprints"].values():
        block.pop("variants", None)
    stuck = fixtures.search(
        fixtures.manifest(tmp_path / "only.json", only), "--work-limit", 64
    )
    assert (stuck["outcome"], stuck["verification"]) == ("budget_exhausted", None)

    # Only the assignments holding every leaf exactly once are searched: the
    # one that would take a leaf of the analog column never is.
    doc = fixtures.interlock("exchange")
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_hierarchy as hierarchy
    import verify_macro_packing as verifier

    loaded = verifier.load_case(case)
    assert [plan.selection for plan in hierarchy.plans(loaded)] == [
        {"ana": "default", "east": "default", "west": "default"},
        {"ana": "default", "east": "east_row", "west": "west_row"},
    ]

    # The oracle refuses an inconsistent selection even where its geometry
    # is legal: a block doubled, a block lost, a fixed group's block taken.
    rows = fixtures.read_rows(tmp_path / "x.csv")
    for block, variant, bookkeeping in (
        (
            "east",
            "default",
            [
                {"kind": "duplicate_leaf", "ids": ["east", "west"], "leaf": "dd"},
                {"kind": "missing_leaf", "ids": ["west"], "leaf": "db"},
            ],
        ),
        (
            "west",
            "default",
            [
                {"kind": "duplicate_leaf", "ids": ["east", "west"], "leaf": "db"},
                {"kind": "missing_leaf", "ids": ["east"], "leaf": "dd"},
            ],
        ),
        (
            "west",
            "west_with_pa",
            [
                {"kind": "duplicate_leaf", "ids": ["east", "west"], "leaf": "db"},
                {"kind": "duplicate_leaf", "ids": ["ana", "west"], "leaf": "pa"},
                {"kind": "duplicate_leaf", "ids": ["ana", "west"], "leaf": "pb"},
                {"kind": "missing_leaf", "ids": ["east"], "leaf": "dd"},
            ],
        ),
    ):
        shape = next(s for s in fixtures.shapes(doc, block) if s["name"] == variant)
        code, verdict = _verdict(
            case,
            _edit(
                rows,
                **{
                    block: {
                        "variant": variant,
                        "width_nm": str(shape["width_nm"]),
                        "height_nm": str(shape["height_nm"]),
                    }
                },
            ),
            tmp_path / f"{block}-{variant}.csv",
        )
        assert code == 1
        assert [v for v in verdict["violations"] if v["kind"].endswith("_leaf")] == (
            bookkeeping
        )

    # The analog column is one rectangle: never resized, never moved.
    for fields, kind in (
        ({"width_nm": "64"}, "dimension_mismatch"),
        ({"width_nm": "64", "height_nm": "30"}, "orientation_changed"),
        ({"x_nm": "34"}, "fixed_position"),
    ):
        code, verdict = _verdict(case, _edit(rows, ana=fields), tmp_path / "ana.csv")
        assert code == 1
        assert any(
            v["kind"] == kind and v["ids"] == ["ana"] for v in verdict["violations"]
        )


@pytest.mark.parametrize(
    ("sealed", "east_variant", "missing", "extra"),
    [
        ("west", "default", "db", "dd"),  # West trades alone.
        ("west", "east_row", "db", "dd"),  # Both trade, but west must keep db.
        ("east", "east_row", "dd", "db"),  # Both trade, but east must keep dd.
    ],
)
def test_sealed_group_cannot_take_part_in_an_exchange(
    tmp_path, monkeypatch, sealed, east_variant, missing, extra
):
    doc = fixtures.interlock("exchange")
    del doc["footprints"][sealed]["flexible"]
    case = fixtures.manifest(tmp_path / "mixed.json", doc)
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_hierarchy as hierarchy
    import verify_macro_packing as verifier

    assert [plan.selection for plan in hierarchy.plans(verifier.load_case(case))] == [
        {"ana": "default", "east": "default", "west": "default"}
    ]

    # West and east both fit as rows. Reject the sealed group's exchange even
    # when its partner trades back and the global inventory balances.
    rows = [
        dict(id="ana", x_nm=68, y_nm=0, width_nm=30, height_nm=64, variant="default"),
        dict(
            id="east", x_nm=0, y_nm=0, width_nm=64, height_nm=30, variant=east_variant
        ),
        dict(id="west", x_nm=0, y_nm=34, width_nm=64, height_nm=30, variant="west_row"),
    ]
    code, verdict = _verdict(case, rows, tmp_path / "x.csv")
    assert code == 1
    assert {(v["kind"], v["leaf"]) for v in verdict["violations"]} == {
        ("missing_leaf", missing),
        ("duplicate_leaf", extra),
    }


# --- naming the rectangle ----------------------------------------------------------


def test_search_rows_verify_reseed_and_round_trip(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import search_macro_packing as floorplan
    import verify_macro_packing as oracle

    case = oracle.load_case(INTERLOCK / "interlock-case.json")
    result = floorplan.search(case, seed=9278, work_limit=64)
    assert oracle.verify(case, result.rows) == result.verification
    replay = floorplan.search(case, seed=9278, work_limit=0, initial=result.rows)
    assert replay.best_trial == 0
    assert replay.rows == result.rows

    witness = tmp_path / "placement.csv"
    fixtures.search(
        INTERLOCK / "interlock-case.json", "--work-limit", 64, "--csv", witness
    )
    rows = oracle.load_placement(witness)
    assert rows == result.rows
    assert floorplan.placement_csv(rows).encode() == witness.read_bytes()


@pytest.mark.parametrize("name", [" open_tl ", "open\rtl"])
def test_variant_names_round_trip_verbatim_through_cli(tmp_path, name):
    doc = fixtures.interlock()
    doc["footprints"]["ctl"]["variants"][0]["name"] = name
    case = fixtures.manifest(tmp_path / "case.json", doc)
    witness = tmp_path / "placement.csv"
    result = fixtures.search(case, "--work-limit", 64, "--csv", witness)
    assert result["variants"]["ctl"] == name
    checked = fixtures.verify(case, witness)
    assert checked.returncode == 0, checked.stdout or checked.stderr
    assert json.loads(checked.stdout) == result["verification"]


def test_a_named_row_selects_between_rectangles_of_one_size(tmp_path):
    case = INTERLOCK / "interlock-case.json"
    result = fixtures.search(case, "--work-limit", 64, "--csv", tmp_path / "named.csv")
    rows = fixtures.read_rows(tmp_path / "named.csv")
    # ``ctl``'s two rectangles share a size and differ only by the notch.
    assert {row["variant"] for row in rows} == {"default", "open_tl", "open_br"}
    code, verdict = _verdict(
        case, _edit(rows, ctl={"variant": "default"}), tmp_path / "swapped.csv"
    )
    assert code == 1
    assert [
        (v["ids"], v["leaves"], v["measured_nm"])
        for v in verdict["violations"]
        if v["kind"] == "clearance"
    ] == [(["ana", "ctl"], [None, "cap"], -8), (["ctl", "dll"], ["cap", "inv"], -10)]
    # A row without the column takes the first rectangle of its size.
    plain = fixtures.write_rows(
        tmp_path / "plain.csv",
        [{k: v for k, v in r.items() if k != "variant"} for r in rows],
    )
    unnamed = json.loads(fixtures.verify(case, plain).stdout)
    assert unnamed["geometry_legal"] is False
    assert result["verification"]["geometry_legal"] is True


def test_seed_resolves_named_and_blank_variant_fields_per_row(tmp_path):
    case = INTERLOCK / "interlock-case.json"
    witness = tmp_path / "named.csv"
    original = fixtures.search(case, "--work-limit", 64, "--csv", witness)
    rows = fixtures.read_rows(witness)
    fixtures.write_rows(witness, _edit(rows, ana={"variant": ""}), NAMED)
    assert fixtures.verify(case, witness).returncode == 0
    seeded = fixtures.search(case, "--initial", witness, "--work-limit", 0)
    assert seeded["best_trial"] == 0
    for field in ("verification", "placement", "variants"):
        assert seeded[field] == original[field]
    # Omitting an ambiguous name selects the first declared shape of its size.
    fixtures.write_rows(witness, _edit(rows, ctl={"variant": ""}), NAMED)
    assert fixtures.verify(case, witness).returncode == 1
    assert (
        fixtures.search(case, "--initial", witness, "--work-limit", 0)["placement"]
        is None
    )


@pytest.mark.parametrize("vertical", [False, True])
@pytest.mark.parametrize("obstacle", ["keepout", "movable"])
def test_slide_uses_each_leafs_own_distance_to_a_blocker(
    monkeypatch, vertical, obstacle
):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    def rect(x0, y0, x1, y1):
        return oracle.Rect(y0, x0, y1, x1) if vertical else oracle.Rect(x0, y0, x1, y1)

    def block(name, box, **kwargs):
        return oracle.Footprint(
            name, "block", box.x1 - box.x0, box.y1 - box.y0, **kwargs
        )

    def place(fp, box):
        return oracle.Placement(fp.id, box.x0, box.y0, fp.width, fp.height)

    core = rect(0, 0, 34, 20)
    group = block(
        "group",
        rect(0, 0, 30, 20),
        flexible=True,
        leaves=(
            oracle.Leaf("a", rect(0, 0, 10, 10)),
            oracle.Leaf("b", rect(20, 10, 30, 20)),
        ),
    )
    guard = rect(16, 10, 20, 20)
    footprints = {group.id: group}
    rows = [place(group, rect(4, 0, 34, 20))]
    regions = {}
    if obstacle == "keepout":
        regions["guard"] = guard
    else:
        footprints["guard"] = block("guard", guard)
        rows.append(place(footprints["guard"], guard))
    case = oracle.Case("slide", core, regions, 2, (1, 1), footprints)
    assert oracle.verify(case, rows)["geometry_legal"]
    slid = refine.slide(case, rows, vertical)
    assert slid[0] == place(group, rect(2, 0, 32, 20))
    assert oracle.verify(case, slid)["geometry_legal"]


def test_a_row_naming_no_declared_rectangle_is_rejected(tmp_path):
    case = INTERLOCK / "interlock-case.json"
    fixtures.search(case, "--work-limit", 64, "--csv", tmp_path / "named.csv")
    rows = fixtures.read_rows(tmp_path / "named.csv")
    for edit, violation in (
        (
            {"variant": "open_bl"},
            {"kind": "unknown_variant", "ids": ["ctl"], "variant": "open_bl"},
        ),
        (
            {"variant": "open_tl", "height_nm": "30"},
            {
                "kind": "dimension_mismatch",
                "ids": ["ctl"],
                "declared_nm": [30, 32],
                "placed_nm": [30, 30],
            },
        ),
    ):
        code, verdict = _verdict(case, _edit(rows, ctl=edit), tmp_path / "edit.csv")
        assert (code, violation in verdict["violations"]) == (1, True)


def test_the_variant_column_is_the_only_extra_one(tmp_path):
    case = INTERLOCK / "interlock-case.json"
    fixtures.search(case, "--work-limit", 64, "--csv", tmp_path / "named.csv")
    lines = (tmp_path / "named.csv").read_text().splitlines()
    for header in (
        "id,x_nm,y_nm,width_nm,height_nm,shape",
        "id,x_nm,y_nm,variant,width_nm,height_nm",
    ):
        odd = tmp_path / "odd.csv"
        odd.write_text("\n".join([header, *lines[1:]]) + "\n")
        proc = fixtures.verify(case, odd)
        assert (proc.returncode, proc.stdout) == (2, "")
        error = json.loads(proc.stderr)["error"]
        assert (error["code"], error["command"]) == (
            "invalid_csv",
            "verify_macro_packing",
        )


# --- declarations that cannot be evaluated -----------------------------------------


@pytest.mark.parametrize(
    ("mutate", "code", "message"),
    [
        (
            lambda d: d["footprints"]["ctl"].update(flexible="yes"),
            "invalid_flexible",
            "true or false",
        ),
        (
            lambda d: d["footprints"]["ctl"]["variants"][0].pop("leaves"),
            "invalid_flexible",
            "declares no leaves",
        ),
        (
            lambda d: d["footprints"]["dll"]["variants"][0].update(
                orientations=["rotate_90"]
            ),
            "invalid_orientations",
            "other than",
        ),
    ],
    ids=["not a flag", "rectangle without leaves", "quarter turn"],
)
def test_flexible_declarations_give_no_verdict(tmp_path, mutate, code, message):
    doc = fixtures.interlock()
    mutate(doc)
    proc = fixtures.verify(
        fixtures.manifest(tmp_path / "bad.json", doc), tmp_path / "none.csv"
    )
    assert (proc.returncode, proc.stdout) == (2, "")
    error = json.loads(proc.stderr)["error"]
    assert (error["code"], error["command"]) == (code, "verify_macro_packing")
    assert message in error["message"]
