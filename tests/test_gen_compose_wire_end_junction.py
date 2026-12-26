"""A leg that starts where same-net metal ends must not leave a width neck.

Issue #11063: a leg that begins at the flat end of a same-net wire -- a
block's own rail, or an earlier leg of the same request -- and leaves
perpendicular to it composed ``routed: true``, and only ``klt drc`` reported
the sub-minimum width the two reentrant corners leave across the missing
corner square. Covers the ``klayout.db`` decision on its own and the
``compose()`` regressions on both decks.
"""

from __future__ import annotations

import pytest
from klayout.db import Box, Path, Point, Region

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_own_block_approach import own_block_approach_conflict
from klayout_tools.gen_compose_same_net import (
    SameNetLegLedger,
    introduced_neck,
    own_block_neck_conflict,
)
from test_gen_compose import both_pdk_root as both_pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

DBU = 0.001
MET1 = (68, 20)
WIDTH = 0.17
RULE = (0.14, "met1.width.1")
RAIL_END = (5.0, 0.0)
PAD = (5.0, 5.0)

#: (variant, route role, its layer, route width, deck, width rule)
DECKS = [
    ("sky130A", "metal2", (68, 20), 0.17, "sky130", "met1.width.1"),
    ("gf180mcuD", "metal", (34, 0), 0.23, "gf180mcu", "metal1.width.1"),
]


def _um(value: float) -> int:
    return round(value / DBU)


def _wire(*points: tuple[float, float], width: float = WIDTH) -> Region:
    return Region(Path([Point(_um(x), _um(y)) for x, y in points], _um(width)))


def _box(x0: float, y0: float, x1: float, y1: float) -> Box:
    return Box(_um(x0), _um(y0), _um(x1), _um(y1))


def _block(tmp_path, block_id, layer, shapes, ports):
    """A ``blocks[].cell`` entry: one cell on ``layer`` drawing ``shapes``."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = DBU
    cell = layout.create_cell(block_id)
    for shape in shapes:
        cell.shapes(layout.layer(*layer)).insert(shape)
    gds_path = str(tmp_path / f"{block_id}.gds")
    layout.write(gds_path)
    return {
        "id": block_id,
        "cell": {"gds_path": gds_path, "cell_name": block_id, "ports": ports},
    }


def _port(layer, x_um, y_um, width, direction_deg, name="P"):
    return {
        "name": name,
        "layer": {"layer": layer[0], "datatype": layer[1]},
        "x_um": x_um,
        "y_um": y_um,
        "width_um": width,
        "direction_deg": direction_deg,
    }


def _pin(block, name="P"):
    return {"block": block, "port": name}


def _pad_shapes():
    """A square that clears the deck's minimum area rule on its own."""
    return [_box(-0.175, -0.175, 0.175, 0.175)]


def _request(pdk_root, blocks, origins, net, *, role, width, output, name):
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": blocks,
        "placement": {
            "strategy": "explicit",
            "order": [block["id"] for block in blocks],
            "origins_um": origins,
        },
        "connectivity": [net],
        "routing": {"layer_role": role, "width_um": width},
        "options": {"cell_name": name, "output": str(output)},
    }


def _junction_request(
    tmp_path,
    pdk_root,
    output,
    *,
    role="metal2",
    layer=MET1,
    width=WIDTH,
    extend_um=0.0,
):
    """A strap on ``layer`` from the flat end of a same-net rail up to a pad."""
    rail = _block(
        tmp_path,
        "rail",
        layer,
        [Path([Point(0, 0), Point(_um(RAIL_END[0] + extend_um), 0)], _um(width))],
        [_port(layer, *RAIL_END, width, 90)],
    )
    pad = _block(
        tmp_path, "pad", layer, _pad_shapes(), [_port(layer, 0.0, 0.0, width, 270)]
    )
    net = {"net": "N1", "layer_role": role, "pins": [_pin("rail"), _pin("pad")]}
    return _request(
        pdk_root,
        [rail, pad],
        {"rail": {"x": 0.0, "y": 0.0}, "pad": {"x": PAD[0], "y": PAD[1]}},
        net,
        role=role,
        width=width,
        output=output,
        name="junction_top",
    )


def _two_leg_request(tmp_path, pdk_root, output, legs):
    """A three-pin net whose first leg runs east into ``P`` and whose second
    leaves ``P`` northward. ``P`` sits on a block that draws no met1 there, so
    the metal the second leg meets is the first leg's own flat end."""
    src = _block(
        tmp_path, "src", MET1, _pad_shapes(), [_port(MET1, 0.0, 0.0, WIDTH, 0, "A")]
    )
    mid = _block(
        tmp_path,
        "mid",
        (67, 20),
        [_box(-0.5, -0.5, 0.5, 0.5)],
        [_port(MET1, 0.0, 0.0, WIDTH, 90)],
    )
    pad = _block(
        tmp_path, "pad", MET1, _pad_shapes(), [_port(MET1, 0.0, 0.0, WIDTH, 270, "B")]
    )
    net = {
        "net": "N1",
        "layer_role": "metal2",
        "pins": [_pin("src", "A"), _pin("mid"), _pin("pad", "B")],
        "legs": legs,
    }
    return _request(
        pdk_root,
        [src, mid, pad],
        {
            "src": {"x": 1.0, "y": 0.0},
            "mid": {"x": RAIL_END[0], "y": RAIL_END[1]},
            "pad": {"x": PAD[0], "y": PAD[1]},
        },
        net,
        role="metal2",
        width=WIDTH,
        output=output,
        name="two_leg_top",
    )


A, P, B = _pin("src", "A"), _pin("mid"), _pin("pad", "B")
END_TO_END_LEGS = [{"from_pin": A, "to_pin": P}, {"from_pin": P, "to_pin": B}]


def _rule_counts(request, deck):
    return run_drc(str(request["options"]["output"]), deck[4])["rule_counts"]


def _past_the_end_waypoints(width: float) -> list[list[float]]:
    """Run on past the rail's end before turning, then come back to the pad."""
    return [
        [RAIL_END[0] + width / 2, RAIL_END[1]],
        [RAIL_END[0] + width / 2, 4.0],
        [PAD[0], 4.0],
    ]


# --------------------------------------------------------------------------- #
# compose(): the leg meets a block's own wire
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("deck", DECKS, ids=[deck[0] for deck in DECKS])
def test_perpendicular_leg_at_a_flat_wire_end_is_declined_naming_the_junction(
    tmp_path, both_pdk_root, deck
):
    variant, role, layer, width, _, rule = deck
    request = _junction_request(
        tmp_path,
        both_pdk_root,
        tmp_path / "junction.gds",
        role=role,
        layer=layer,
        width=width,
    )
    request["pdk"]["variant"] = variant

    report = compose(request)

    net = report["nets"][0]
    assert net["routed"] is False
    assert report["unrouted_nets"] == ["N1"]
    reason = net["legs"][0]["reason"]
    assert f"'{rule}'" in reason
    assert "at (5, 0)" in reason
    assert "block 'rail'" in reason
    assert "issue #11063" in reason
    counts = _rule_counts(request, deck)
    assert rule not in counts, counts


@pytest.mark.parametrize("deck", DECKS, ids=[deck[0] for deck in DECKS])
@pytest.mark.parametrize("shape", ["straight", "extended-rail", "past-the-end"])
def test_clean_junction_shapes_stay_routed(tmp_path, both_pdk_root, deck, shape):
    variant, role, layer, width, _, rule = deck
    request = _junction_request(
        tmp_path,
        both_pdk_root,
        tmp_path / f"{shape}.gds",
        role=role,
        layer=layer,
        width=width,
        extend_um=width / 2 if shape == "extended-rail" else 0.0,
    )
    request["pdk"]["variant"] = variant
    if shape == "straight":
        request["blocks"][0]["cell"]["ports"][0]["direction_deg"] = 0
        request["blocks"][1]["cell"]["ports"][0]["direction_deg"] = 180
        request["placement"]["origins_um"]["pad"] = {"x": 9.0, "y": 0.0}
    elif shape == "past-the-end":
        request["blocks"][0]["cell"]["ports"][0]["direction_deg"] = 0
        request["connectivity"][0]["waypoints_um"] = _past_the_end_waypoints(width)

    report = compose(request)

    net = report["nets"][0]
    assert [leg["routed"] for leg in net["legs"]] == [True], net["legs"]
    assert net["routed"] is True
    assert report["unrouted_nets"] == []
    counts = _rule_counts(request, deck)
    assert counts == {}, counts


# --------------------------------------------------------------------------- #
# compose(): the leg meets an earlier leg of the same request
# --------------------------------------------------------------------------- #


def test_second_leg_leaving_the_flat_end_of_an_earlier_leg_is_declined(
    tmp_path, both_pdk_root
):
    request = _two_leg_request(
        tmp_path, both_pdk_root, tmp_path / "two_legs.gds", END_TO_END_LEGS
    )

    report = compose(request)

    # The bundle's spanning tree falls back to A -> B as one leg, which draws
    # the turn as a single clean corner, so the net still routes.
    net = report["nets"][0]
    assert net["routed"] is True
    assert report["unrouted_nets"] == []
    first, second, *rest = net["legs"]
    assert first["routed"] is True
    assert second["routed"] is False
    assert "'met1.width.1'" in second["reason"]
    assert "at (5, 0)" in second["reason"]
    assert "an earlier leg of this same net" in second["reason"]
    assert [leg["routed"] for leg in rest] == [True]
    assert _rule_counts(request, DECKS[0]) == {}


@pytest.mark.parametrize(
    "legs",
    [
        pytest.param(
            [
                {
                    "from_pin": {"block": "src", "port": "A"},
                    "to_pin": {"block": "pad", "port": "B"},
                    "waypoints_um": [[5.0, 0.0]],
                }
            ],
            id="one-L-legged",
        ),
        pytest.param(
            [
                END_TO_END_LEGS[0],
                {
                    **END_TO_END_LEGS[1],
                    "waypoints_um": _past_the_end_waypoints(WIDTH),
                },
            ],
            id="past-the-end",
        ),
    ],
)
def test_the_turn_drawn_clean_keeps_both_legs_routed(tmp_path, both_pdk_root, legs):
    request = _two_leg_request(tmp_path, both_pdk_root, tmp_path / "clean.gds", legs)
    # The past-the-end variant leaves P eastward first, so P faces east.
    request["blocks"][1]["cell"]["ports"][0]["direction_deg"] = 0

    report = compose(request)

    net = report["nets"][0]
    assert all(leg["routed"] for leg in net["legs"]), net["legs"]
    assert net["routed"] is True
    assert report["unrouted_nets"] == []
    assert _rule_counts(request, DECKS[0]) == {}


# --------------------------------------------------------------------------- #
# the decision on pure klayout.db geometry
# --------------------------------------------------------------------------- #


def test_introduced_neck_is_the_width_across_the_missing_corner_square():
    neck = introduced_neck(_wire((0, 0), RAIL_END), _wire(RAIL_END, PAD), _um(0.14))

    assert neck is not None
    assert neck.distance() == _um(WIDTH * 2**0.5 / 2)
    assert neck.bbox().contains(Point(_um(RAIL_END[0]), _um(RAIL_END[1])))


@pytest.mark.parametrize(
    "accepted, candidate",
    [
        pytest.param(
            _wire((0, 0), RAIL_END),
            _wire(RAIL_END, (9.0, 0.0)),
            id="straight-continuation",
        ),
        pytest.param(
            _wire((0, 0), (5.0, 0.0)),
            _wire((2.5, 0.0), (2.5, 5.0)),
            id="T-junction",
        ),
        pytest.param(
            _wire((-1.0, 0.0), (6.0, 0.0)),
            _wire((5.0, -1.0), (5.0, 6.0)),
            id="X-crossing",
        ),
        pytest.param(_wire((3.0, 0.0), RAIL_END, PAD), Region(), id="empty-candidate"),
        pytest.param(
            _wire((0, 0), (5.085, 0.0)),
            _wire(RAIL_END, PAD),
            id="wire-run-past-the-junction",
        ),
        pytest.param(
            _wire((0, 0), RAIL_END, width=0.3),
            _wire(RAIL_END, PAD),
            id="wider-wire",
        ),
        pytest.param(
            _wire((0, 0), RAIL_END),
            _wire((5.0, 0.086), PAD),
            id="near-miss-never-merges",
        ),
    ],
)
def test_introduced_neck_reports_nothing_clean(accepted, candidate):
    assert introduced_neck(accepted, candidate, _um(0.14)) is None


def test_introduced_neck_leaves_a_neck_the_accepted_metal_carries_alone():
    """The 0.1um wire is already sub-rule where it is; a leg that only ends a
    route width away from it adds nothing and is not blamed for it."""
    thin = _wire((0, 0), (5.0, 0.0), width=0.1)
    assert thin.merged().width_check(_um(0.14)).count() > 0

    assert introduced_neck(thin, _wire((5.2, -1.0), (5.2, 1.0)), _um(0.14)) is None


def test_own_block_neck_conflict_names_the_block_the_rule_and_the_junction():
    candidate = _wire(RAIL_END, PAD)
    geometry = {"region": _wire((0, 0), RAIL_END), "dbu": DBU}

    conflict = own_block_neck_conflict(
        candidate, geometry, MET1, RULE, "rail", [RAIL_END, PAD]
    )

    assert conflict is not None
    assert conflict.climbable is True
    assert "0.12um-wide neck at (5, 0)" in conflict.reason
    assert "block 'rail''s own drawn geometry" in conflict.reason
    assert "'met1.width.1'" in conflict.reason


@pytest.mark.parametrize(
    "geometry, rule",
    [
        pytest.param(None, RULE, id="block-draws-nothing-there"),
        pytest.param(
            {"region": _wire((0, 0), RAIL_END), "dbu": DBU}, None, id="no-width-rule"
        ),
        pytest.param(
            {"region": _wire((0, 0), RAIL_END), "dbu": DBU},
            (0.0, "subgrid"),
            id="subgrid-rule",
        ),
    ],
)
def test_own_block_neck_conflict_without_metal_or_rule(geometry, rule):
    assert (
        own_block_neck_conflict(
            _wire(RAIL_END, PAD), geometry, MET1, rule, "rail", [RAIL_END, PAD]
        )
        is None
    )


def test_own_block_approach_passes_a_block_that_draws_nothing_on_the_layer():
    leg = ([RAIL_END, PAD], WIDTH, [], [])

    assert (
        own_block_approach_conflict(
            "rail",
            None,
            layer=MET1,
            leg=leg,
            footprint=_wire(RAIL_END, PAD),
            spacing=(0.17, "met1.space.1"),
            width_rule=RULE,
        )
        is None
    )


def test_ledger_declines_the_neck_against_an_earlier_leg_naming_the_junction():
    ledger = SameNetLegLedger(lambda layer: None, DBU, lambda layer: RULE)
    accepted = {MET1: _wire((0, 0), RAIL_END)}
    assert ledger.neck_verdict(accepted, [RAIL_END]) is None

    ledger.record(accepted)
    conflict = ledger.neck_verdict({MET1: _wire(RAIL_END, PAD)}, [RAIL_END, PAD])

    assert conflict is not None
    assert "0.12um-wide neck at (5, 0)" in conflict.reason
    assert "an earlier leg of this same net" in conflict.reason
    assert "'met1.width.1'" in conflict.reason
    assert conflict.climbable is True


def test_ledger_names_the_neck_itself_when_no_leg_point_sits_in_it():
    ledger = SameNetLegLedger(lambda layer: None, DBU, lambda layer: RULE)
    ledger.record({MET1: _wire((0, 0), RAIL_END)})

    conflict = ledger.neck_verdict({MET1: _wire(RAIL_END, PAD)}, [])

    assert conflict is not None
    assert "at (4.957, 0.042)" in conflict.reason


@pytest.mark.parametrize(
    "width_for",
    [
        pytest.param(None, id="no-width-lookup"),
        pytest.param(lambda layer: None, id="layer-without-a-width-rule"),
        pytest.param(lambda layer: (0.0004, "subgrid"), id="sub-grid-rule"),
    ],
)
def test_ledger_without_a_usable_width_rule_declines_no_neck(width_for):
    ledger = SameNetLegLedger(lambda layer: None, DBU, width_for)
    ledger.record({MET1: _wire((0, 0), RAIL_END)})
    candidate = {MET1: _wire(RAIL_END, PAD)}

    assert ledger.neck_verdict(candidate, [RAIL_END, PAD]) is None
    # The spacing verdict is a separate question, untouched by the neck.
    spacing_only = SameNetLegLedger(lambda layer: (0.17, "met1.space.1"), DBU)
    spacing_only.record({MET1: _wire((0, 0), RAIL_END)})
    assert spacing_only.verdict(candidate) is None
