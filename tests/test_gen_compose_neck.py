"""The same-net width neck decision on pure ``klayout.db`` geometry (#11063).

``compose()``-level regressions are in
``test_gen_compose_wire_end_junction.py``.
"""

from __future__ import annotations

import pytest
from klayout.db import Point, Region

from klayout_tools.gen_compose_neck import introduced_neck
from klayout_tools.gen_compose_own_block_approach import own_block_approach_conflict
from klayout_tools.gen_compose_same_net import SameNetLegLedger
from test_gen_compose_wire_end_junction import (
    DBU,
    MET1,
    PAD,
    RAIL_END,
    RULE,
    WIDTH,
    _um,
    _wire,
)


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


@pytest.mark.parametrize(
    "candidate",
    [
        pytest.param(_wire((5.0, 0.0), (9.0, 0.0), width=0.3), id="covers-the-end"),
        pytest.param(_wire((3.0, -1.0), (3.0, 1.0), width=0.3), id="splits-it"),
    ],
)
def test_introduced_neck_ignores_what_survives_of_an_existing_neck(candidate):
    thin = _wire((0, 0), (5.5, 0.0), width=0.1)

    assert introduced_neck(thin, candidate, _um(0.14)) is None


@pytest.mark.parametrize(
    "junction, text",
    [
        ((213.7, 30.635), "at (213.7, 30.635)"),
        ((12345.675, 1299.125), "at (12345.675, 1299.125)"),
    ],
)
def test_the_junction_is_named_on_the_layout_grid(junction, text):
    x, y = junction
    ledger = SameNetLegLedger(lambda layer: None, DBU, lambda layer: RULE)
    ledger.record({MET1: _wire((x - 5.0, y), junction)})

    conflict = ledger.neck_verdict(
        {MET1: _wire(junction, (x, y + 5.0))}, [junction, (x, y + 5.0)]
    )

    assert conflict is not None
    assert text in conflict.reason


def _block_ledger(shapes, *, rule=RULE, routed=()):
    """A ledger for net ``N1`` whose one block, ``rail``, draws ``shapes``."""
    return SameNetLegLedger(
        lambda layer: None,
        DBU,
        lambda layer: rule,
        net_label="N1",
        routed=routed,
        block_geometry=lambda block_id, layer, dbu: (
            None if shapes is None else {"region": shapes, "dbu": dbu}
        ),
        block_ids=["rail"],
    )


def test_ledger_names_the_block_the_rule_and_the_junction():
    ledger = _block_ledger(_wire((0, 0), RAIL_END))

    conflict = ledger.neck_verdict(
        {MET1: _wire(RAIL_END, PAD)}, [RAIL_END, PAD], route_layer=MET1
    )

    assert conflict is not None
    assert conflict.climbable is True
    assert "0.12um-wide neck at (5, 0)" in conflict.reason
    assert "block 'rail''s own drawn geometry" in conflict.reason
    assert "'met1.width.1'" in conflict.reason


@pytest.mark.parametrize(
    "shapes, route_layer",
    [
        pytest.param(None, MET1, id="block-draws-nothing-there"),
        pytest.param(_wire((0, 0), RAIL_END), None, id="pads-only-no-wire"),
    ],
)
def test_ledger_passes_what_meets_no_metal_of_the_net(shapes, route_layer):
    ledger = _block_ledger(shapes)
    candidate = {MET1: _wire(RAIL_END, PAD)}

    assert ledger.neck_verdict(candidate, [], route_layer=route_layer) is None


@pytest.mark.parametrize("net, declined", [("N1", True), ("N2", False)])
def test_ledger_reads_earlier_wires_of_its_own_net_label_only(net, declined):
    routed = [(net, frozenset(), MET1, _wire((0, 0), RAIL_END))]
    ledger = _block_ledger(None, routed=routed)

    conflict = ledger.neck_verdict({MET1: _wire(RAIL_END, PAD)}, [])

    assert (conflict is not None) is declined


def test_own_block_approach_passes_a_block_that_draws_nothing_on_the_layer():
    leg = ([RAIL_END, PAD], WIDTH, [], [])

    assert (
        own_block_approach_conflict(
            "rail", None, layer=MET1, leg=leg, spacing=(0.17, "met1.space.1")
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
