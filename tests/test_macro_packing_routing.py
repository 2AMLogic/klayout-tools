"""Routing space in the macro-packing search and oracle (issue #10004, Phase 4).

A case declares the space a router needs: a channel between two footprints,
a reserved corridor and the sides a pin may be reached from. The dense
arrangement that blocks them is rejected where the same rows stand without
the declaration, and the search retains a legal alternative. Every verdict
here runs the scripts a clean checkout runs, and each pin's window is
recomputed from the manifest and the row's orientation, never from a
search's own report.
"""

from __future__ import annotations

import json

import pytest

from helpers import macro_packing_variants as fixtures

SPACE, NAMED = fixtures.SPACE, fixtures.NAMED
CASE, DENSE = SPACE / "dense-case.json", SPACE / "dense-placement.csv"
gap, overlaps, box_of = fixtures.gap, fixtures.overlaps, fixtures.box_of
#: ``dig`` and ``ana`` across the pad's breakout stripe, ``dig`` under
#: ``ana``'s pin and the two caps 1 nm apart where the bus needs 6 nm.
DENSE_ROWS = [
    dict(id="pad", x_nm=0, y_nm=0, width_nm=4, height_nm=4, variant="default"),
    dict(id="dig", x_nm=0, y_nm=5, width_nm=10, height_nm=10, variant="default"),
    dict(id="ana", x_nm=0, y_nm=16, width_nm=10, height_nm=10, variant="default"),
    dict(id="pa", x_nm=11, y_nm=0, width_nm=6, height_nm=6, variant="default"),
    dict(id="pb", x_nm=11, y_nm=7, width_nm=6, height_nm=6, variant="default"),
]
#: The same blocks with ``dig`` over ``ana`` and the caps 6 nm apart.
RAISED_ROWS = [
    DENSE_ROWS[0],
    dict(id="ana", x_nm=5, y_nm=5, width_nm=10, height_nm=10, variant="default"),
    dict(id="dig", x_nm=5, y_nm=16, width_nm=10, height_nm=10, variant="default"),
    dict(id="pa", x_nm=16, y_nm=0, width_nm=6, height_nm=6, variant="default"),
    dict(id="pb", x_nm=28, y_nm=0, width_nm=6, height_nm=6, variant="default"),
]
STRIPES = [
    {
        "kind": "reserved_corridor",
        "ids": ["ana"],
        "measured_nm": -4,
        "required_nm": 0,
        "corridor": "stripe",
    },
    {
        "kind": "reserved_corridor",
        "ids": ["dig"],
        "measured_nm": -4,
        "required_nm": 0,
        "corridor": "stripe",
    },
]
BUS = {
    "kind": "channel",
    "ids": ["pa", "pb"],
    "measured_nm": 1,
    "required_nm": 6,
    "channel": "bus",
}


def _edit(rows: list[dict], **by_id: dict) -> list[dict]:
    """The rows with the given fields replaced on the named IDs."""
    return [
        dict(row, **by_id[row["id"]]) if row["id"] in by_id else row for row in rows
    ]


def _verdict(case, rows: list[dict], path) -> tuple[int, dict]:
    proc = fixtures.verify(case, fixtures.write_rows(path, rows, NAMED))
    return proc.returncode, json.loads(proc.stdout)


def _window(doc: dict, row: dict, depth: int = 3) -> tuple[str, tuple[int, ...]]:
    """``ana``'s pin window where its row places it: the declared side and
    offset, flipped by the rectangle's orientation, then translated."""
    shape = next(s for s in fixtures.shapes(doc, "ana") if s["name"] == row["variant"])
    port = shape["ports"][0]
    turn = fixtures.signs(shape.get("orientations", ["none"])[0])
    px = shape["width_nm"] - port["x_nm"] if turn[0] < 0 else port["x_nm"]
    py = shape["height_nm"] - port["y_nm"] if turn[1] < 0 else port["y_nm"]
    x, y = int(row["x_nm"]), int(row["y_nm"])
    if turn[1] < 0:
        return "top", (x + px - depth, y + py, x + px + depth, y + py + depth)
    return "bottom", (x + px - depth, y + py - depth, x + px + depth, y + py)


def _unrouted(path, **changes) -> object:
    doc = fixtures.unrouted(fixtures.space())
    doc.update(changes)
    return fixtures.manifest(path, doc)


# --- the dense arrangement and the legal alternative --------------------------------


def test_dense_rows_block_a_channel_a_corridor_and_a_pin(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import verify_macro_packing as oracle

    doc = fixtures.space()
    case = oracle.load_case(CASE)
    rows = oracle.load_placement(DENSE)
    rejected = oracle.verify(case, rows)
    assert (rejected["geometry_legal"], rejected["target_met"]) == (False, False)
    assert rejected["violations"] == [
        BUS,
        *STRIPES,
        {"kind": "pin_access", "ids": ["ana"], "port": "out", "sides": ["bottom"]},
    ]
    proc = fixtures.verify(CASE, DENSE)
    assert (proc.returncode, json.loads(proc.stdout)) == (1, rejected)

    # The same rows stand where no routing space is declared.
    plain = oracle.load_case(_unrouted(tmp_path / "plain.json"))
    accepted = oracle.verify(plain, rows)
    assert (accepted["geometry_legal"], accepted["target_met"]) == (True, True)
    assert accepted["open_fraction"] == 154 / 442
    assert not plain.routing

    # Each rule answers for itself: keep one declaration, lose the others.
    for keep, kinds in (
        ("channels", {"channel"}),
        ("corridors_nm", {"reserved_corridor"}),
        ("access_nm", {"pin_access"}),
    ):
        doc = fixtures.space()
        doc["routing"] = {keep: doc["routing"][keep]}
        if keep != "access_nm":
            for shape in fixtures.shapes(doc, "ana"):
                shape["ports"][0].pop("access_sides")
        partial = oracle.verify(
            oracle.load_case(fixtures.manifest(tmp_path / f"{keep}.json", doc)), rows
        )
        assert {v["kind"] for v in partial["violations"]} == kinds


def test_search_retains_a_legal_alternative_and_rejects_the_dense_one(tmp_path):
    witness = tmp_path / "legal.csv"
    result = fixtures.search(CASE, "--work-limit", 64, "--csv", witness)
    assert (result["outcome"], result["verification"]["violations"]) == (
        "verified_geometry",
        [],
    )
    assert result["verification"]["target_met"] is True
    checked = fixtures.verify(CASE, witness)
    assert (checked.returncode, json.loads(checked.stdout)) == (
        0,
        result["verification"],
    )

    # Read back from the manifest and the witness alone: the caps keep their
    # channel, nothing crosses the stripe and the pin's window lies open.
    doc = fixtures.space()
    rows = fixtures.read_rows(witness)
    boxes = {row["id"]: box_of(row) for row in rows}
    assert gap(boxes["pa"], boxes["pb"]) >= 6
    assert not any(overlaps(box, (0, 4, 4, 30)) for box in boxes.values())
    pin = next(r for r in rows if r["id"] == "ana")
    side, window = _window(doc, pin)
    assert (result["variants"]["ana"], pin["variant"], side) == ("up", "up", "top")
    others = [box for name, box in boxes.items() if name != "ana"]
    assert 0 <= window[1] and window[3] <= 30
    assert not any(overlaps(window, box) for box in others)

    # Searched without the declaration, the same case packs into one row
    # that the declaration then rejects: the pin faces the core edge and
    # the caps sit 1 nm apart.
    loose = fixtures.search(
        _unrouted(tmp_path / "plain.json"), "--work-limit", 64, "--csv", witness
    )
    assert (
        loose["verification"]["enclosing_area_nm2"]
        < result["verification"]["enclosing_area_nm2"]
    )
    dense = fixtures.verify(CASE, witness)
    assert dense.returncode == 1
    assert {v["kind"] for v in json.loads(dense.stdout)["violations"]} == {
        "channel",
        "pin_access",
    }


# --- variant and transform controls --------------------------------------------------


def test_the_window_follows_the_placed_orientation(tmp_path):
    # ``dig`` under ``ana``: the default pin is blocked; drawn the same but
    # placed mirror_y, the pin lands on top and stands.
    code, verdict = _verdict(
        CASE, _edit(DENSE_ROWS, ana={"variant": "up"}), tmp_path / "up.csv"
    )
    assert (code, verdict["violations"]) == (1, [BUS, *STRIPES])
    # ``dig`` over ``ana``: the reverse.
    code, verdict = _verdict(CASE, RAISED_ROWS, tmp_path / "default.csv")
    assert (code, verdict["violations"]) == (0, [])
    code, verdict = _verdict(
        CASE, _edit(RAISED_ROWS, ana={"variant": "up"}), tmp_path / "up.csv"
    )
    assert (code, verdict["violations"]) == (
        1,
        [{"kind": "pin_access", "ids": ["ana"], "port": "out", "sides": ["top"]}],
    )


def test_search_selects_the_rectangle_whose_placed_pin_is_reachable(tmp_path):
    doc = fixtures.space()
    doc["routing"] = {"access_nm": 3}
    doc["target"] = {"open_fraction_max": [3, 4]}
    doc["fixed_nm"] = {"pad": [0, 0], "dig": [5, 0], "ana": [5, 11]}
    result = fixtures.search(
        fixtures.manifest(tmp_path / "pinned.json", doc), "--work-limit", 8
    )
    assert result["variants"]["ana"] == "up"
    assert (result["outcome"], result["verification"]["violations"]) == (
        "verified_geometry",
        [],
    )
    assert result["pins"] == []
    # Without the mirrored rectangle the pin is blocked wherever the caps go.
    del doc["footprints"]["ana"]["variants"]
    only = fixtures.search(
        fixtures.manifest(tmp_path / "only.json", doc), "--work-limit", 8
    )
    assert (only["outcome"], only["placement"], only["candidates"]) == (
        "budget_exhausted",
        None,
        [],
    )


#: ``dig`` under ``ana`` without the stripe, the caps side by side.
UNDER_ROWS = _edit(
    RAISED_ROWS,
    ana={"x_nm": 0, "y_nm": 16},
    dig={"x_nm": 0, "y_nm": 5},
    pb={"x_nm": 23},
)


@pytest.mark.parametrize(
    ("sides", "rows", "blocked"),
    [
        (["bottom", "right"], UNDER_ROWS, False),
        (["right"], UNDER_ROWS, False),
        (["top"], UNDER_ROWS, False),
        (["bottom"], UNDER_ROWS, True),
        (["bottom"], RAISED_ROWS, False),
        (["top"], RAISED_ROWS, True),
    ],
)
def test_a_pin_needs_one_permitted_side_open(tmp_path, sides, rows, blocked):
    doc = fixtures.space()
    del doc["footprints"]["ana"]["variants"]
    doc["footprints"]["ana"]["ports"][0]["access_sides"] = sides
    doc["routing"] = {"access_nm": 3}
    case = fixtures.manifest(tmp_path / "sides.json", doc)
    code, verdict = _verdict(case, rows, tmp_path / "sides.csv")
    assert code == (1 if blocked else 0)
    assert verdict["violations"] == (
        [{"kind": "pin_access", "ids": ["ana"], "port": "out", "sides": sides}]
        if blocked
        else []
    )


def test_only_footprints_and_reserved_regions_close_a_window(tmp_path):
    doc = fixtures.space()
    del doc["footprints"]["ana"]["variants"]
    doc["routing"]["corridors_nm"]["over"] = [7, 2, 13, 5]
    corridor = fixtures.manifest(tmp_path / "corridor.json", doc)
    assert _verdict(corridor, RAISED_ROWS, tmp_path / "raised.csv")[0] == 0
    del doc["routing"]["corridors_nm"]["over"]
    doc["regions_nm"] = {"guard": [7, 2, 13, 5]}
    region = fixtures.manifest(tmp_path / "region.json", doc)
    code, verdict = _verdict(region, RAISED_ROWS, tmp_path / "raised.csv")
    assert code == 1
    assert [v for v in verdict["violations"] if v["kind"] == "pin_access"] == [
        {"kind": "pin_access", "ids": ["ana"], "port": "out", "sides": ["bottom"]}
    ]


# --- outcomes stay distinct --------------------------------------------------


def _rail(path, core, corridor) -> object:
    doc = {
        "schema_version": 1,
        "case_id": "rail",
        "units": "nm",
        "core_nm": core,
        "regions_nm": {},
        "clearance_nm": 1,
        "target": {"open_fraction_max": [1, 1]},
        "footprints": {"a": {"kind": "block", "width_nm": 6, "height_nm": 6}},
    }
    if corridor:
        doc["routing"] = {"corridors_nm": {"rail": corridor}}
    return fixtures.manifest(path, doc)


def test_corridors_join_the_area_proof_and_the_outcomes_stay_distinct(tmp_path):
    # 36 nm² of block and 50 nm² of rail cannot share a 64 nm² core.
    tight = fixtures.search(
        _rail(tmp_path / "tight.json", [0, 0, 8, 8], [0, 0, 8, 5]), "--work-limit", 4
    )
    assert (tight["outcome"], tight["proof"], tight["placement"]) == (
        "proven_infeasible",
        "footprint and corridor area exceeds core area",
        None,
    )
    # 86 nm² fit 100 nm² on paper, yet no site clears the rail: a search
    # that found nothing, not a proof.
    stuck = fixtures.search(
        _rail(tmp_path / "stuck.json", [0, 0, 10, 10], [0, 0, 10, 5]), "--work-limit", 4
    )
    assert (stuck["outcome"], stuck["proof"], stuck["placement"]) == (
        "budget_exhausted",
        None,
        None,
    )
    # Above the rail, touching it.
    room = fixtures.search(
        _rail(tmp_path / "room.json", [0, 0, 12, 12], [0, 0, 12, 5]), "--work-limit", 4
    )
    assert (room["outcome"], room["verification"]["bbox_nm"]) == (
        "verified_geometry",
        [0, 5, 6, 11],
    )
    # The proof is the corridors': without them the tight core holds the block.
    plain = fixtures.search(
        _rail(tmp_path / "plain.json", [0, 0, 8, 8], None), "--work-limit", 4
    )
    assert (plain["outcome"], plain["proof"]) == ("verified_geometry", None)


# --- malformed declarations give no verdict -----------------------------------


@pytest.mark.parametrize(
    ("routing", "code", "message"),
    [
        ([], "invalid_routing", "routing must be an object"),
        ({"access_nm": 0}, "invalid_routing", "access_nm must be a positive integer"),
        ({"channel": []}, "invalid_routing", "no field 'channel'"),
        ({"access_nm": 3.5}, "invalid_routing", "access_nm must be a positive integer"),
        (
            {"corridors_nm": {"c": [0, 5, 4]}},
            "invalid_routing",
            "must be [x0, y0, x1, y1]",
        ),
        (
            {"corridors_nm": {"c": [0, 4, 44, 30]}},
            "invalid_routing",
            "lies outside the core",
        ),
        (
            {"channels": [{"name": "bus", "between": ["pa"], "clearance_nm": 6}]},
            "invalid_routing",
            "between must name two footprints",
        ),
        (
            {"channels": [{"name": "bus", "between": ["pa", "pa"], "clearance_nm": 6}]},
            "invalid_routing",
            "channels a footprint to itself",
        ),
        (
            {
                "channels": [
                    {"name": "bus", "between": ["pa", "nope"], "clearance_nm": 6}
                ]
            },
            "invalid_routing",
            "names unknown footprint 'nope'",
        ),
        (
            {
                "channels": [
                    {"name": "bus", "between": ["pa", "pb"], "clearance_nm": -1}
                ]
            },
            "invalid_routing",
            "clearance_nm must be >= 0",
        ),
        (
            {
                "channels": [
                    {"name": "bus", "between": ["pa", "pb"], "clearance_nm": 6},
                    {"name": "bus", "between": ["dig", "ana"], "clearance_nm": 2},
                ]
            },
            "invalid_routing",
            "repeats a channel name",
        ),
        (
            {"channels": [{"between": ["pa", "pb"], "clearance_nm": 6}]},
            "invalid_name",
            "name must be a non-empty string",
        ),
        (
            {"corridors_nm": {"c": [10, 10, 20, 20]}},
            "invalid_routing",
            "overlaps reserved region 'decoder'",
        ),
    ],
)
def test_malformed_routing_space_gives_no_verdict(tmp_path, routing, code, message):
    doc = fixtures.space()
    doc["regions_nm"] = {"decoder": [15, 15, 25, 25]}
    doc["routing"] = routing
    for shape in fixtures.shapes(doc, "ana"):
        shape["ports"][0].pop("access_sides")
    case = fixtures.manifest(tmp_path / "case.json", doc)
    proc = fixtures.verify(case, DENSE)
    assert (proc.returncode, proc.stdout) == (2, "")
    error = json.loads(proc.stderr)["error"]
    assert error["code"] == code
    assert message in error["message"]


@pytest.mark.parametrize(
    ("sides", "code"),
    [
        (["bottom", "bottom"], "invalid_ports"),
        (["side"], "invalid_ports"),
        ([], "invalid_ports"),
        ("bottom", "invalid_ports"),
        (["bottom"], "invalid_routing"),
    ],
)
def test_access_sides_are_validated_against_the_declared_depth(tmp_path, sides, code):
    doc = fixtures.space()
    doc["footprints"]["ana"]["ports"][0]["access_sides"] = sides
    del doc["footprints"]["ana"]["variants"]
    if code == "invalid_routing":
        del doc["routing"]["access_nm"]
    case = fixtures.manifest(tmp_path / "case.json", doc)
    proc = fixtures.verify(case, DENSE)
    assert (proc.returncode, proc.stdout) == (2, "")
    assert json.loads(proc.stderr)["error"]["code"] == code


def test_a_case_without_routing_space_has_an_empty_one(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import verify_macro_packing as oracle

    declared = oracle.load_case(CASE).routing
    assert declared.access == 3
    assert [(c.name, c.between, c.clearance) for c in declared.channels] == [
        ("bus", ("pa", "pb"), 6)
    ]
    assert declared.corridors == {"stripe": oracle.Rect(0, 4, 4, 30)}
    assert (declared.clearance("pb", "pa"), declared.clearance("pa", "dig")) == (
        6,
        None,
    )
    for earlier in (fixtures.CASE, fixtures.INTERLOCK / "interlock-case.json"):
        assert not oracle.load_case(earlier).routing
    assert not oracle.Case("bare", None, {}, 0, (1, 1), {}).routing


@pytest.mark.parametrize(
    "corridors",
    [
        {"stripe": [0, 4, 4, 30]},
        {"stripe": [0, 4, 4, 30], "overlap": [0, 6, 4, 8]},
    ],
)
def test_corridors_may_overlap_other_corridors(tmp_path, corridors):
    doc = fixtures.space()
    doc["routing"] = {"access_nm": 3, "corridors_nm": corridors}
    path = fixtures.manifest(tmp_path / "corridors.json", doc)
    code, verdict = _verdict(path, RAISED_ROWS, tmp_path / "raised.csv")
    assert (code, verdict["violations"]) == (0, [])
