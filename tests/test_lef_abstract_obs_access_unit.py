"""Unit tests for ``klayout_tools.lef_abstract_obs_access`` and the
pin-access arguments of ``resolve_obs_regions`` (issue #10902): no PDK
install, just the helpers over hand-built boxes and regions. The end-to-end
behaviour through ``run_lef_abstract`` is
``tests/test_lef_abstract_obs_access.py``, whose fixtures are shared here.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_lef_abstract_obs_access as base
from klayout_tools.lef_abstract_obs_access import (
    access_margin_dbu,
    coarse_obstruction,
    guard_drawn_metal,
    pin_access_openings,
    report_obs_coverage,
)
from klayout_tools.lef_abstract_resource import resolve_obs_regions

_box_um = base._box_um
_same = base._same


@pytest.mark.parametrize(
    ("layer", "dbu_um", "expected"),
    [
        ({"width_um": 0.2, "spacing_um": 0.2}, base.DBU_UM, 400),
        ({"width_um": 0.2, "spacing_um": None}, base.DBU_UM, None),
        ({"width_um": None, "spacing_um": 0.2}, base.DBU_UM, None),
        ({"width_um": 0.2, "spacing_um": 0.2}, 1.0, 1),
        ({"width_um": 0.1, "spacing_um": 0.2}, 0.1, 3),  # exactly on grid
        ({"width_um": 0.14, "spacing_um": 0.1}, 0.1, 3),
        # Finer than the LEF's 0.0001 um step: one step and one unit more.
        ({"width_um": 0.2, "spacing_um": 0.2}, 0.00005, 8003),
        # Float noise on an on-step dbu is not a finer grid.
        ({"width_um": 0.2, "spacing_um": 0.2}, 0.0009999999999999998, 400),
        ({"width_um": -0.1, "spacing_um": 0.2}, 0.1, None),
    ],
)
def test_access_margin_dbu(layer, dbu_um, expected):
    assert access_margin_dbu(layer, dbu_um) == expected


def test_coarse_obstruction_restores_drawn_metal_and_subtracts_ports():
    drawn = kdb.Region(_box_um(0.0, 0.0, 10.0, 0.5)) + kdb.Region(
        _box_um(5.0, 5.0, 6.0, 6.0)
    )
    rectangle = kdb.Region(kdb.Box(0, 0, 10000, 6000))
    opening = kdb.Region(_box_um(4.5, 4.5, 6.5, 6.5))
    # The opening is cut; the drawn square inside it is put back.
    region = coarse_obstruction(
        drawn=drawn, metal=drawn, pin_boxes=None, opening=opening
    )
    assert _same(region, (rectangle - opening) + drawn)
    # No opening: the bounding rectangle minus the layer's own ports.
    ports = [(1000, 1000, 2000, 2000)]
    plain = coarse_obstruction(drawn=drawn, metal=drawn, pin_boxes=ports, opening=None)
    assert _same(plain, rectangle - kdb.Region(kdb.Box(1000, 1000, 2000, 2000)))


@pytest.mark.parametrize(
    ("points", "cut_extent"),
    [
        # Thinner than one unit: a merge rounds it to nothing.
        ([(838, 1005), (777, 1017), (440, 1086)], (440, 1005, 838, 1086)),
        # Cut by the outline's right edge at y = 204.2, which rounds down.
        ([(400, 100), (400, 200), (1400, 207)], (400, 100, 1000, 205)),
        # Entirely outside the outline.
        ([(1100, 100), (1200, 100), (1150, 200)], None),
    ],
)
def test_guard_drawn_metal_takes_a_slopes_extent_from_its_shape(points, cut_extent):
    polygon = kdb.Polygon([kdb.Point(*point) for point in points])
    outline = kdb.Box(0, 0, 1000, 1200)
    extent, metal = guard_drawn_metal(
        kdb.Region(polygon), None, outline=outline, dbu_um=base.DBU_UM
    )
    if cut_extent is None:
        assert extent.is_empty()
    else:
        assert kdb.Box(*cut_extent).inside(extent.bbox())
        assert extent.bbox().inside(polygon.bbox())
    assert (kdb.Region(polygon) - metal).is_empty()


@pytest.mark.parametrize(
    ("direction", "ports", "expected"),
    [
        (
            "HORIZONTAL",
            [(1000, 2000, 2000, 3000), (7000, 2000, 9000, 3000)],
            [(0.0, 1.6, 2.4, 3.4), (6.6, 1.6, 10.0, 3.4)],
        ),
        (
            "VERTICAL",
            [(1000, 2000, 2000, 3000), (7000, 7000, 9000, 8000)],
            [(0.6, 0.0, 2.4, 3.4), (6.6, 6.6, 9.4, 10.0)],
        ),
    ],
)
def test_slot_runs_along_the_preferred_direction_to_each_windows_nearer_edge(
    direction, ports, expected
):
    """Each window is slotted along the top layer's preferred direction to
    whichever of the two outline edges that direction meets is nearer."""
    layers = {"met2": {**base._STACK_LAYERS["met2"], "direction": direction}}
    openings, unopenable = pin_access_openings(
        pin_boxes_by_layer={"met1": ports},
        routing_layers=layers,
        routing_stack=("met1", "met2"),
        dbu_um=base.DBU_UM,
        width_dbu=10000,
        height_dbu=10000,
    )
    assert unopenable == ()
    want = kdb.Region()
    for box in expected:
        want.insert(_box_um(*box))
    assert _same(openings["met2"], want)


def test_openings_need_a_pin_below_and_a_sizable_layer():
    layers = {
        "li1": {"width_um": 0.17, "spacing_um": 0.17, "direction": "VERTICAL"},
        "met1": {"width_um": 0.14, "spacing_um": None, "direction": "HORIZONTAL"},
        "met2": {**base._STACK_LAYERS["met2"]},
    }

    def openings(pin_layer):
        return pin_access_openings(
            pin_boxes_by_layer={pin_layer: [(1000, 1000, 2000, 2000)]},
            routing_layers=layers,
            routing_stack=("li1", "met1", "met2"),
            dbu_um=base.DBU_UM,
            width_dbu=10000,
            height_dbu=10000,
        )

    # A pin on the top layer: nothing is above it.
    assert openings("met2") == ({}, ())
    # met1 has no SPACING: it stays closed. met2, the top, opens with its slot.
    regions, unopenable = openings("li1")
    assert unopenable == ("met1",)
    assert _same(regions["met2"], kdb.Region(_box_um(0.6, 0.0, 2.4, 2.4)))


def test_report_obs_coverage_with_no_routing_layers_is_a_no_op():
    pin = {"name": "A", "lef_layer": None, "rects_dbu": []}
    warnings: list[str] = []
    report_obs_coverage(
        pins_report=[pin],
        obs_regions={},
        routing_stack=(),
        width_dbu=10000,
        height_dbu=10000,
        obs_mode="coarse",
        warnings=warnings,
    )
    assert pin["obs_covering_layers"] == []
    assert warnings == []


def _coverage_warnings(obs_regions, stack, obs_mode):
    warnings: list[str] = []
    report_obs_coverage(
        pins_report=[
            {"name": "A", "lef_layer": "met1", "rects_dbu": [(1000, 2000, 2000, 4000)]}
        ],
        obs_regions=obs_regions,
        routing_stack=stack,
        width_dbu=10000,
        height_dbu=10000,
        obs_mode=obs_mode,
        warnings=warnings,
    )
    return warnings


def test_report_obs_coverage_only_warns_of_an_enclosed_top_layer_in_coarse_mode():
    """The same closed top layer over an open PORT: reported in ``coarse``
    mode, where the opening should have reached the edge; not in
    ``detailed``, which opens nothing by design."""
    port = kdb.Region(kdb.Box(1000, 2000, 2000, 4000))
    top = kdb.Region(kdb.Box(0, 0, 10000, 10000)) - port
    for obs_mode, expected in (("coarse", 1), ("detailed", 0)):
        warnings = _coverage_warnings({"met2": top}, ("met1", "met2"), obs_mode)
        assert len(warnings) == expected


def test_report_obs_coverage_names_a_covered_and_an_enclosed_layer_apart():
    """Covered on an intermediate layer and enclosed on the top layer are two
    facts and get one entry each. Covered on the top layer itself, the
    enclosed check adds nothing and is skipped."""
    port = kdb.Region(kdb.Box(1000, 2000, 2000, 4000))
    enclosed_top = kdb.Region(kdb.Box(0, 0, 10000, 10000)) - port
    warnings = _coverage_warnings(
        {"met2": port, "met3": enclosed_top}, ("met1", "met2", "met3"), "coarse"
    )
    assert len(warnings) == 2
    assert "covered by OBS on higher layer(s): met2" in warnings[0]
    assert "open on top layer met3" in warnings[1]
    warnings = _coverage_warnings({"met2": port}, ("met1", "met2"), "coarse")
    assert len(warnings) == 1
    assert "covered by OBS on higher layer(s): met2" in warnings[0]


def test_enclosure_requires_every_port_rectangle_to_be_trapped():
    # Two disjoint free components on the top layer. Only the first meets
    # the outline edge. Each port may have more than one landing rectangle.
    slot = kdb.Region(kdb.Box(1, 0, 4, 8))
    pocket = kdb.Region(kdb.Box(6, 1, 9, 8))
    trapped = (7, 3, 8, 4)
    pins = [
        {"name": name, "lef_layer": "met1", "rects_dbu": boxes}
        for name, boxes in (
            ("trapped", [trapped]),
            ("also_in_slot", [trapped, (2, 3, 3, 4)]),
            ("also_outside", [trapped, (11, 3, 12, 4)]),
            ("empty", []),
        )
    ]
    warnings: list[str] = []
    report_obs_coverage(
        pins_report=pins,
        obs_regions={"met2": kdb.Region(kdb.Box(0, 0, 10, 10)) - (slot + pocket)},
        routing_stack=("met1", "met2"),
        width_dbu=10,
        height_dbu=10,
        obs_mode="coarse",
        warnings=warnings,
    )
    assert all(pin["obs_covering_layers"] == [] for pin in pins)
    assert len(warnings) == 1
    assert warnings[0].startswith("pin 'trapped':")


def _resolve_kwargs(layout, routing_layers, **extra):
    return {
        "layout": layout,
        "top_cell": layout.top_cell(),
        "gds_to_lef": {
            gds_pair: name
            for name, gds_pair in (
                ("met1", base.MET1_NET),
                ("met2", base.MET2_NET),
                ("met3", base.MET3_NET),
            )
        },
        "routing_layers": routing_layers,
        "pin_boxes_by_layer": {"met1": [(1000, 2000, 2000, 4000)]},
        "origin_x_dbu": 0,
        "origin_y_dbu": 0,
        "width_dbu": 10000,
        "height_dbu": 10000,
        **extra,
    }


def test_detailed_geometry_ignores_the_access_arguments():
    """The ``detailed`` path is untouched by the new arguments: with or
    without a routing stack the regions are identical. In ``coarse`` mode
    the stack is what opens the rectangle over the pin; without it, or
    without a ``dbu_um`` to size the growth, issue #4283's closed geometry
    is returned."""
    kwargs = _resolve_kwargs(base._layout(), base._STACK_LAYERS)
    stack = ("met1", "met2", "met3")
    plain = resolve_obs_regions(**kwargs)
    stacked = resolve_obs_regions(**kwargs, routing_stack=stack, dbu_um=base.DBU_UM)
    assert sorted(plain) == sorted(stacked) == ["met2", "met3"]
    assert all(_same(plain[name], stacked[name]) for name in plain)
    for extra in ({}, {"routing_stack": stack}, {"dbu_um": base.DBU_UM}):
        closed = resolve_obs_regions(**kwargs, obs_mode="coarse", **extra)
        assert _same(closed["met2"], base._outline())
    window = kdb.Region(_box_um(0.6, 1.6, 2.4, 4.4))
    opened = resolve_obs_regions(
        **kwargs, obs_mode="coarse", routing_stack=stack, dbu_um=base.DBU_UM
    )
    assert (opened["met2"] & window).is_empty()
    assert _same(opened["met2"] + window, base._outline())


def test_resolve_obs_regions_names_a_layer_it_could_not_open():
    """``warnings`` is optional; given, it carries one entry per obstructed
    layer above a pin that has no usable WIDTH + SPACING."""
    drawn = {
        base.MET1_NET: base._STACKED[base.MET1_NET],
        base.MET2_NET: base._STACKED[base.MET2_NET],
    }
    kwargs = _resolve_kwargs(
        base._layout(drawn),
        {"met1": {}, "met2": {"width_um": 0.2}},
        obs_mode="coarse",
        routing_stack=("met1", "met2"),
        dbu_um=base.DBU_UM,
    )
    assert set(resolve_obs_regions(**kwargs)) == {"met2"}
    warnings: list[str] = []
    resolve_obs_regions(**kwargs, warnings=warnings)
    assert warnings == [
        "coarse obs: layer 'met2' has no usable WIDTH + SPACING -- left closed "
        "over lower-layer pins (no pin-access opening)"
    ]
