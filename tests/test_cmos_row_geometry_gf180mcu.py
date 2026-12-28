"""The completed gf180mcu row: stack, continuity, ties, rules, DRC and handoff.

Rule values are literals in nanometres (the fixtures' DBU). The curated deck
does not enforce several of them, so they are measured on the written layout.
"""

from itertools import combinations

import klayout.db as kdb
import pytest

from cmos_row_geometry_support import (
    CHAIN,
    CHAIN_PLAN,
    GF180MCU_STACK,
    box,
    build,
    gf180mcu,
    gf180mcu_cases,
    placed,
    reach,
    region,
    single,
    tied,
    written,
)
from cmos_row_plan_support import cell, fixture
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_geometry import complete_row_geometry
from klayout_tools.cmos_row_grid import build_row_grid
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import schedule_row
from klayout_tools.drc import run_drc
from klayout_tools.tap_distance import run_tap_distance

LAYERS = {
    "Nwell": [21, 0],
    "Comp": [22, 0],
    "Poly2": [30, 0],
    "Pplus": [31, 0],
    "Nplus": [32, 0],
    "Contact": [33, 0],
    "Metal1": [34, 0],
    "Metal1_Label": [34, 10],
}
CASES = [name for name, _, _ in gf180mcu_cases()]
TIED = ["chain", "broken"]
#: p+ diffusion and n+ taps inside the well; n+ diffusion and p+ taps outside.
INSIDE = ("22/0 & 31/0", "22/0 & 32/0", "21/0")
OUTSIDE = ("22/0 & 32/0 - 21/0", "22/0 & 31/0 - 21/0", None)
EXERCISED = [
    "comp.width.1",
    "comp.space.1",
    "comp.coverage.1",
    "comp.enclosing.contact.1",
    "comp.tap_distance.nwell.lv.1",
    "comp.tap_distance.psub.lv.1",
    "nwell.enclosing.comp.1",
    "nplus.width.1",
    "nplus.enclosing.comp.1",
    "nplus.enclosing.poly2.1",
    "nplus.space.pcomp.1",
    "pplus.width.1",
    "pplus.enclosing.comp.1",
    "pplus.enclosing.poly2.1",
    "pplus.space.ncomp.1",
    "poly2.width.1",
    "poly2.space.1",
    "poly2.enclosing.contact.1",
    "contact.width.1",
    "contact.space.1",
    "contact.separation.poly2.1",
    "metal1.width.1",
    "metal1.space.1",
    "metal1.enclosing.contact.1",
    "comp.ongrid.1",
    "nwell.ongrid.1",
    "nplus.ongrid.1",
    "pplus.ongrid.1",
    "poly2.ongrid.1",
    "contact.ongrid.1",
    "metal1.ongrid.1",
]


def case(name):
    _, row, plan = next(c for c in gf180mcu_cases() if c[0] == name)
    return row, plan


def drawn(name, path):
    """``(row, document, {layer name: merged Region})`` of one written case."""
    row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, path)
    regions = {n: region(loaded, top, pair) for n, pair in doc["layers"].items()}
    return row, doc, regions


def access(doc, **where):
    return [a for a in doc["access"] if all(a.get(k) == v for k, v in where.items())]


def covers(a, b) -> bool:
    return (b - a).is_empty()


def strip_diffusion(doc, pol):
    """The boxes of one strip's S/D regions and channels."""
    found = kdb.Region()
    for segment in doc["strips"][pol]["segments"]:
        for held in segment["regions"]:
            found += single(held["box_dbu"])
        for held in segment["devices"]:
            found += single(held["channel_dbu"])
    return found


@pytest.mark.parametrize("name", CASES)
def test_shared_regions_are_one_comp_and_breaks_separate_it(name, tmp_path):
    """Each segment's regions and channels lie in one Comp polygon, segments
    stay 280 apart, and each tie is Comp of its own."""
    row, doc, get = drawn(name, tmp_path / "row.gds")
    active = get["Comp"]
    polygons = [kdb.Region(p) for p in active.each()]
    segments = 0
    for pol in "np":
        for segment in doc["strips"][pol]["segments"]:
            segments += 1
            held = [r["box_dbu"] for r in segment["regions"]]
            held += [d["channel_dbu"] for d in segment["devices"]]
            hits = [p for p in polygons if not (p & single(held[0])).is_empty()]
            assert len(hits) == 1
            assert all(covers(hits[0], single(b)) for b in held)
    assert len(polygons) == segments + 2
    assert active.space_check(280).count() == 0
    assert active.width_check(220).count() == 0
    assert all(p.area() >= 202_500 for p in active.each())  # DF.9


@pytest.mark.parametrize("name", CASES)
def test_paired_gate_is_one_poly_isolated_from_other_nets(name, tmp_path):
    row, doc, get = drawn(name, tmp_path / "row.gds")
    plan = case(name)[1]
    polygons = [kdb.Region(p) for p in get["Poly2"].each()]
    owner = {}
    for pol in "np":
        for device in placed(doc, pol):
            channel = single(device["channel_dbu"])
            hits = [k for k, p in enumerate(polygons) if not (p & channel).is_empty()]
            assert len(hits) == 1
            owner[device["id"]] = hits[0]
    assert plan["gate_pairs"]
    for pair in plan["gate_pairs"]:
        assert owner[pair["n"]] == owner[pair["p"]]
    nets = {d["id"]: d["terminals"]["G"] for d in row["devices"]}
    for a, b in combinations(owner, 2):
        if nets[a] != nets[b]:
            assert owner[a] != owner[b]
    assert get["Poly2"].space_check(240).count() == 0
    assert all(get["Contact"].interacting(p).count() == 1 for p in polygons)


@pytest.mark.parametrize("name", CASES)
def test_well_implants_contacts_and_rails(name, tmp_path):
    """Nplus and Pplus cover their diffusion and gates by 230, the well holds
    the p strip by 430 and the n+ tie by 120, contacts are enclosed by Comp or
    Poly2 (70) and Metal1 (60), and the rails are Metal1 across the cell."""
    row, doc, get = drawn(name, tmp_path / "row.gds")
    assert doc["layers"] == LAYERS
    active, poly, well = get["Comp"], get["Poly2"], get["Nwell"]
    nplus, pplus = get["Nplus"], get["Pplus"]
    n_strip, p_strip = strip_diffusion(doc, "n"), strip_diffusion(doc, "p")
    assert covers(nplus.sized(-230), n_strip) and covers(pplus.sized(-230), p_strip)
    assert (nplus & pplus).is_empty()
    taps = active.not_interacting(poly)
    n_tie, p_tie = taps & nplus, taps & pplus
    assert (n_tie.count(), p_tie.count()) == (1, 1)
    assert covers(nplus.sized(-160), n_tie) and covers(pplus.sized(-160), p_tie)
    assert covers(active, n_tie + p_tie)
    assert covers(well.sized(-430), p_strip.merged())  # DF.4c
    assert covers(well.sized(-120), n_tie)  # DF.4d
    assert (well & p_tie).is_empty() and (well & n_strip).is_empty()
    n_active = (active & nplus) - well
    assert n_active.separation_check(well, 430).count() == 0  # DF.16
    contact, metal = get["Contact"], get["Metal1"]
    assert covers(active + poly, contact) and covers(metal.sized(-60), contact)
    assert contact.enclosed_check(active.interacting(contact), 70).count() == 0
    assert contact.enclosed_check(poly.interacting(contact), 70).count() == 0
    assert (contact & (active & poly)).is_empty()
    assert all(p.area() >= 144_400 for p in metal.each())  # M1.3
    assert metal.sized(-5_000).is_empty()  # M1.2b: no wide metal to space
    assert metal.space_check(230).count() == 0
    width, height = doc["bounds_dbu"][2:]
    rails = sorted(s["box_dbu"] for s in doc["shapes"] if s["role"] == "rail")
    assert rails == [[0, 0, width, 380], [0, height - 380, width, height]]
    assert {s["role"] for s in doc["shapes"]} == {
        *("diffusion", "tap", "gate", "cut", "nsdm", "psdm", "well"),
        *("wire", "rail", "pad"),
    }


@pytest.mark.parametrize("name", CASES)
def test_channel_and_field_poly_rules_the_curated_deck_omits(name, tmp_path):
    """PL.4, PL.5a/PL.5b, DF.6, CO.8 and NP.12/PP.12 on the written layout."""
    row, doc, get = drawn(name, tmp_path / "row.gds")
    active, poly = get["Comp"], get["Poly2"]
    nplus, pplus, well = get["Nplus"], get["Pplus"], get["Nwell"]
    gate = active & poly
    assert poly.separation_check(active, 100).count() == 0  # PL.5a, PL.5b
    assert active.enclosing_check(poly, 240).count() == 0  # DF.6
    assert active.enclosed_check(poly, 220).count() == 0  # PL.4
    poly_contacts = get["Contact"] & poly
    assert poly_contacts.separation_check(active, 170).count() == 0  # CO.8
    # A tie's implant keeps off the other type's gate and its end cap.
    # 2 is the sizing mode; without it KLayout reads (0, 319) as (size, mode).
    n_reach, p_reach = [g.sized(0, 319, 2) & poly for g in (gate - well, gate & well)]
    assert p_reach.bbox().top == (gate & well).bbox().top + 250
    assert nplus.interacting(p_reach).is_empty()  # NP.12
    assert pplus.interacting(n_reach).is_empty()  # PP.12


@pytest.mark.parametrize("name", TIED)
def test_ties_reach_the_rails_through_shapes_and_contacts(name, tmp_path):
    """The n+ tie reaches the VDD rail and the p+ tie the VSS rail."""
    row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    for band, supply in (("n", "vss"), ("p", "vdd")):
        tap = next(
            s["box_dbu"]
            for s in doc["shapes"]
            if s["role"] == "tap" and s["net"] == row["bodies"][band]
        )
        found = reach(loaded, top, doc["layers"], "Comp", tap, GF180MCU_STACK)
        rail, body = access(doc, role=supply)[0], access(doc, role=f"{band}_body")[0]
        assert body["net"] == rail["net"] == row["rails"][supply]
        for entry in (rail, body):
            assert covers(found["Metal1"], single(entry["box_dbu"]))


@pytest.mark.parametrize("name", CASES)
def test_distinct_labelled_nets_share_no_conductor(name, tmp_path):
    row, plan = case(name)
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    reached = [
        (a, reach(loaded, top, doc["layers"], "Metal1", a["box_dbu"], GF180MCU_STACK))
        for a in doc["access"]
    ]
    for (a, ra), (b, rb) in combinations(reached, 2):
        if a["net"] != b["net"]:
            assert all((ra[k] & rb[k]).is_empty() for k in ra), (a, b)


def test_separate_body_nets_stay_off_the_rails(tmp_path):
    """The fixture's ``Pb`` and ``Nb`` each tie their own band and no rail."""
    row = fixture("gf180mcu")
    doc = build(row, plan_row(row))
    loaded, top = written(doc, tmp_path / "row.gds")
    for band, net in (("n", "Nb"), ("p", "Pb")):
        body = access(doc, role=f"{band}_body")[0]
        assert body["net"] == net
        found = reach(
            loaded, top, doc["layers"], "Metal1", body["box_dbu"], GF180MCU_STACK
        )
        assert found["Comp"].count() == 1
        for role in ("vdd", "vss"):
            rail = access(doc, role=role)[0]["box_dbu"]
            assert found["Metal1"].interacting(single(rail)).is_empty()
    assert {s["net"] for s in doc["shapes"] if s["role"] == "well"} == {"Pb"}


@pytest.mark.parametrize("name", CASES)
def test_access_obstacles_and_labels_match_the_drawn_metal(name):
    row, plan = case(name)
    doc = build(row, plan)
    metal = [
        (tuple(s["box_dbu"]), s["net"]) for s in doc["shapes"] if s["layer"] == "Metal1"
    ]
    assert [(tuple(o["box_dbu"]), o["net"]) for o in doc["obstacles"]] == metal
    assert {o["layer"] for o in doc["obstacles"]} == {"Metal1"}
    assert {t["layer"] for t in doc["labels"]} == {"Metal1_Label"}
    labels = {(t["text"], t["x_dbu"], t["y_dbu"]) for t in doc["labels"]}
    for entry in doc["access"]:
        assert entry["layer"] == "Metal1"
        assert (tuple(entry["box_dbu"]), entry["net"]) in metal
        x0, y0, x1, y1 = entry["box_dbu"]
        assert any(
            t == entry["net"] and x0 <= x <= x1 and y0 <= y <= y1 for t, x, y in labels
        )
    for device in row["devices"]:
        for terminal in "DGS":
            entries = access(doc, device_id=device["id"], terminal=terminal)
            assert [e["net"] for e in entries] == [device["terminals"][terminal]]
    for role in ("vdd", "vss", "n_body", "p_body"):
        assert len(access(doc, role=role)) == 1


@pytest.mark.parametrize("name", CASES)
def test_curated_gf180mcu_drc_is_clean(name, tmp_path):
    drawn(name, tmp_path / "row.gds")
    report = run_drc(str(tmp_path / "row.gds"), "gf180mcu")
    assert (report["status"], report["violations"]) == ("clean", [])
    assert set(EXERCISED) <= set(report["coverage"]["rules_checked"])


def test_drc_sees_a_tie_outside_its_well(tmp_path):
    """Negative control: an n-well 500 short of the n+ tie must fire DF.4d."""
    row, plan = case("chain")
    doc = build(row, plan)
    loaded, top = written(doc, tmp_path / "row.gds")
    index = loaded.layer(*doc["layers"]["Nwell"])
    well = next(s["box_dbu"] for s in doc["shapes"] if s["role"] == "well")
    top.shapes(index).clear()
    top.shapes(index).insert(box([well[0], well[1], well[2], well[3] - 500]))
    loaded.write(str(tmp_path / "short.gds"))
    report = run_drc(str(tmp_path / "short.gds"), "gf180mcu")
    assert "nwell.enclosing.comp.1" in {v["rule"] for v in report["violations"]}


@pytest.mark.parametrize("check", [INSIDE, OUTSIDE], ids=["inside", "outside"])
@pytest.mark.parametrize("name", CASES)
def test_every_diffusion_point_is_within_20um_of_its_tie(name, check, tmp_path):
    subject, taps, island = check
    drawn(name, tmp_path / "row.gds")
    path = str(tmp_path / "row.gds")
    report = run_tap_distance(path, subject, taps, 20.0, island=island)
    assert (report["status"], report["violation_count"]) == ("pass", 0)
    if island:
        assert report["islands"] and all(i["tap_count"] for i in report["islands"])
    # Negative control: the same check fails when the reach is too small.
    near = run_tap_distance(path, subject, taps, 0.1, island=island)
    assert near["status"] == "fail" and near["violation_count"] >= 1
    assert {v["rule"] for v in near["violations"]} == {"tap_distance.too_far"}


@pytest.mark.parametrize("variant", ["gf180mcuA", "gf180mcuD"])
@pytest.mark.parametrize("name", CASES)
def test_router_grid_accepts_the_handoff(name, variant):
    """Every rail and tie pad holds a node of its own net's grid."""
    row, plan = case(name)
    doc = build(row, plan)
    for net in sorted({a["net"] for a in doc["access"]}):
        grid = build_row_grid(
            pdk="gf180mcu",
            variant=variant,
            dbu_um=doc["dbu_um"],
            bounds_dbu=doc["bounds_dbu"],
            access=doc["access"],
            obstacles=doc["obstacles"],
            net=net,
        )
        for entry, reached in zip(doc["access"], grid["access"], strict=True):
            if entry["net"] == net and "role" in entry:
                assert reached["nodes"], entry


def inverter():
    return tied(cell({"N1": ("Z", "A", "VSS")}, {"P1": ("Z", "A", "VDD")}))


def sized_inverter(length=280, width=1000, models=("nfet_03v3", "pfet_03v3")):
    row = inverter()
    row["pdk"] = "gf180mcu"
    for device, model in zip(row["devices"], models, strict=True):
        device.update(model=model, w_dbu=width, l_dbu=length)
        device.update(w_um=width / 1000, l_um=length / 1000)
    return row


@pytest.mark.parametrize(
    "models",
    [("nfet_03v3", "pfet_03v3"), ("nfet", "pfet"), ("nmos", "pmos")],
)
def test_3v3_and_generic_models_complete(models):
    row = sized_inverter(models=models)
    assert build(row, plan_row(row))["pdk"] == "gf180mcu"


@pytest.mark.parametrize("model", ["nfet_05v0", "nfet_06v0", "nfet_06v0_nvt"])
def test_5v_and_6v_models_are_refused(model):
    """No MV device is drawn as a 3.3V one."""
    row = sized_inverter(length=800, models=(model, "pfet_03v3"))
    with pytest.raises(RowError) as exc:
        build(row, plan_row(row))
    assert (exc.value.code, str(exc.value)) == (
        "unsupported_model",
        f"N1: no stack for {model}",
    )


def test_gate_length_below_pl2_is_refused():
    row = sized_inverter(length=270)
    with pytest.raises(RowError) as exc:
        build(row, plan_row(row))
    assert (exc.value.code, str(exc.value)) == (
        "invalid_geometry",
        "N1: L 270 DBU is below the 280 DBU minimum gate length (PL.2)",
    )


def test_diffusion_beyond_the_20um_tap_reach_is_refused():
    """A strip of width W ends W + 485 from its tie: 19510 fits, 19515 not."""
    row = sized_inverter(width=19510)
    assert build(row, plan_row(row))["bounds_dbu"][3] > 2 * 19510
    row = sized_inverter(width=19515)
    with pytest.raises(RowError) as exc:
        build(row, plan_row(row))
    assert (exc.value.code, str(exc.value)) == (
        "no_room",
        "n diffusion must be within 20 um of its tap",
    )


def test_determinism_and_database_unit():
    """Half the database unit doubles every coordinate, pads included."""
    row = gf180mcu(tied(CHAIN), "fet")
    coarse = build(row, CHAIN_PLAN)
    assert complete_row_geometry(row, schedule_row(row, CHAIN_PLAN)) == coarse
    for device in row["devices"]:
        device["w_dbu"], device["l_dbu"] = 2 * device["w_dbu"], 2 * device["l_dbu"]
    row["dbu_um"] = 0.0005
    fine = build(row, CHAIN_PLAN)
    for key in ("shapes", "access", "obstacles"):
        assert [s["box_dbu"] for s in fine[key]] == [
            [2 * v for v in s["box_dbu"]] for s in coarse[key]
        ]
