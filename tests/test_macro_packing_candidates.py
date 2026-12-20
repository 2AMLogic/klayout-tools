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
    assert len({json.dumps(c["placement"]) for c in kept}) == len(kept)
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
