"""The pad-vs-pitch rejection measures the pad the writer draws (#8819).

``_landing_pad_conflict_reason`` used to rebuild every landing pad from its
own size calculation, which re-applied the 0.42um default over a smaller
``routing.landing_pad_size_um`` override. A legal pad was then blamed for a
backbone-only spacing miss, with a recommendation to request the override
already in use. The diagnostic now builds the writer's own
``drawn_landing_box`` from the resolver's ``drawn_side`` -- the box the #1520
own-block check already uses -- and reads the reported size back off it.

The default fixture uses sky130A met1 (68, 20) over via1 (68, 44), one cut at
(1, 1)um and dbu 0.001. A 0.32um pad spans 840..1160 dbu on each axis and the
default pad 790..1210. The default-size message cases live in
``test_gen_compose_landing_pad.py``, which sits at the 500-line file limit.
"""

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen_compose_landing_pads as pads
from klayout_tools.gen_compose import _VIA_LANDING_SIZE_UM, compose
from klayout_tools.gen_compose_pad_conflicts import _leg_route_conflict
from klayout_tools.gen_compose_routing import drawn_leg_footprint_region
from test_gen_compose_pad_block_contact import _cell_strip_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_MET1 = (68, 20)
_MET2 = (69, 20)
_VIA1 = (68, 44)
_DBU = 0.001
_OVERRIDE_UM = 0.32
_MET1_SPACE = (0.14, "met1.space.1")
#: The 0.32um pad the writer draws for the drop below, in dbu.
_DRAWN_PAD = kdb.Box(840, 840, 1160, 1160)


def _drop(**extra):
    drop = {
        "x_um": 1.0,
        "y_um": 1.0,
        "via_layer": _VIA1,
        "landing_layers": (_MET1,),
        "block_id": "a",
    }
    drop.update(extra)
    return drop


def _region(*boxes):
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region


def _spacing_lookup(_layer):
    return _MET1_SPACE


def test_backbone_only_spacing_miss_is_not_blamed_on_an_overridden_pad():
    """The issue's repro: the pad clears ``met1.space.1``, the backbone misses."""
    sizes = pads._make_landing_pad_side_um("sky130A", _OVERRIDE_UM)
    candidate = _region(kdb.Box(1000, 930, 1190, 1070), _DRAWN_PAD)
    neighbour = _region(kdb.Box(1320, 950, 1400, 1050))
    # The pad clears the rule by 0.02um; the backbone misses it by 0.01um.
    assert (_region(_DRAWN_PAD).sized(140) & neighbour).is_empty()
    assert not (candidate.sized(140) & neighbour).is_empty()

    conflict = _leg_route_conflict(
        "sky130A",
        [_drop()],
        _MET1,
        "other",
        candidate,
        neighbour,
        _DBU,
        sizes,
        _spacing_lookup,
        True,
    )
    # The nominal 0.42um pad misses spacing. Keep the leg on its plane even
    # though only the backbone accounts for the violation in the drawn layout.
    assert conflict.climbable is False
    assert conflict.reason == (
        "comes within 0.14um of already-routed net 'other' -- closer "
        "than the resolved deck's own 'met1.space.1' minimum same-layer "
        "spacing rule (no literal overlap, but still a real "
        "`klt drc` violation on the composed layout)"
    )
    assert (
        pads._landing_pad_conflict_reason(
            "sky130A",
            [_drop()],
            _MET1,
            "other",
            neighbour,
            _DBU,
            sizes,
            _spacing_lookup,
            spacing_um=_MET1_SPACE[0],
        )
        is None
    )


@pytest.mark.parametrize("minimal", [False, True], ids=["override", "minimal-ladder"])
def test_spacing_miss_inside_the_default_pad_keeps_its_retry_policy(minimal):
    # Both modes draw 0.32um. Only the override had a nominal 0.42um pad,
    # which overlapped this neighbour and allowed a retry on a higher plane.
    sizes = pads._make_landing_pad_side_um(
        "sky130A", None if minimal else _OVERRIDE_UM, minimal_ladder=minimal
    )
    drop = _drop(landing_layers=(_MET1, _MET2), terminal_landing_layers=(_MET2,))
    conflict = _leg_route_conflict(
        "sky130A",
        [drop],
        _MET1,
        "other",
        _region(_DRAWN_PAD),
        _region(kdb.Box(1180, 950, 1200, 1050)),
        _DBU,
        sizes,
        _spacing_lookup,
        True,
    )
    assert "0.32um square at (1, 1)" in conflict.reason
    assert "sits 0.34um (terminal pitch, centre-to-centre)" in conflict.reason
    assert conflict.climbable is (not minimal)


def test_neighbour_inside_the_drawn_pad_is_named_at_its_real_size():
    """Positive control: the same neighbour moved inside the actual pad."""
    sizes = pads._make_landing_pad_side_um("sky130A", _OVERRIDE_UM)
    inside = _region(kdb.Box(1100, 950, 1200, 1050))
    reason = pads._leg_conflict_message(
        "sky130A",
        [_drop()],
        _MET1,
        "other",
        _region(_DRAWN_PAD),
        inside,
        _DBU,
        sizes,
        _spacing_lookup,
        False,
    )
    assert reason is not None
    assert f"({_OVERRIDE_UM:.4g}um square at (1, 1) on layer {_MET1})" in reason
    assert "pitch 0um" in reason
    assert "needs >= 0.46um of terminal pitch" in reason
    assert f"{_VIA_LANDING_SIZE_UM:.4g}um" not in reason


def test_neighbour_clearing_the_drawn_pad_is_no_pad_conflict():
    """The issue's first case: 0.02um past the drawn pad is no overlap."""
    sizes = pads._make_landing_pad_side_um("sky130A", _OVERRIDE_UM)
    clear = _region(kdb.Box(1180, 950, 1200, 1050))
    assert (
        pads._landing_pad_conflict_reason(
            "sky130A",
            [_drop()],
            _MET1,
            "other",
            clear,
            _DBU,
            sizes,
            _spacing_lookup,
        )
        is None
    )


def test_primary_backbone_overlap_keeps_the_crossing_diagnostic():
    sizes = pads._make_landing_pad_side_um("sky130A", _OVERRIDE_UM)
    candidate = _region(_DRAWN_PAD, kdb.Box(1000, 930, 2000, 1070))
    # The neighbour overlaps the backbone and is 0.02um clear of the pad.
    reason = pads._leg_conflict_message(
        "sky130A",
        [_drop()],
        _MET1,
        "other",
        candidate,
        _region(kdb.Box(1180, 950, 1200, 1050)),
        _DBU,
        sizes,
        _spacing_lookup,
        check_spacing=True,
    )
    assert reason == "crosses already-routed net 'other'"


def test_spacing_pitch_is_measured_from_the_drawn_pad():
    sizes = pads._make_landing_pad_side_um("sky130A", _OVERRIDE_UM)
    near = _region(kdb.Box(1250, 950, 1300, 1050))  # 0.09um off the drawn pad
    reason = pads._landing_pad_conflict_reason(
        "sky130A",
        [_drop()],
        _MET1,
        "other",
        near,
        _DBU,
        sizes,
        _spacing_lookup,
        spacing_um=_MET1_SPACE[0],
    )
    assert reason is not None
    # The 0.09um gap plus the 0.32um pad side is a 0.41um terminal pitch,
    # against 0.32 + 0.14 = 0.46um needed.
    assert "sits 0.41um (terminal pitch, centre-to-centre)" in reason
    assert "needs >= 0.46um of terminal pitch" in reason


@pytest.mark.parametrize("pinned", [False, True], ids=["automatic", "pinned-met1"])
@pytest.mark.parametrize(
    ("override", "a_y", "pad_size", "pitch", "auto_routes"),
    [
        (None, 5.33, "0.42", "sits 0.54um (terminal pitch, centre-to-centre)", False),
        (0.5, 5.35, "0.5", "sits 0.6um (terminal pitch, centre-to-centre)", False),
        (0.421, 5.35, "0.422", "sits 0.561um (terminal pitch, centre-to-centre)", True),
        (
            0.32,
            5.14,
            "0.32",
            "overlaps already-routed net 'A' on that plane (pitch 0um)",
            True,
        ),
    ],
    ids=["default", "large-override", "rounds-outward", "primary-overlap"],
)
def test_pad_conflict_preserves_automatic_and_pinned_routes(
    tmp_path, pinned, override, a_y, pad_size, pitch, auto_routes
):
    strip = (0, 0, 1, 0.14)
    specs = {
        "a1": (_MET1, strip, (1, 0.07), 0, (3, a_y)),
        "a2": (_MET1, strip, (0, 0.07), 180, (14, a_y)),
        "b1": (_MET2, strip, (1, 0.07), 0, (9, 4.93)),
        "b2": (_MET2, strip, (0, 0.07), 180, (24, 4.93)),
    }
    nets = [
        {
            "net": "A",
            "pins": [{"block": "a1", "port": "P"}, {"block": "a2", "port": "P"}],
        },
        {
            "net": "B",
            "pins": [{"block": "b1", "port": "P"}, {"block": "b2", "port": "P"}],
        },
    ]
    if pinned:
        nets[1]["layer_role"] = "metal2"  # sky130A met1
    request = _cell_strip_request(tmp_path, specs, nets)
    if override is not None:
        request["routing"]["landing_pad_size_um"] = override
    result = compose(request, request_dir=str(tmp_path))
    layout = kdb.Layout()
    layout.read(request["options"]["output"])
    met2_shapes = layout.cell("top").shapes(layout.layer(*_MET2))
    paths = [shape.bbox() for shape in met2_shapes.each() if shape.is_path()]
    if auto_routes and not pinned:
        assert result["unrouted_nets"] == []
        assert paths == [kdb.Box(10000, 4930, 24000, 5070)]
    else:
        assert result["unrouted_nets"] == ["B"]
        assert paths == []
        reason = result["nets"][1]["legs"][0]["reason"]
        assert f"{pad_size}um square at (10, 5) on layer (68, 20)" in reason
        assert pitch in reason


@pytest.mark.parametrize(
    "array_first", [False, True], ids=["single-first", "array-first"]
)
@pytest.mark.parametrize(
    ("check_spacing", "neighbour_x", "expected_pitch"),
    [
        (False, 5300, "pitch 0um"),
        (True, 5482, "sits 0.825um (terminal pitch, centre-to-centre)"),
    ],
    ids=["overlap", "spacing"],
)
def test_conflict_names_the_only_violating_drop(
    array_first, check_spacing, neighbour_x, expected_pitch
):
    sizes = pads._make_landing_pad_side_um("sky130A", 0.425)
    single = _drop(landing_layers=(_MET1, _MET2), terminal_landing_layers=(_MET2,))
    array = _drop(x_um=5.0, array={"rows": 2, "cols": 1, "pitch_um": 0.26})
    drops = [array, single] if array_first else [single, array]
    candidate = drawn_leg_footprint_region(
        [(1.0, 1.0), (5.0, 1.0)],
        0.14,
        drops,
        [],
        _DBU,
        _MET1,
        sizes.drawn_side,
        sizes.via_side_um,
    )
    # The array ends at x=5343 dbu. Only its pad overlaps or misses clearance.
    neighbour = _region(kdb.Box(neighbour_x, 950, neighbour_x + 100, 1050))
    reason = pads._leg_conflict_message(
        "sky130A",
        drops,
        _MET1,
        "other",
        candidate,
        neighbour,
        _DBU,
        sizes,
        _spacing_lookup,
        check_spacing,
    )
    assert reason is not None
    assert f"(0.686um square at (5, 1) on layer {_MET1})" in reason
    assert expected_pitch in reason
    assert "needs >= 0.826um of terminal pitch" in reason
    assert "independently: request routing.landing_pad_size_um" in reason


def test_reported_size_is_the_own_block_check_box_with_array_growth_once():
    sizes = pads._make_landing_pad_side_um("sky130A", _OVERRIDE_UM)
    drop = _drop(array={"rows": 2, "cols": 1, "pitch_um": 0.26})
    [(layer, _block, bounds, _owner)] = pads._landing_and_widen_pad_boxes(
        [drop], [], _MET1, sizes, _DBU
    )
    assert layer == _MET1
    assert bounds == pytest.approx((0.71, 0.71, 1.29, 1.29))
    reason = pads._landing_pad_conflict_reason(
        "sky130A",
        [drop],
        _MET1,
        "other",
        _region(kdb.Box(1250, 950, 1300, 1050)),
        _DBU,
        sizes,
        _spacing_lookup,
    )
    assert reason is not None
    assert f"({bounds[2] - bounds[0]:.4g}um square at (1, 1)" in reason
    assert "needs >= 0.72um of terminal pitch" in reason


@pytest.mark.parametrize(
    ("mode", "extra", "expected_um"),
    [
        ({}, {}, _VIA_LANDING_SIZE_UM),
        (
            {"minimal_ladder": True},
            {"landing_layers": (_MET1, _MET2), "terminal_landing_layers": (_MET2,)},
            0.32,
        ),
    ],
    ids=["default-terminal", "minimal-ladder-intermediate"],
)
def test_default_and_minimal_ladder_sizing_policies_are_unchanged(
    mode, extra, expected_um
):
    sizes = pads._make_landing_pad_side_um("sky130A", **mode)
    reason = pads._landing_pad_conflict_reason(
        "sky130A",
        [_drop(**extra)],
        _MET1,
        "other",
        _region(kdb.Box(1000, 1000, 1400, 1400)),
        _DBU,
        sizes,
        _spacing_lookup,
    )
    assert f"({expected_um:.4g}um square at (1, 1) on layer {_MET1})" in reason
