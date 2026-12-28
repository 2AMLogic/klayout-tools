"""The completed sky130 row: continuity, stack, ties, access and named errors."""

import copy
import json

import klayout.db as kdb
import pytest

from cmos_row_geometry_support import (
    BROKEN_PLAN,
    NAND,
    NAND_PLAN,
    box,
    build,
    cases,
    placed,
    reach,
    region,
    single,
    sized,
    tied,
    written,
)
from cmos_row_plan_support import cell, fixture
from cmos_row_schedule_support import layout
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_geometry import complete_row_geometry
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import schedule_row

DIFF, TAP, POLY, LI, MET1, LICON, MCON = (
    "diff.drawing",
    "tap.drawing",
    "poly.drawing",
    "li1.drawing",
    "met1.drawing",
    "licon1.drawing",
    "mcon.drawing",
)
CASES = [name for name, _, _ in cases()]
TIED = ["nand", "broken"]


def case(name):
    return next(c for c in cases() if c[0] == name)


def shapes(doc, role, net=None):
    return [
        s["box_dbu"]
        for s in doc["shapes"]
        if s["role"] == role and (net is None or s["net"] == net)
    ]


def one(doc, role, net=None):
    found = shapes(doc, role, net)
    assert len(found) == 1, found
    return found[0]


def covers(a, b) -> bool:
    """Whether every polygon of region ``b`` lies inside region ``a``."""
    return b.inside(a).count() == b.count()


def access(doc, **where):
    return [a for a in doc["access"] if all(a.get(k) == v for k, v in where.items())]


def layers(doc):
    return {name: tuple(pair) for name, pair in doc["layers"].items()}


def islands(active, segment):
    """The active polygon holding one segment's regions and channels."""
    hits = [
        p
        for p in active.each()
        if kdb.Region(p).interacting(single(segment["regions"][0]["box_dbu"]))
    ]
    assert len(hits) == 1
    return kdb.Region(hits[0])


@pytest.mark.parametrize("name", CASES)
def test_shared_regions_are_continuous_and_breaks_separate_active(name, tmp_path):
    """Every segment is one diffusion island holding its shared regions and
    channels; the islands of a strip never touch and keep 0.27um apart."""
    _, row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    active = region(loaded, top, layers(doc)[DIFF])
    for pol in "np":
        found = []
        for segment in doc["strips"][pol]["segments"]:
            island = islands(active, segment)
            for held in segment["regions"] + segment["devices"]:
                assert covers(
                    island,
                    single(
                        box(
                            held["box_dbu"]
                            if "box_dbu" in held
                            else held["channel_dbu"]
                        )
                    ),
                )
            found.append(island)
        for before, after in zip(found, found[1:], strict=False):
            assert not before.interacting(after)
            assert before.separation_check(after, 270).count() == 0
    assert active.width_check(150).count() == 0


@pytest.mark.parametrize("name", CASES)
def test_paired_gate_poly_is_continuous_and_isolated(name, tmp_path):
    """A pair's two channels and its landing pad are one poly polygon, no
    polygon carries two gate nets, and the poly keeps 0.21um."""
    _, row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    poly = region(loaded, top, layers(doc)[POLY])
    licon = region(loaded, top, layers(doc)[LICON])
    nets = {d["id"]: d["terminals"]["G"] for d in row["devices"]}
    polygons = [p for p in poly.each()]
    owner = {}
    for pol in "np":
        for device in placed(doc, pol):
            hits = [
                k
                for k, p in enumerate(polygons)
                if kdb.Region(p).interacting(single(device["channel_dbu"]))
            ]
            assert len(hits) == 1
            owner[device["id"]] = hits[0]
    for pair in plan["gate_pairs"]:
        assert owner[pair["n"]] == owner[pair["p"]]
        pad = next(
            s["box_dbu"]
            for s in doc["shapes"]
            if s["role"] == "cut"
            and s["net"] == pair["net"]
            and s["box_dbu"][1] > doc["strips"]["n"]["y_dbu"]
        )
        assert covers(kdb.Region(polygons[owner[pair["n"]]]), single(pad))
    for a in owner:
        for b in owner:
            if nets[a] != nets[b]:
                assert owner[a] != owner[b]
    assert poly.space_check(210).count() == 0
    for k in set(owner.values()):
        assert kdb.Region(polygons[k]).interacting(licon).count() == 1


@pytest.mark.parametrize("name", CASES)
def test_stack_draws_implants_well_contacts_rails_and_ties(name, tmp_path):
    """Implants cover their diffusion by 0.125um, the well encloses the p
    strip and the n+ tie by 0.18um, the n strip keeps 0.34um from the well,
    and rails, ties, S/D regions and gates each carry their contacts."""
    _, row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    L = layers(doc)
    get = lambda name: region(loaded, top, L[name])  # noqa: E731
    active, tap, poly = get(DIFF), get(TAP), get(POLY)
    nsdm, psdm, well = get("nsdm.drawing"), get("psdm.drawing"), get("nwell.drawing")
    licon, mcon, npc = get(LICON), get(MCON), get("npc.drawing")
    for pol, implant in (("n", nsdm), ("p", psdm)):
        own = sum(
            (
                single(r["box_dbu"])
                for s in doc["strips"][pol]["segments"]
                for r in s["regions"]
            ),
            kdb.Region(),
        )
        assert covers(implant.sized(-125), own & active)
        assert implant.width_check(380).count() == 0
    n_tie, p_tie = tap & nsdm, tap & psdm
    assert (n_tie.count(), p_tie.count()) == (1, 1)
    assert covers(well.sized(-180), n_tie)
    assert covers(well.sized(-180), active & psdm)
    assert (active & nsdm).separation_check(well, 340).count() == 0
    assert not (tap & poly).count() and not (active & tap).count()
    assert covers(psdm.sized(-125), p_tie) and covers(nsdm.sized(-125), n_tie)
    assert n_tie.inside(well).count() == 1 and well.width_check(840).count() == 0
    width = doc["bounds_dbu"][2]
    rails = shapes(doc, "rail")
    assert sorted(rail[1] for rail in rails) == [0, doc["bounds_dbu"][3] - 290]
    assert all(rail[0] == 0 and rail[2] == width for rail in rails)
    for rail in rails:
        assert mcon.inside(box(rail)).count() >= 2
        assert get(LI).interacting(mcon.inside(box(rail))).count() >= 1
    for pad in shapes(doc, "pad"):
        assert mcon.inside(single(pad)).count() == 1
        assert (
            get(LI).interacting(mcon.inside(single(pad))).interacting(licon).count()
            == 1
        )
    for band in shapes(doc, "tap"):
        assert licon.inside(box(band)).count() >= 1
    for cut in shapes(doc, "cut"):
        assert covers(active | tap | poly, single(cut)) and covers(get(LI), single(cut))
        if covers(poly, single(cut)):
            assert covers(npc.sized(-100), single(cut))
    assert (
        licon.width_check(170, 170).count() == 0
        and mcon.width_check(170, 170).count() == 0
    )
    assert licon.space_check(170).count() == 0 and mcon.space_check(190).count() == 0


@pytest.mark.parametrize("name", TIED)
def test_ties_reach_the_rails_through_shapes_and_contacts(name, tmp_path):
    """Following shapes and cuts, each n+ tie reaches the VDD rail's met1 and
    each p+ tie the VSS rail's met1, and every tap carries a contact."""
    _, row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    L = layers(doc)
    for band, supply in (("n", "vss"), ("p", "vdd")):
        found = reach(loaded, top, L, TAP, one(doc, "tap", row["bodies"][band]))
        rail = access(doc, role=supply)[0]
        assert covers(found[MET1], single(rail["box_dbu"]))
        body = access(doc, role=f"{band}_body")[0]
        assert body["net"] == rail["net"]
        assert covers(found[MET1], single(body["box_dbu"]))
        assert found[TAP].count() == 1


@pytest.mark.parametrize("name", CASES)
def test_distinct_labelled_nets_share_no_conductor(name, tmp_path):
    """No two access entries on different nets are joined through any shape or
    cut, rails included: nothing is shorted in the unrouted row."""
    _, row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    L = layers(doc)
    reached = [(a, reach(loaded, top, L, MET1, a["box_dbu"])) for a in doc["access"]]
    for (a, ra), (b, rb) in zip(reached, reached, strict=False):
        if a["net"] != b["net"]:
            assert all((ra[k] & rb[k]).count() == 0 for k in ra), (a, b)
    vdd, vss = (access(doc, role=r)[0] for r in ("vdd", "vss"))
    assert vdd["net"] != vss["net"]


def test_separate_body_nets_keep_their_own_access(tmp_path):
    """With a well net and a substrate net of their own, each tie is a labelled
    access of that net and reaches neither rail; the n-well carries its net."""
    row = fixture("sky130")
    assert row["bodies"] == {"n": "Nb", "p": "Pb"}
    doc = build(row, plan_row(row))
    loaded, top = written(doc, tmp_path / "row.gds")
    L = layers(doc)
    assert one(doc, "well", "Pb") and one(doc, "tap", "Nb") and one(doc, "tap", "Pb")
    for band, supply in (("n", "vss"), ("p", "vdd")):
        body = access(doc, role=f"{band}_body")[0]
        assert (body["net"], body["layer"]) == (row["bodies"][band], MET1)
        found = reach(loaded, top, L, TAP, one(doc, "tap", row["bodies"][band]))
        assert covers(found[MET1], single(body["box_dbu"]))
        assert (
            not found[MET1]
            .interacting(single(access(doc, role=supply)[0]["box_dbu"]))
            .count()
        )


@pytest.mark.parametrize("name", CASES)
def test_access_and_obstacles_match_the_drawn_metal(name):
    """Access entries are drawn met1 of their net where the terminal is; the
    obstacles are exactly the met1 conductors with their nets; the labels name
    every access on met1.pin."""
    _, row, plan = case(name)
    doc = build(row, plan)
    metal = {
        (tuple(s["box_dbu"]), s["net"])
        for s in doc["shapes"]
        if s["role"] in ("pad", "rail")
    }
    labels = {(t["text"], t["x_dbu"], t["y_dbu"]) for t in doc["labels"]}
    for entry in doc["access"]:
        assert entry["layer"] == MET1
        assert (tuple(entry["box_dbu"]), entry["net"]) in metal
        x0, y0, x1, y1 = entry["box_dbu"]
        assert any(
            t == entry["net"] and x0 <= x <= x1 and y0 <= y <= y1 for t, x, y in labels
        )
        if "device_id" in entry:
            x, y = terminal_centre(doc, entry)
            assert entry["box_dbu"][0] < x < entry["box_dbu"][2]
            assert entry["box_dbu"][1] < y <= entry["box_dbu"][3]
    assert {(tuple(o["box_dbu"]), o["net"]) for o in doc["obstacles"]} == metal
    assert all(o["layer"] == MET1 for o in doc["obstacles"])
    assert all(t["layer"] == "met1.pin" for t in doc["labels"])
    for device in row["devices"]:
        for terminal in "DGS":
            entries = access(doc, device_id=device["id"], terminal=terminal)
            assert (
                len(entries) == 1 and entries[0]["net"] == device["terminals"][terminal]
            )
    assert [len(access(doc, role=r)) for r in ("vdd", "vss", "n_body", "p_body")] == [
        1,
        1,
        1,
        1,
    ]


def centre(b):
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def terminal_centre(doc, entry):
    """The schedule's own position of a terminal: region centre or gate column."""
    if entry["terminal"] == "G":
        device = next(
            d for pol in "np" for d in placed(doc, pol) if d["id"] == entry["device_id"]
        )
        return device["column_dbu"], entry["box_dbu"][3]
    held = next(
        r
        for pol in "np"
        for s in doc["strips"][pol]["segments"]
        for r in s["regions"]
        if any(
            t["device_id"] == entry["device_id"] and t["terminal"] == entry["terminal"]
            for t in r["terminals"]
        )
    )
    return centre(held["box_dbu"])


def test_restack_moves_the_schedule_inside_well_rails_and_ties():
    """The strips move as one by the well margin and the lower bands, keep their
    sizes and every field but position, and all shapes lie inside the cell box."""
    row = fixture("sky130")
    schedule = schedule_row(row, plan_row(row))
    doc = complete_row_geometry(row, schedule)
    assert doc["bounds_dbu"][0:2] == [0, 0]
    assert doc["bounds_dbu"][2] == schedule["bounds_dbu"][2] + 360
    for pol in "np":
        before, after = schedule["strips"][pol], doc["strips"][pol]
        dx = after["segments"][0]["x_dbu"][0] - before["segments"][0]["x_dbu"][0]
        dy = after["y_dbu"] - before["y_dbu"]
        assert (dx, dy) == (180, doc["strips"]["n"]["y_dbu"]) and after[
            "height_dbu"
        ] == before["height_dbu"]
        assert [after[k] for k in ("x_dbu",)] == [
            [before["x_dbu"][0] + dx, before["x_dbu"][1] + dx]
        ]
        for a, b in zip(before["segments"], after["segments"], strict=True):
            assert b["x_dbu"] == [a["x_dbu"][0] + dx, a["x_dbu"][1] + dx]
            for ra, rb in zip(a["regions"], b["regions"], strict=True):
                assert rb["box_dbu"] == [
                    ra["box_dbu"][0] + dx,
                    ra["box_dbu"][1] + dy,
                    ra["box_dbu"][2] + dx,
                    ra["box_dbu"][3] + dy,
                ]
                assert rb["boundary_dbu"] == (
                    None if ra["boundary_dbu"] is None else ra["boundary_dbu"] + dx
                )
                assert rb["net"] == ra["net"] and rb["terminals"] == ra["terminals"]
            for da, db in zip(a["devices"], b["devices"], strict=True):
                assert db == da | {
                    "x_dbu": [da["x_dbu"][0] + dx, da["x_dbu"][1] + dx],
                    "column_dbu": da["column_dbu"] + dx,
                    "channel_dbu": [
                        da["channel_dbu"][0] + dx,
                        da["channel_dbu"][1] + dy,
                        da["channel_dbu"][2] + dx,
                        da["channel_dbu"][3] + dy,
                    ],
                }
    for shape in doc["shapes"]:
        x0, y0, x1, y1 = shape["box_dbu"]
        assert (
            0 <= x0 < x1 <= doc["bounds_dbu"][2]
            and 0 <= y0 < y1 <= doc["bounds_dbu"][3]
        )
    assert (doc["pdk"], doc["cell"], doc["dbu_um"]) == ("sky130", "pair", 0.001)


def test_determinism_inputs_untouched_and_json_round_trip():
    row = fixture("sky130")
    before = copy.deepcopy(row)
    schedule = schedule_row(row, plan_row(row))
    first = complete_row_geometry(row, schedule)
    assert row == before
    assert complete_row_geometry(copy.deepcopy(row), copy.deepcopy(schedule)) == first
    assert json.loads(json.dumps(first)) == first


def doubled(value, key=None):
    """Twice every DBU value; layers, text and the database unit stay."""
    if key == "layers" or key == "dbu_um":
        return value if key == "layers" else 0.0005
    if isinstance(value, int) and not isinstance(value, bool):
        return 2 * value
    if isinstance(value, list):
        return [doubled(v) for v in value]
    if isinstance(value, dict):
        return {k: doubled(v, k) for k, v in value.items()}
    return value


def test_database_unit_scales_every_value():
    """The same row at 0.0005 um/DBU doubles every DBU value and nothing else."""
    fine = fixture("sky130")
    for device in fine["devices"]:
        device["w_dbu"], device["l_dbu"] = 2 * device["w_dbu"], 2 * device["l_dbu"]
    fine["dbu_um"] = 0.0005
    coarse = complete_row_geometry(
        fixture("sky130"), schedule_row(fixture("sky130"), plan_row(fixture("sky130")))
    )
    assert complete_row_geometry(fine, schedule_row(fine, plan_row(fine))) == doubled(
        coarse
    )


def btuple(b):
    return b.left, b.bottom, b.right, b.top


def test_gds_round_trip(tmp_path):
    row = fixture("sky130")
    doc = build(row, plan_row(row))
    loaded, top = written(doc, tmp_path / "pair.gds")
    assert loaded.dbu == 0.001 and top.name == "pair"
    for name, pair in doc["layers"].items():
        drawn = sorted(
            btuple(s.bbox())
            for s in top.shapes(loaded.layer(*pair)).each()
            if not s.is_text()
        )
        expected = sorted(
            tuple(s["box_dbu"]) for s in doc["shapes"] if s["layer"] == name
        )
        assert drawn == expected
    texts = sorted(
        (s.text.string, s.text.x, s.text.y)
        for s in top.shapes(loaded.layer(*doc["layers"]["met1.pin"])).each()
    )
    assert texts == sorted((t["text"], t["x_dbu"], t["y_dbu"]) for t in doc["labels"])


def test_named_errors():
    gf = fixture("gf180mcu")
    with pytest.raises(RowError) as exc:
        complete_row_geometry(gf, schedule_row(gf, plan_row(gf)))
    assert (exc.value.code, str(exc.value)) == (
        "unsupported_pdk",
        "No row stack rules for 'gf180mcu'; only sky130 is mapped",
    )
    row = sized(tied(cell({"N1": ("a", "A", "VSS")}, {"P1": ("c", "B", "VDD")})))
    row["devices"][0]["l_dbu"] = 155
    plan = layout("N1[S-D]", "P1[S-D]")
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule_row(row, plan))
    assert exc.value.code == "offgrid_dimension" and "N1: l_dbu 155" in str(exc.value)
    row["devices"][0]["l_dbu"] = 150
    row["dbu_um"] = 0.0003
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule_row(row, plan))
    assert exc.value.code == "unsupported_scale" and "0.005 um" in str(exc.value)
    row["dbu_um"] = 0.001
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule_row(row, plan))
    assert exc.value.code == "gate_conflict"
    assert "gates N1 (A) and P1 (B)" in str(exc.value)
    schedule = schedule_row(row, plan)
    schedule["strips"]["n"]["segments"][0]["devices"][0]["w_dbu"] += 5
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule)
    assert exc.value.code == "invalid_geometry" and "differently" in str(exc.value)
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, {"schema_version": "klt.cmos_row.geometry/2"})
    assert exc.value.code == "invalid_geometry"


def test_no_room_when_the_p_strip_leaves_no_endcap():
    row = sized(tied(NAND))
    schedule = schedule_row(row, NAND_PLAN)
    for held in (
        schedule["strips"]["p"]["segments"][0]["regions"]
        + schedule["strips"]["p"]["segments"][0]["devices"]
    ):
        held["box_dbu" if "box_dbu" in held else "channel_dbu"][1:4:2] = [
            v - 400
            for v in held["box_dbu" if "box_dbu" in held else "channel_dbu"][1:4:2]
        ]
    schedule["strips"]["p"]["y_dbu"] -= 400
    with pytest.raises(RowError) as exc:
        complete_row_geometry(row, schedule)
    assert exc.value.code == "no_room" and "endcap" in str(exc.value)


def test_broken_chain_fixture_has_its_break():
    _, row, plan = case("broken")
    doc = build(row, plan)
    assert [len(s["devices"]) for s in doc["strips"]["n"]["segments"]] == [1, 2]
    assert [len(s["devices"]) for s in doc["strips"]["p"]["segments"]] == [2]
    assert {d["w_dbu"] for pol in "np" for d in placed(doc, pol)} == {
        420,
        650,
        840,
        1000,
        1200,
    }
    assert BROKEN_PLAN["breaks_before"]["n"] == ["N2"]
