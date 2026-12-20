"""The candidate set a macro-packing search exposes, and how the placer keeps
routing space (issue #10004, Phase 4).

Beside its best placement the search reports the next best distinct legal
ones for routed verification, under one bound and with the geometry oracle's
verdict alone. Each is replayed here from its own explicit coordinates and
rectangle names and re-verified, never trusted from the search's report.
The free-space placer and the slide are held to the oracle's reading of a
channel, a corridor and a pin's window: where the dense site is rejected,
the next site they choose stands.
"""

from __future__ import annotations

import json

import pytest

from helpers import macro_packing_variants as fixtures

SPACE, CASE = fixtures.SPACE, fixtures.SPACE / "dense-case.json"
overlaps = fixtures.overlaps
CANDIDATE_KEYS = {
    "attempts_to_best",
    "variants",
    "orientations",
    "placement",
    "verification",
    "pins",
}


def _rows(doc: dict, candidate: dict):
    """A candidate's rows, rebuilt from the manifest and its own report."""
    import verify_macro_packing as oracle

    rows = []
    for block, target in candidate["placement"]["target_bbox_um"].items():
        name = candidate["variants"][block]
        shape = next(s for s in fixtures.shapes(doc, block) if s["name"] == name)
        rows.append(
            oracle.Placement(
                block,
                round(target["x"] * 1000),
                round(target["y"] * 1000),
                shape["width_nm"],
                shape["height_nm"],
                name,
            )
        )
    return sorted(rows, key=lambda row: row.id)


# --- the bounded candidate set --------------------------------------------------------


def test_search_reports_a_bounded_set_of_distinct_legal_candidates(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import verify_macro_packing as oracle

    doc = fixtures.space()
    case = oracle.load_case(CASE)
    result = fixtures.search(CASE, "--work-limit", 64)
    assert (result["outcome"], result["candidate_limit"]) == ("verified_geometry", 8)
    kept = result["candidates"]
    assert len(kept) == 8
    assert len({json.dumps([c["variants"], c["placement"]]) for c in kept}) == len(kept)
    for candidate in kept:
        assert set(candidate) == CANDIDATE_KEYS
        verdict = oracle.verify(case, _rows(doc, candidate))
        assert (verdict["geometry_legal"], verdict) == (True, candidate["verification"])
    # A target hit outranks a denser miss, then the smaller box; the reported
    # placement is the first, and nothing claims a route.
    rank = [
        (not c["verification"]["target_met"], c["verification"]["enclosing_area_nm2"])
        for c in kept
    ]
    assert rank == sorted(rank) and rank[0][0] is False
    assert (kept[0]["placement"], kept[0]["variants"]) == (
        result["placement"],
        result["variants"],
    )
    assert kept[0]["verification"] == result["verification"]
    assert kept[0]["attempts_to_best"] >= result["best_trial"]
    assert {c["variants"]["ana"] for c in kept} == {"default", "up"}
    assert result["verification"]["bbox_nm"] == [0, 0, 22, 21]


def _two_squares(tmp_path, x, y):
    block = {"kind": "square", "width_nm": 1, "height_nm": 1}
    doc = {
        "schema_version": 1,
        "case_id": "large-offset",
        "core_nm": [x, y, x + 10, y + 10],
        "clearance_nm": 0,
        "regions_nm": {},
        "target": {"open_fraction_max": [1, 2]},
        "footprints": {"a": block, "b": block},
    }
    return fixtures.manifest(tmp_path / "case.json", doc)


def test_unreplayable_secondary_candidate_keeps_the_exact_winner(tmp_path):
    bottom = 10**16
    case = _two_squares(tmp_path, 0, bottom)
    witness = tmp_path / "winner.csv"
    result = fixtures.search(case, "--work-limit", 8, "--csv", witness)
    assert result["outcome"] == "verified_geometry"
    winner, other = result["candidates"]
    assert winner["placement"] == result["placement"]
    left = {"x": 0, "y": bottom // 1000}
    right = {"x": 0.001, "y": bottom // 1000}
    assert winner["placement"]["target_bbox_um"] == {"a": left, "b": right}
    assert other["placement"]["target_bbox_um"] == {"a": right, "b": left}
    assert json.loads(fixtures.verify(case, witness).stdout) == winner["verification"]


@pytest.mark.parametrize("limit", [0, 1, 8])
def test_inexact_seed_yields_to_a_replayable_winner(tmp_path, limit):
    left = 10**16
    case = _two_squares(tmp_path, left, 0)
    witness = tmp_path / "winner.csv"
    result = fixtures.search(
        case, "--work-limit", 8, "--candidates", limit, "--csv", witness
    )
    assert result["outcome"] == "verified_geometry"
    assert result["best_trial"] > 0
    targets = result["placement"]["target_bbox_um"].values()
    assert {(p["x"], p["y"]) for p in targets} == {
        (left // 1000, 0),
        (left // 1000, 0.001),
    }
    verified = fixtures.verify(case, witness)
    assert verified.returncode == 0
    assert json.loads(verified.stdout) == result["verification"]
    if limit:
        winner = result["candidates"][0]
        for key in ("placement", "variants", "verification"):
            assert winner[key] == result[key]
        assert winner["attempts_to_best"] == result["best_trial"]
    else:
        assert result["candidates"] == []


def test_only_inexact_seed_exhausts_the_budget(tmp_path):
    case = _two_squares(tmp_path, 10**16, 0)
    result = fixtures.search(case, "--work-limit", 0)
    assert result["outcome"] == "budget_exhausted"
    assert result["placement"] is result["verification"] is result["best_trial"] is None
    assert result["candidates"] == []


@pytest.mark.parametrize("limit", [0, 2])
def test_the_candidate_bound_is_the_operators_to_lower(limit):
    every = fixtures.search(CASE, "--work-limit", 64)["candidates"]
    fewer = fixtures.search(CASE, "--work-limit", 64, "--candidates", limit)
    assert (fewer["candidate_limit"], fewer["candidates"]) == (limit, every[:limit])
    above = fixtures.run(fixtures.SEARCH, CASE, "--candidates", 9, check=False)
    assert (above.returncode, above.stdout) == (2, "")


def test_a_search_with_nothing_legal_keeps_no_candidates(tmp_path):
    dense = fixtures.search(CASE, "--work-limit", 0)
    assert (dense["outcome"], dense["candidates"]) == ("budget_exhausted", [])
    doc = fixtures.space()
    doc["core_nm"] = [0, 0, 10, 10]
    doc["routing"]["corridors_nm"] = {"stripe": [0, 4, 4, 10]}
    proven = fixtures.search(fixtures.manifest(tmp_path / "tight.json", doc))
    assert (proven["outcome"], proven["candidates"]) == ("proven_infeasible", [])


# --- the placer and the slide keep the space -------------------------------


def _case(core, footprints, routing, fixed=None):
    import verify_macro_packing as oracle

    return oracle.Case(
        "space",
        oracle.Rect(*core),
        {},
        1,
        (1, 1),
        footprints,
        fixed or {},
        routing=routing,
    )


def _block(name, width, height, sides=()):
    import verify_macro_packing as oracle

    port = oracle.Port("p", width // 2, 0, (67, 20), access_sides=tuple(sides))
    return oracle.Footprint(
        name, "block", width, height, ("none",), ports=(port,) if sides else ()
    )


def _routing(**declared):
    import macro_packing_routing as routing

    return routing.Routing(**declared)


def _at(rows):
    return {row.id: (row.x, row.y) for row in rows}


def test_placer_and_slide_keep_a_placed_pins_window_open(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    core = (0, 0, 20, 16)
    pinned = _block("a", 6, 6, sides=("bottom",))
    loose = _block("b", 6, 6)
    anchors = [oracle.Placement("a", 4, 10, 6, 6)]
    window = (2, 5, 12, 10)

    # Nothing declared: ``b`` takes the best free corner, under ``a``'s pin.
    dense = _case(core, {"a": pinned, "b": loose}, _routing(), fixed={"a": (4, 10)})
    rows = refine.maxrects(dense, dense.core, anchors, ["b"], 0)
    assert _at(rows)["b"] == (0, 0)
    declared = _case(
        core, {"a": pinned, "b": loose}, _routing(access=5), fixed={"a": (4, 10)}
    )
    blocked = oracle.verify(declared, rows)
    assert [v["kind"] for v in blocked["violations"]] == ["pin_access"]

    # Declared: the next free rectangle stands, touching the window's edge,
    # and a slide stops a block at that edge and no closer.
    kept = refine.maxrects(declared, declared.core, anchors, ["b"], 0)
    assert _at(kept) == {"a": (4, 10), "b": (12, 0)}
    assert oracle.verify(declared, kept)["violations"] == []
    loose_rows = [anchors[0], oracle.Placement("b", 15, 0, 6, 6)]
    slid = refine.slide(declared, loose_rows, vertical=False)
    assert _at(slid) == {"a": (4, 10), "b": (12, 0)}
    assert oracle.verify(declared, slid)["violations"] == []
    assert not overlaps((12, 0, 18, 6), window)


def test_a_channel_widens_what_two_footprints_keep(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_refine as refine
    import macro_packing_routing as routing
    import verify_macro_packing as oracle

    core = (0, 0, 20, 20)
    blocks = {"a": _block("a", 6, 6), "b": _block("b", 6, 6)}
    anchors = [oracle.Placement("a", 0, 0, 6, 6)]
    dense = _case(core, blocks, _routing())
    assert _at(refine.maxrects(dense, dense.core, anchors, ["b"], 0))["b"] == (7, 0)
    joined = _case(
        core, blocks, _routing(channels=(routing.Channel("bus", ("a", "b"), 6),))
    )
    placed = refine.maxrects(joined, joined.core, anchors, ["b"], 0)
    assert _at(placed)["b"] == (12, 0)
    assert oracle.verify(joined, placed)["violations"] == []
    slid = refine.slide(joined, placed, vertical=False)
    assert _at(slid)["b"] == (12, 0)
    assert oracle.verify(joined, slid)["violations"] == []


def test_a_corridor_is_off_limits_though_a_footprint_may_touch_it(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    core = (0, 0, 20, 12)
    a = _block("a", 6, 6)
    rail = oracle.Rect(0, 0, 20, 5)
    dense = _case(core, {"a": a}, _routing())
    assert _at(refine.maxrects(dense, dense.core, [], ["a"], 0))["a"] == (0, 0)
    declared = _case(core, {"a": a}, _routing(corridors={"rail": rail}))
    placed = refine.maxrects(declared, declared.core, [], ["a"], 0)
    assert _at(placed)["a"] == (0, 5)
    assert oracle.verify(declared, placed)["violations"] == []
    slid = refine.slide(declared, [oracle.Placement("a", 0, 8, 6, 6)], vertical=True)
    assert _at(slid)["a"] == (0, 5)
    assert oracle.verify(declared, slid)["violations"] == []


@pytest.mark.parametrize("work_limit", [0, 64])
@pytest.mark.parametrize("limit", [1, 8])
def test_same_size_variant_winner_is_first_and_replayable(
    tmp_path, monkeypatch, work_limit, limit
):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import verify_macro_packing as oracle

    leaves = [
        {"id": "one", "rect_nm": [0, 0, 2, 2]},
        {"id": "two", "rect_nm": [8, 8, 10, 10]},
    ]
    doc = {
        "schema_version": 1,
        "case_id": "same-size",
        "units": "nm",
        "core_nm": [0, 0, 10, 10],
        "regions_nm": {},
        "clearance_nm": 0,
        "target": {"open_fraction_max": [1, 2]},
        "footprints": {
            "group": {
                "kind": "flexible_group",
                "flexible": True,
                "width_nm": 10,
                "height_nm": 10,
                "leaves": leaves,
                "variants": [
                    {
                        "name": "compact",
                        "width_nm": 10,
                        "height_nm": 10,
                        "leaves": [leaves[0], {"id": "two", "rect_nm": [2, 0, 4, 2]}],
                    }
                ],
            }
        },
        "fixed_nm": {"group": [0, 0]},
    }
    path = fixtures.manifest(tmp_path / "group.json", doc)
    result = fixtures.search(path, "--work-limit", work_limit, "--candidates", limit)
    assert result["variants"] == {"group": "compact"}
    assert result["outcome"] == "verified_geometry"
    kept = result["candidates"]
    assert len(kept) == min(limit, 2)
    assert kept[0]["variants"] == result["variants"]
    assert kept[0]["placement"] == result["placement"]
    if limit == 8:
        assert kept[1]["variants"] == {"group": "default"}
        assert kept[1]["placement"] == result["placement"]
    case = oracle.load_case(path)
    for candidate in kept:
        assert oracle.verify(case, _rows(doc, candidate)) == candidate["verification"]
    assert kept[0]["verification"] == result["verification"]


@pytest.mark.parametrize("sides", [("bottom",), ("bottom", "left")])
@pytest.mark.parametrize("corridor", [False, True])
def test_search_fits_one_open_side_in_the_only_access_space(
    monkeypatch, sides, corridor
):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    from dataclasses import replace

    import macro_packing_refine as refine
    import search_macro_packing as search
    import verify_macro_packing as oracle

    block = _block("a", 10, 10, sides)
    corridors = {"breakout": oracle.Rect(0, 0, 10, 2)} if corridor else {}
    case = replace(
        _case((0, 0, 10, 12), {"a": block}, _routing(access=2, corridors=corridors)),
        clearance=0,
    )
    legal = [oracle.Placement("a", 0, 2, 10, 10)]
    assert oracle.verify(case, legal)["geometry_legal"]
    placed = search.search(case, seed=9278, work_limit=64)
    assert placed.rows == legal
    assert placed.verification == oracle.verify(case, legal)
    assert refine.slide(case, legal, vertical=False) == legal
    assert refine.slide(case, legal, vertical=True) == legal


def test_outline_free_frame_includes_channel_distance(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    from fractions import Fraction

    import macro_packing_routing as routing
    import search_macro_packing as search
    import verify_macro_packing as oracle

    case = oracle.Case(
        "space",
        None,
        {},
        0,
        (1, 1),
        {name: _block(name, 1, 1) for name in ("a", "b")},
        aspect=(Fraction(1, 1000), Fraction(1000)),
        routing=_routing(channels=(routing.Channel("bus", ("a", "b"), 100),)),
    )
    result = search.search(case, seed=9278, work_limit=64)
    assert result.rows
    assert result.verification == oracle.verify(case, result.rows)
    assert result.verification["geometry_legal"]


def test_placed_pin_can_keep_either_side_during_compaction(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    from dataclasses import replace

    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    pinned = _block("a", 4, 4, ("left", "right"))
    case = replace(
        _case(
            (0, 0, 14, 9),
            {"a": pinned, "b": _block("b", 2, 2)},
            _routing(access=2),
            fixed={"a": (5, 5)},
        ),
        clearance=0,
    )
    initial = [oracle.Placement("a", 5, 5, 4, 4), oracle.Placement("b", 12, 3, 2, 2)]
    slid = refine.slide(case, initial, vertical=False)
    assert _at(slid)["b"] == (5, 3)
    assert oracle.verify(case, slid)["geometry_legal"]


@pytest.mark.parametrize("clearance", [0, 2])
def test_access_windows_can_overlap_each_other_and_clearance_bands(
    monkeypatch, clearance
):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    from dataclasses import replace

    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    blocks = {"a": _block("a", 10, 10, ("top",)), "b": _block("b", 10, 10, ("bottom",))}
    case = replace(
        _case((0, 0, 10, 22), blocks, _routing(access=2), fixed={"a": (0, 0)}),
        clearance=clearance,
    )
    anchors = [oracle.Placement("a", 0, 0, 10, 10)]
    placed = refine.maxrects(case, case.core, anchors, ["b"], 0)
    assert _at(placed) == {"a": (0, 0), "b": (0, 12)}
    assert oracle.verify(case, placed)["geometry_legal"]


def test_footprint_may_touch_corridor_on_its_padded_side(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    case = _case(
        (0, 0, 10, 12),
        {"a": _block("a", 10, 10, ("top",))},
        _routing(access=2, corridors={"rail": oracle.Rect(0, 10, 10, 12)}),
    )
    placed = refine.maxrects(case, case.core, [], ["a"], 0)
    assert _at(placed) == {"a": (0, 0)}
    assert oracle.verify(case, placed)["geometry_legal"]


def test_later_footprint_may_cover_one_of_a_placed_pins_sides(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    from dataclasses import replace

    import macro_packing_refine as refine
    import verify_macro_packing as oracle

    blocks = {"a": _block("a", 6, 6, ("bottom", "right")), "b": _block("b", 10, 6)}
    case = replace(
        _case((0, 0, 16, 16), blocks, _routing(access=5), fixed={"a": (4, 10)}),
        clearance=0,
    )
    anchors = [oracle.Placement("a", 4, 10, 6, 6)]
    rows = refine.maxrects(case, case.core, anchors, ["b"], 0)
    assert _at(rows)["b"] == (0, 0)
    assert oracle.verify(case, rows)["geometry_legal"]
