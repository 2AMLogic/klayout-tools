"""Check the complementary row planner against explicit circuit witnesses."""

import copy
import json

import pytest

from cmos_row_plan_support import cell, circuit, fixture, score, trail
from klayout_tools import cmos_row_plan
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_plan import RowPlanError, plan_row

NAND2 = [
    "MP1 Z A VDD VDD pfet",
    "MP2 Z B VDD VDD pfet",
    "MN1 Z A N1 VSS nfet",
    "MN2 N1 B VSS VSS nfet",
]
AOI21 = [  # Z = not (A and B or C)
    "MP1 X A VDD VDD pfet",
    "MP2 X B VDD VDD pfet",
    "MP3 Z C X VDD pfet",
    "MN1 Z A N1 VSS nfet",
    "MN2 N1 B VSS VSS nfet",
    "MN3 Z C VSS VSS nfet",
]
MUX = [
    "MP1 I1 SB Z VDD pfet",
    "MP2 I2 S Z VDD pfet",
    "MN1 I1 S Z VSS nfet",
    "MN2 I2 SB Z VSS nfet",
]
PATHS = [
    "MP1 X0 A X1 VDD pfet",
    "MP2 X1 C X2 VDD pfet",
    "MP3 X2 B VDD VDD pfet",
    "MN1 X0 A X1 VSS nfet",
    "MN2 X1 B X2 VSS nfet",
    "MN3 X2 C VSS VSS nfet",
]
SPLIT = ["MP1 X1 A VDD VDD pfet", "MN1 X1 A X2 VSS nfet", "MN2 X3 B X4 VSS nfet"]


def pairs(*entries):
    return [dict(zip(("n", "p", "net"), entry, strict=True)) for entry in entries]


@pytest.mark.parametrize(
    "cards,strips,breaks,gates,expected",
    [
        (
            NAND2,
            {"n": "MN1[Z-N1] MN2[N1-VSS]", "p": "MP1[VDD-Z] MP2[Z-VDD]"},
            {"n": [], "p": []},
            pairs(("MN1", "MP1", "A"), ("MN2", "MP2", "B")),
            (0, 2),
        ),
        (
            AOI21,
            {
                "n": "MN1[Z-N1] MN2[N1-VSS] MN3[VSS-Z]",
                "p": "MP1[X-VDD] MP2[VDD-X] MP3[X-Z]",
            },
            {"n": [], "p": []},
            pairs(("MN1", "MP1", "A"), ("MN2", "MP2", "B"), ("MN3", "MP3", "C")),
            (0, 3),
        ),
        (
            MUX,
            {"n": "MN1[I1-Z] MN2[Z-I2]", "p": "MP2[I2-Z] MP1[Z-I1]"},
            {"n": [], "p": []},
            pairs(("MN1", "MP2", "S"), ("MN2", "MP1", "SB")),
            (0, 2),
        ),
        (
            PATHS,
            {
                "n": "MN1[X0-X1] MN2[X1-X2] MN3[X2-VSS]",
                "p": "MP1[X0-X1] MP2[X1-X2] MP3[X2-VDD]",
            },
            {"n": [], "p": []},
            pairs(("MN1", "MP1", "A"), ("MN2", "MP3", "B")),
            (0, 2),
        ),
        (
            SPLIT,
            {"n": "MN1[X2-X1] | MN2[X4-X3]", "p": "MP1[VDD-X1]"},
            {"n": ["MN2"], "p": []},
            pairs(("MN1", "MP1", "A")),
            (1, 1),
        ),
    ],
)
def test_witnesses(tmp_path, cards, strips, breaks, gates, expected):
    row = circuit(tmp_path, cards)
    plan = plan_row(row)
    assert plan["schema_version"] == "klt.cmos_row.plan/1"
    assert trail(row, plan) == strips
    assert plan["breaks_before"] == breaks
    assert plan["gate_pairs"] == gates
    assert score(plan) == expected
    assert json.loads(json.dumps(plan)) == plan == plan_row(row)


def test_objective_priority(tmp_path):
    """Three pairs with one break lose to two pairs with none (PATHS witness)."""
    plan = plan_row(circuit(tmp_path, PATHS))
    assert score(plan) == (0, 2)
    assert [g["net"] for g in plan["gate_pairs"]] == ["A", "B"]


def test_repeated_gate_nets_and_ties(tmp_path):
    cards = ["MP1 X A VDD VDD pfet", "MP2 Y B VDD VDD pfet"]
    cards += [f"MN{k} X {g} Y VSS nfet" for k, g in ((1, "A"), (2, "A"), (3, "B"))]
    row = circuit(tmp_path, cards)
    plan = plan_row(row)
    assert trail(row, plan) == {
        "n": "MN1[Y-X] MN2[X-Y] MN3[Y-X]",
        "p": "MP1[X-VDD] MP2[VDD-Y]",
    }
    assert plan["gate_pairs"] == pairs(("MN1", "MP1", "A"), ("MN3", "MP2", "B"))


def conducts(row, polarity, on, start, end):
    """Whether the switched-on devices of one polarity join two nets."""
    reached = {start}
    for _ in row["devices"]:
        for device in row["devices"]:
            terminals = device["terminals"]
            ends = {terminals["D"], terminals["S"]}
            if (
                device["polarity"] == polarity
                and terminals["G"] in on
                and ends & reached
            ):
                reached |= ends
    return end in reached


@pytest.mark.parametrize("bits", range(8))
def test_aoi21_witness_function(tmp_path, bits):
    row = circuit(tmp_path, AOI21)
    high = {net for i, net in enumerate("ABC") if bits >> i & 1}
    pulled_down = {"A", "B"} <= high or "C" in high
    assert conducts(row, "n", high, "Z", "VSS") == pulled_down
    assert conducts(row, "p", set("ABC") - high, "Z", "VDD") != pulled_down


@pytest.mark.parametrize("pdk,prefix", [("sky130", "X"), ("gf180mcu", "M")])
def test_fixture_rows(pdk, prefix):
    n1, n2, p = (prefix + name for name in ("N1", "N2", "P"))
    row = fixture(pdk)
    plan = plan_row(row)
    assert trail(row, plan) == {"n": f"{n1}[Z-MID] {n2}[MID-Vn]", "p": f"{p}[Vp-Z]"}
    assert plan["breaks_before"] == {"n": [], "p": []}
    assert plan["gate_pairs"] == pairs((n1, p, "Bias"))
    assert plan == plan_row(row) == plan_row(fixture(pdk, {"p": [p]}))


@pytest.mark.parametrize("pdk,prefix", [("sky130", "X"), ("gf180mcu", "M")])
def test_legal_pinned_order(pdk, prefix):
    n1, n2, p = (prefix + name for name in ("N1", "N2", "P"))
    plan = plan_row(fixture(pdk, {"n": [n2, n1]}))
    assert plan["rows"]["n"] == [
        {"id": n2, "left": "S", "right": "D"},
        {"id": n1, "left": "S", "right": "D"},
    ]
    assert plan["gate_pairs"] == pairs((n2, p, "Bias"))
    plan = plan_row(fixture(pdk, {"n": [n1, n2]}))
    assert [o["left"] for o in plan["rows"]["n"]] == ["D", "D"]
    assert plan["breaks_before"] == {"n": [], "p": []}


def test_pinned_orientation_ties_and_loops(tmp_path):
    cards = ["MP1 X A VDD VDD pfet", "MN1 X A Y VSS nfet", "MN2 Y B X VSS nfet"]
    plan = plan_row(circuit(tmp_path, cards, {"n": ["MN1", "MN2"]}))
    assert [o["left"] for o in plan["rows"]["n"]] == ["S", "S"]
    cards = ["MP1 X A VDD VDD pfet", "MN1 W G X VSS nfet", "MN2 X H X VSS nfet"]
    cards += ["MN3 X J U VSS nfet"]
    plan = plan_row(circuit(tmp_path, cards, {"n": ["MN1", "MN2", "MN3"]}))
    assert [(o["id"], o["left"], o["right"]) for o in plan["rows"]["n"]] == [
        ("MN1", "D", "S"),
        ("MN2", "S", "D"),
        ("MN3", "D", "S"),
    ]


def test_pinned_empty_polarity():
    plan = plan_row(cell({"N1": ("a", "A", "b")}, {}, {"p": []}))
    assert plan["rows"] == {"n": [{"id": "N1", "left": "S", "right": "D"}], "p": []}
    assert plan["breaks_before"] == {"n": [], "p": []}
    assert plan["gate_pairs"] == []


def test_omitted_pinned_order():
    row = fixture("sky130")
    unpinned = plan_row(row)
    del row["pinned_order"]
    assert plan_row(row) == unpinned


@pytest.mark.parametrize(
    "pinned,named",
    [
        (["MN1", "MN2"], ("MN1", "MN2")),
        (["MN2", "MN1"], ("MN2", "MN1")),
    ],
)
def test_pinned_neighbors_on_disjoint_nets(tmp_path, pinned, named):
    with pytest.raises(RowPlanError) as exc:
        plan_row(circuit(tmp_path, SPLIT, {"n": pinned}))
    assert exc.value.code == "pinned_adjacency_conflict"
    assert isinstance(exc.value, RowError)
    assert (
        str(exc.value)
        == f"n strip: pinned neighbors {named[0]} and {named[1]} cannot share diffusion"
    )


FORK = [
    "MP1 X A VDD VDD pfet",
    "MN1 W G X VSS nfet",
    "MN2 X H Y VSS nfet",
    "MN3 X J V VSS nfet",
]
P_FORK = [
    "MN1 X A VSS VSS nfet",
    "MP1 W G X VDD pfet",
    "MP2 X H Y VDD pfet",
    "MP3 X J V VDD pfet",
]


@pytest.mark.parametrize(
    "cards,pinned,polarity,named",
    [
        (FORK, {"n": ["MN1", "MN2", "MN3"]}, "n", ("MN2", "MN3")),
        (FORK, {"n": ["MN3", "MN2", "MN1"]}, "n", ("MN2", "MN1")),
        (P_FORK, {"p": ["MP1", "MP2", "MP3"]}, "p", ("MP2", "MP3")),
        (P_FORK, {"p": ["MP3", "MP2", "MP1"]}, "p", ("MP2", "MP1")),
    ],
)
def test_pinned_middle_device_cannot_face_both_sides(
    tmp_path, cards, pinned, polarity, named
):
    """Edges (a, x), (x, b), (x, c): each pair shares a net, the middle cannot."""
    with pytest.raises(RowPlanError) as exc:
        plan_row(circuit(tmp_path, cards, pinned))
    assert exc.value.code == "pinned_adjacency_conflict"
    assert str(exc.value) == (
        f"{polarity} strip: pinned neighbors {named[0]} and {named[1]} "
        "cannot share diffusion"
    )


@pytest.mark.parametrize("polarity", ["n", "p"])
def test_impossible_pin_precedes_search_limit(polarity):
    free = {f"F{i}": ("a", "A", "b") for i in range(16)}
    bad = {"M1": ("Z", "A", "VDD"), "M2": ("U", "A", "V")}
    strips = (bad, free) if polarity == "n" else (free, bad)
    with pytest.raises(RowPlanError) as exc:
        plan_row(cell(*strips), max_nodes=0)
    assert exc.value.code == "search_limit"
    with pytest.raises(RowPlanError) as exc:
        plan_row(cell(*strips, {polarity: ["M1", "M2"]}), max_nodes=0)
    assert exc.value.code == "pinned_adjacency_conflict"
    assert str(exc.value).startswith(f"{polarity} strip: pinned neighbors M1 and M2")


def star(cards_per_polarity):
    n, p = {}, {}
    for k in range(cards_per_polarity):
        n[f"MN{2 * k + 1}"] = (f"i{2 * k + 1}", "SB", "o")
        n[f"MN{2 * k + 2}"] = ("o", "S", f"i{2 * k + 2}")
        p[f"MP{2 * k + 1}"] = ("o", "SB", f"j{2 * k + 1}")
        p[f"MP{2 * k + 2}"] = (f"j{2 * k + 2}", "S", "o")
    return cell(n, p)


@pytest.mark.parametrize(
    "limit,phase", [(0, "ordering the n strip"), (5_000, "comparing the two strips")]
)
def test_search_limit(limit, phase):
    row = star(3)
    plan = plan_row(row)
    assert plan_row(row, max_nodes=20_000) == plan
    assert score(plan) == (4, 6)
    with pytest.raises(RowPlanError) as exc:
        plan_row(row, max_nodes=limit)
    assert exc.value.code == "search_limit"
    assert str(exc.value) == (
        f"Search limit {limit} reached while {phase}; the optimum is not proven. "
        "Raise max_nodes"
    )


def test_reject_unaffordable_comparison_before_scoring(monkeypatch):
    # Eight parallel edges give 511 live states per strip. Their product alone
    # exceeds the default budget, even though both strips fit individually.
    n = {f"N{i}": ("a", "A", "b") for i in range(8)}
    p = {f"P{i}": ("c", "A", "d") for i in range(8)}

    def unexpected_scoring(*args):
        pytest.fail("Started building a score table larger than the remaining budget")

    monkeypatch.setattr(cmos_row_plan, "_scores", unexpected_scoring)
    with pytest.raises(RowPlanError, match="comparing the two strips") as exc:
        plan_row(cell(n, p))
    assert exc.value.code == "search_limit"


def test_exact_budget_with_dead_ends():
    # Each two-edge path discovers six states beyond the root. Two face
    # outward after their first edge and cannot finish without a break.
    row = cell(
        {"N1": ("a", "A", "b"), "N2": ("b", "B", "c")},
        {"P1": ("a", "A", "b"), "P2": ("b", "B", "c")},
    )
    limit = 2 * 6 + 5 * 5
    assert score(plan_row(row, max_nodes=limit)) == (0, 2)
    with pytest.raises(RowPlanError, match="comparing the two strips") as exc:
        plan_row(row, max_nodes=limit - 1)
    assert exc.value.code == "search_limit"


@pytest.mark.parametrize("long_strip", ["n", "p"])
def test_deep_pinned_order(long_strip):
    n = {f"N{i}": ("a", "A", "b") for i in range(1100 if long_strip == "n" else 1)}
    p = {f"P{i}": ("c", "A", "d") for i in range(1100 if long_strip == "p" else 1)}
    pinned = {"n": list(n), "p": list(p)}
    plan = plan_row(cell(n, p, pinned))
    assert plan["breaks_before"] == {"n": [], "p": []}
    assert plan["gate_pairs"] == pairs(("N0", "P0", "A"))
    for pol, ids in pinned.items():
        assert [d["id"] for d in plan["rows"][pol]] == ids


@pytest.mark.parametrize("limit", [-1, True, 1.5, "10", None])
def test_invalid_limit(limit):
    with pytest.raises(RowPlanError) as exc:
        plan_row(
            cell({"N1": ("a", "A", "b")}, {"P1": ("a", "A", "c")}), max_nodes=limit
        )
    assert exc.value.code == "invalid_limit"


def test_input_is_not_mutated():
    row = cell(
        {"N1": ("a", "A", "b"), "N2": ("b", "B", "c"), "N3": ("x", "A", "x")},
        {"P1": ("a", "B", "c"), "P2": ("c", "A", "a")},
    )
    before = copy.deepcopy(row)
    plan = plan_row(row)
    assert row == before
    assert sorted(o["id"] for o in plan["rows"]["n"]) == ["N1", "N2", "N3"]


@pytest.mark.parametrize(
    "change,code",
    [
        ({"schema_version": "klt.cmos_row.input/2"}, "invalid_input"),
        ({"devices": {}}, "invalid_input"),
        ({"pinned_order": []}, "invalid_input"),
        ({"pinned_order": None}, "invalid_input"),
        ({"pinned_order": {"x": []}}, "invalid_input"),
        ({"pinned_order": {"n": None}}, "invalid_order"),
        ({"pinned_order": {"n": ["N1", None]}}, "invalid_order"),
        ({"pinned_order": {"n": "N1"}}, "invalid_order"),
        ({"pinned_order": {"n": ["N1", "N1"]}}, "invalid_order"),
        ({"pinned_order": {"n": ["N2"]}}, "invalid_order"),
    ],
)
def test_invalid_documents(change, code):
    row = cell({"N1": ("a", "A", "b")}, {"P1": ("a", "A", "c")})
    with pytest.raises(RowPlanError) as exc:
        plan_row(row | change)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "device,code",
    [
        (
            {"id": "N1", "polarity": "p", "terminals": {"D": "a", "G": "A", "S": "b"}},
            "duplicate_device",
        ),
        (
            {"id": "n1", "polarity": "n", "terminals": {"D": "a", "G": "A", "S": "b"}},
            "duplicate_device",
        ),
        (
            {"id": "n1", "polarity": "p", "terminals": {"D": "a", "G": "A", "S": "b"}},
            "duplicate_device",
        ),
        (
            {"id": "N2", "polarity": [], "terminals": {"D": "a", "G": "A", "S": "b"}},
            "invalid_input",
        ),
        (
            {"id": "N2", "polarity": "p", "terminals": {"D": "a", "G": "A"}},
            "invalid_input",
        ),
        (
            {"id": "N2", "polarity": "x", "terminals": {"D": "a", "G": "A", "S": "b"}},
            "invalid_input",
        ),
        ("MN1", "invalid_input"),
    ],
)
def test_invalid_devices(device, code):
    row = cell({"N1": ("a", "A", "b")}, {"P1": ("a", "A", "c")})
    with pytest.raises(RowPlanError) as exc:
        plan_row(row | {"devices": row["devices"] + [device]})
    assert exc.value.code == code
