"""``pins[].request`` -- caller-selected port coordinates for gen-compose (#3971)."""

import hashlib
import json

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import extract
from klayout_tools.cli import main
from klayout_tools.gen_compose import GenComposeError, compose
from test_gen_compose import _gen_block, _make_install, _write_library_gds

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _request(tmp_path, pdk_root, pins, name="rq", kind="resistor_strip", **params):
    blocks = [
        {"id": b, "generator_report": _gen_block(tmp_path, pdk_root, kind, b, **params)}
        for b in ("b1", "b2")
    ]
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": blocks,
        "placement": {"strategy": "row", "order": ["b1", "b2"], "spacing_um": 2.0},
        "pins": pins,
        "options": {"cell_name": name, "output": str(tmp_path / f"{name}.gds")},
    }


def _pin(request, net="A", block="b1", port="P2"):
    return {"net": net, "block": block, "port": port, "request": request}


def _code(tmp_path, pdk_root, pins):
    with pytest.raises(GenComposeError) as info:
        compose(_request(tmp_path, pdk_root, pins))
    return info.value


def test_feasible_request_reports_requested_and_achieved(tmp_path, pdk_root):
    report = compose(_request(tmp_path, pdk_root, [_pin({"x_um": 10.0})]))
    pin = report["pins"][0]
    assert pin["labelled"] is True
    assert pin["requested"] == {"x_um": 10.0, "layer": {"layer": 67, "datatype": 20}}
    assert pin["achieved"] == {
        "x_um": 10.0,
        "y_um": 0.21,
        "layer": {"layer": 67, "datatype": 20},
    }
    port = report["ports"][0]
    assert (port["x_um"], port["y_um"]) == (10.0, 0.21)
    assert port["achieved"] == pin["achieved"]


def test_request_draws_a_labelled_stub_at_the_coordinate(tmp_path, pdk_root):
    import klayout.db as kdb

    report = compose(_request(tmp_path, pdk_root, [_pin({"x_um": 10.0, "y_um": 0.3})]))
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    top = layout.top_cell()
    texts = [s.text for s in top.shapes(layout.layer(67, 5)).each() if s.is_text()]
    assert [(t.string, t.x * layout.dbu, t.y * layout.dbu) for t in texts] == [
        ("A", pytest.approx(10.0), pytest.approx(0.3))
    ]
    region = kdb.Region(top.begin_shapes_rec(layout.layer(67, 20)))
    cx, cy = round(10.0 / layout.dbu), round(0.3 / layout.dbu)
    probe = kdb.Region(kdb.Box(cx - 1, cy - 1, cx + 1, cy + 1))
    assert not (region & probe).is_empty()


def test_request_is_deterministic(tmp_path, pdk_root):
    request = _request(tmp_path, pdk_root, [_pin({"x_um": 10.0})])
    compose(request)
    first = hashlib.sha256(open(request["options"]["output"], "rb").read()).hexdigest()
    compose(request)
    second = hashlib.sha256(open(request["options"]["output"], "rb").read()).hexdigest()
    assert first == second


def test_absent_request_is_unchanged(tmp_path, pdk_root):
    plain = _request(tmp_path, pdk_root, [{"net": "A", "block": "b1", "port": "P2"}])
    report = compose(plain)
    assert "requested" not in report["pins"][0]
    assert "achieved" not in report["pins"][0]
    assert "requested" not in report["ports"][0]
    assert (report["ports"][0]["x_um"], report["ports"][0]["y_um"]) == (9.26, 0.21)


def test_connectivity_is_preserved_through_extraction(tmp_path, pdk_root):
    request = _request(
        tmp_path,
        pdk_root,
        [_pin({"x_um": 1.0}, net="G", port="U0_G")],
        kind="mos_array",
        rows=1,
        cols=1,
        gate_contact=True,
    )
    baseline = _request(
        tmp_path,
        pdk_root,
        [{"net": "G", "block": "b1", "port": "U0_G"}],
        name="plain",
        kind="mos_array",
        rows=1,
        cols=1,
        gate_contact=True,
    )
    compose(baseline)
    compose(request)
    for name in ("plain", "rq"):
        result = extract.run_extract(str(tmp_path / f"{name}.gds"), "sky130", top=name)
        gates = sorted(
            d["nets"]["g"] for d in result["devices"] if d["class"] == "nfet"
        )
        assert "G" in gates, (name, result["devices"])


@pytest.mark.parametrize(
    ("req", "code"),
    [
        ({"x_um": 10.001}, "port_request_off_grid"),
        ({"x_um": 99.0}, "port_request_out_of_bounds"),
        ({"x_um": 11.0}, "port_request_conflict"),
        ({"x_um": 10.0, "layer_role": "metal2"}, "port_request_unsupported_layer"),
        ({}, "port_request_invalid"),
        ({"z_um": 1.0}, "port_request_invalid"),
        ({"x_um": "10"}, "port_request_invalid"),
        # A >308-digit JSON int is "finite" to a bare ``abs(v) == inf`` test but
        # overflows float(): it must be a contract error, not OverflowError.
        ({"x_um": 10**400}, "port_request_invalid"),
        ({"x_um": -(10**400)}, "port_request_invalid"),
        ({"y_um": 10**400}, "port_request_invalid"),
        ({"y_um": -(10**400)}, "port_request_invalid"),
        ({"x_um": float("nan")}, "port_request_invalid"),
        ({"x_um": float("inf")}, "port_request_invalid"),
        ({"y_um": float("-inf")}, "port_request_invalid"),
        ({"x_um": True}, "port_request_invalid"),
    ],
)
def test_infeasible_requests_fail_with_distinct_codes(tmp_path, pdk_root, req, code):
    exc = _code(tmp_path, pdk_root, [_pin(req)])
    assert exc.code == code


def test_two_requests_closer_than_spacing_name_the_other_pin(tmp_path, pdk_root):
    pins = [
        _pin({"x_um": 10.0, "y_um": 0.0}, net="A"),
        _pin({"x_um": 10.0, "y_um": 0.3}, net="B", block="b1", port="P1"),
    ]
    exc = _code(tmp_path, pdk_root, pins)
    # P1 sits at x=0, so its stub runs along y=0.3; the two overlap at x=10.
    assert exc.code in {"port_request_conflict", "port_request_out_of_bounds"}


def test_request_on_a_connectivity_port_is_rejected(tmp_path, pdk_root):
    request = _request(tmp_path, pdk_root, [_pin({"x_um": 10.0})])
    request["connectivity"] = [
        {
            "net": "A",
            "pins": [{"block": "b1", "port": "P2"}, {"block": "b2", "port": "P1"}],
        }
    ]
    request["routing"] = {"layer_role": "metal", "width_um": 0.17}
    with pytest.raises(GenComposeError) as info:
        compose(request)
    assert info.value.code == "port_request_on_connectivity_port"


# --------------------------------------------------------------------------- #
# A direction-only request on a port connectivity[] routes (#9629)
# --------------------------------------------------------------------------- #


def _routed_request(tmp_path, pdk_root, pin, name="routed"):
    """Compose ``b1.P1`` -- ``b2.P2`` into one routed net ``A`` and promote
    ``pin`` (a ``pins[]`` entry on one of those two ports)."""
    request = _request(tmp_path, pdk_root, [pin], name=name)
    request["connectivity"] = [
        {
            "net": "A",
            "pins": [{"block": "b1", "port": "P1"}, {"block": "b2", "port": "P2"}],
        }
    ]
    request["routing"] = {"layer_role": "metal", "width_um": 0.17}
    return request


def _routed_pin(block, port, **request):
    pin = {"net": "A", "block": block, "port": port}
    return {**pin, "request": request} if request else pin


@pytest.mark.parametrize(
    ("block", "port", "direction", "inherited"),
    [
        # ``b1.P1`` is b1's west end, which reports west: stating north
        # replaces the inherited direction for the level above.
        ("b1", "P1", 90, 180),
        # ``b2.P2`` is the composed cell's east edge: restating what it
        # already faces is accepted too.
        ("b2", "P2", 0, 0),
    ],
)
def test_a_direction_only_request_is_accepted_on_a_connectivity_port(
    tmp_path, pdk_root, block, port, direction, inherited
):
    stated = compose(
        _routed_request(
            tmp_path, pdk_root, _routed_pin(block, port, direction_deg=direction)
        )
    )
    stated_digest = _digest(stated)
    bare = compose(_routed_request(tmp_path, pdk_root, _routed_pin(block, port)))

    # The net is still routed, and the promoted port reports the stated side
    # where the same composition without `request` reports the inherited one.
    assert stated["unrouted_nets"] == bare["unrouted_nets"] == []
    assert bare["ports"][0]["direction_deg"] == inherited
    assert stated["ports"][0]["direction_deg"] == direction
    assert stated["pins"][0]["requested"] == {"direction_deg": direction, "layer": LI1}
    achieved = stated["pins"][0]["achieved"]
    assert achieved["direction_deg"] == direction
    assert (achieved["x_um"], achieved["y_um"]) == (
        bare["ports"][0]["x_um"],
        bare["ports"][0]["y_um"],
    )
    assert stated["ports"][0]["achieved"] == achieved

    # No extra label and no extra geometry: the router's own label stays the
    # only one, so the stream is the one the bare composition writes.
    assert stated["pins"][0]["labelled"] is bare["pins"][0]["labelled"] is True
    assert stated_digest == _digest(bare)


def test_the_inward_guard_still_applies_on_a_connectivity_port(tmp_path, pdk_root):
    # ``b1.P1`` sits on b1's west edge: facing east points into b1 and across
    # the composed cell, a routed port or not.
    exc = _code_for(
        _routed_request(tmp_path, pdk_root, _routed_pin("b1", "P1", direction_deg=0))
    )
    assert exc.code == "port_request_direction_inward"


@pytest.mark.parametrize(
    "req",
    [
        {"x_um": 10.0},
        {"y_um": 0.3},
        {"layer_role": "metal"},
        {"x_um": 10.0, "direction_deg": 90},
        {"y_um": 0.3, "direction_deg": 90},
        {"layer_role": "metal", "direction_deg": 90},
        {"x_um": 10.0, "y_um": 0.3, "layer_role": "metal", "direction_deg": 90},
    ],
)
def test_a_coordinate_or_layer_request_is_still_refused_on_a_connectivity_port(
    tmp_path, pdk_root, req
):
    exc = _code_for(_routed_request(tmp_path, pdk_root, _routed_pin("b1", "P1", **req)))
    assert exc.code == "port_request_on_connectivity_port"
    assert "cannot move a routed port" in str(exc)


@pytest.mark.parametrize("req", [{"direction_deg": 45}, {"direction_deg": 90, "z": 1}])
def test_a_malformed_direction_request_is_invalid_on_a_connectivity_port(
    tmp_path, pdk_root, req
):
    exc = _code_for(_routed_request(tmp_path, pdk_root, _routed_pin("b1", "P1", **req)))
    assert exc.code == "port_request_invalid"


def _code_for(request):
    with pytest.raises(GenComposeError) as info:
        compose(request)
    return info.value


def test_cli_emits_error_code_in_the_envelope(tmp_path, pdk_root, capsys):
    request = _request(tmp_path, pdk_root, [_pin({"x_um": 10.001})])
    path = tmp_path / "req.json"
    path.write_text(json.dumps(request))
    rc = main(["gen-compose", str(path), "--format", "json"])
    assert rc == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "port_request_off_grid"
    assert error["grid_um"] == 0.005


# --------------------------------------------------------------------------- #
# request.direction_deg -- the side a promoted port faces (#9522)
# --------------------------------------------------------------------------- #

LI1 = {"layer": 67, "datatype": 20}

#: The rejection wording #1895 gives a leg that reaches a port from behind.
AWAY_FROM_PIN = "on the side *away* from its own pin 'N'"


def _square_cell_ports():
    """Two ports on ``_write_library_gds``'s solid 10um li1 square ``dev``:
    ``A`` inset 2um from the east edge (facing west) and ``A2`` just inside
    the east edge (facing east). Both sit on real metal anywhere in the cell,
    so a request may move them freely."""
    return [
        {
            "name": "A",
            "layer": LI1,
            "x_um": 8.0,
            "y_um": 5.0,
            "width_um": 0.2,
            "direction_deg": 180,
        },
        {
            "name": "A2",
            "layer": LI1,
            "x_um": 9.5,
            "y_um": 5.0,
            "width_um": 0.2,
            "direction_deg": 0,
        },
    ]


def _square_request(tmp_path, pdk_root, pins, name="sq", blocks=("dev",)):
    """Compose the 10um square ``dev`` alone, or beside a second square
    ``big`` 10um to its east, promoting ``pins`` from ``dev``."""
    gds = _write_library_gds(
        tmp_path / "lib.gds", {"dev": (10.0, 10.0), "big": (10.0, 10.0)}
    )
    cells = {"dev": _square_cell_ports(), "big": []}
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": [
            {
                "id": block_id,
                "cell": {
                    "gds_path": gds,
                    "cell_name": block_id,
                    "ports": cells[block_id],
                },
            }
            for block_id in blocks
        ],
        "placement": {"strategy": "row", "order": list(blocks), "spacing_um": 2.0},
        "pins": pins,
        "options": {"cell_name": name, "output": str(tmp_path / f"{name}.gds")},
    }


def _stated(pin, **request):
    return {**pin, "request": request}


def _digest(report):
    return hashlib.sha256(open(report["gds_path"], "rb").read()).hexdigest()


def test_a_direction_only_request_is_reported_and_draws_nothing(tmp_path, pdk_root):
    # Stating the direction the port already inherits moves nothing: the
    # stream is the one a request with no `request` writes. (``b2.P2`` sits at
    # the composed cell's east edge, so east is the side it is nearest.)
    stated = compose(
        _request(
            tmp_path, pdk_root, [_pin({"direction_deg": 0}, block="b2")], name="same"
        )
    )
    stated_digest = _digest(stated)
    bare = compose(
        _request(
            tmp_path,
            pdk_root,
            [{"net": "A", "block": "b2", "port": "P2"}],
            name="same",
        )
    )
    assert stated_digest == _digest(bare)
    assert stated["pins"][0]["requested"] == {"direction_deg": 0, "layer": LI1}
    assert stated["pins"][0]["achieved"] == {
        "x_um": 20.52,
        "y_um": 0.21,
        "direction_deg": 0,
        "layer": LI1,
    }
    port = stated["ports"][0]
    assert (port["x_um"], port["y_um"], port["direction_deg"]) == (20.52, 0.21, 0)
    assert port["achieved"] == stated["pins"][0]["achieved"]


def test_an_inherited_direction_may_not_be_restated_when_it_points_across_the_cell(
    tmp_path, pdk_root
):
    # ``b1.P2`` is b1's east edge facing east, with b2 a further 11.26um east
    # of it -- its inherited direction already points into the far half of the
    # composed cell. Leaving `direction_deg` out keeps that direction; stating
    # it is refused like any other inward-facing statement, so the rule does
    # not depend on what the sub-block happened to report.
    exc = _code(tmp_path, pdk_root, [_pin({"direction_deg": 0})])
    assert exc.code == "port_request_direction_inward"
    assert "into the interior of the composed cell" in str(exc)
    inherited = compose(
        _request(
            tmp_path,
            pdk_root,
            [{"net": "A", "block": "b1", "port": "P2"}],
            name="inherited",
        )
    )
    assert inherited["ports"][0]["direction_deg"] == 0


def test_a_coordinate_and_a_direction_are_reported_together(tmp_path, pdk_root):
    import klayout.db as kdb

    report = compose(
        _request(tmp_path, pdk_root, [_pin({"y_um": 0.3, "direction_deg": 90})])
    )
    requested = {"y_um": 0.3, "direction_deg": 90, "layer": LI1}
    achieved = {"x_um": 9.26, "y_um": 0.3, "direction_deg": 90, "layer": LI1}
    assert report["pins"][0]["requested"] == requested
    assert report["pins"][0]["achieved"] == achieved
    assert (report["ports"][0]["y_um"], report["ports"][0]["direction_deg"]) == (
        0.3,
        90,
    )
    # The stub is still drawn to the coordinate, as for any request.
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    cx, cy = round(9.26 / layout.dbu), round(0.3 / layout.dbu)
    probe = kdb.Region(kdb.Box(cx - 1, cy - 1, cx + 1, cy + 1))
    metal = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(67, 20)))
    assert not (metal & probe).is_empty()


@pytest.mark.parametrize("direction", [45, 90.5, -90, 360, "90", True, None])
def test_a_non_orthogonal_direction_is_invalid(tmp_path, pdk_root, direction):
    exc = _code(tmp_path, pdk_root, [_pin({"direction_deg": direction})])
    assert exc.code == "port_request_invalid"
    assert "direction_deg must be one of 0, 90, 180, 270" in str(exc)


@pytest.mark.parametrize(
    ("blocks", "port", "direction", "owner", "bbox"),
    [
        # Facing back into the device the port belongs to.
        (("dev",), "A", 180, "block 'dev'", (0.0, 0.0, 10.0, 10.0)),
        # Fine for its own block, but the composed cell extends 12um further
        # east -- the port would be stated to face across that.
        (
            ("dev", "big"),
            "A2",
            0,
            "the composed cell",
            (0.0, 0.0, 22.0, 10.0),
        ),
    ],
)
def test_an_inward_direction_is_rejected(
    tmp_path, pdk_root, blocks, port, direction, owner, bbox
):
    pins = [
        _stated({"net": "N", "block": "dev", "port": port}, direction_deg=direction)
    ]
    with pytest.raises(GenComposeError) as info:
        compose(_square_request(tmp_path, pdk_root, pins, blocks=blocks))
    exc = info.value
    assert exc.code == "port_request_direction_inward"
    assert f"points into the interior of {owner}" in str(exc)
    x0, y0, x1, y1 = bbox
    assert exc.details == {
        "direction_deg": direction,
        "block": "dev",
        "bbox_um": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
    }


def test_the_direction_is_judged_where_the_port_ends_up(tmp_path, pdk_root):
    # ``A`` at x = 8 may not face west where it sits, but a request that also
    # moves it to x = 2 states a port that does sit on the west side.
    pins = [
        _stated({"net": "N", "block": "dev", "port": "A"}, x_um=2.0, direction_deg=180)
    ]
    report = compose(_square_request(tmp_path, pdk_root, pins))
    assert report["pins"][0]["achieved"] == {
        "x_um": 2.0,
        "y_um": 5.0,
        "direction_deg": 180,
        "layer": LI1,
    }
    assert (report["ports"][0]["x_um"], report["ports"][0]["direction_deg"]) == (
        2.0,
        180,
    )


def test_a_stated_direction_replaces_the_inherited_one_one_level_up(tmp_path, pdk_root):
    # ``A`` faces west 2um inside the square's east edge. A parent wiring it
    # to a block on the east reaches it from behind and is declined with the
    # #1895 far-side rejection -- the report's "any pair of blocks whose
    # promoted ports do not face each other". Stating that it faces east makes
    # the same leg a plain approach. The net pins its own plane so the router
    # cannot climb over the block instead of reporting why.
    src_gds = _write_library_gds(tmp_path / "src.gds", {"src": (4.0, 10.0)})
    src_ports = [
        {
            "name": "B",
            "layer": LI1,
            "x_um": 0.0,
            "y_um": 5.0,
            "width_um": 0.2,
            "direction_deg": 180,
        }
    ]
    verdicts = {}
    for tag, request in (("inherited", None), ("stated", {"direction_deg": 0})):
        pin = {"net": "N", "block": "dev", "port": "A"}
        if request is not None:
            pin["request"] = request
        child = compose(_square_request(tmp_path, pdk_root, [pin], name=f"child_{tag}"))
        assert child["ports"][0]["direction_deg"] == (0 if request else 180)
        parent = compose(
            {
                "pdk": {"variant": "sky130A", "root": str(pdk_root)},
                "blocks": [
                    {"id": "c", "generator_report": child},
                    {
                        "id": "src",
                        "cell": {
                            "gds_path": src_gds,
                            "cell_name": "src",
                            "ports": src_ports,
                        },
                    },
                ],
                "placement": {
                    "strategy": "row",
                    "order": ["c", "src"],
                    "spacing_um": 2.0,
                },
                "connectivity": [
                    {
                        "net": "N",
                        "pins": [
                            {"block": "c", "port": "N"},
                            {"block": "src", "port": "B"},
                        ],
                        "layer_role": "metal",
                    }
                ],
                "routing": {"layer_role": "metal", "width_um": 0.17},
                "options": {
                    "cell_name": f"parent_{tag}",
                    "output": str(tmp_path / f"parent_{tag}.gds"),
                },
            }
        )
        (leg,) = parent["nets"][0]["legs"]
        verdicts[tag] = (parent["unrouted_nets"], leg["routed"], leg["reason"])

    assert verdicts["inherited"][0] == ["N"]
    assert verdicts["inherited"][1] is False
    assert AWAY_FROM_PIN in verdicts["inherited"][2]
    assert verdicts["stated"] == ([], True, None)


def test_cli_reports_an_inward_direction_code_in_the_envelope(
    tmp_path, pdk_root, capsys
):
    pins = [_stated({"net": "N", "block": "dev", "port": "A"}, direction_deg=180)]
    path = tmp_path / "req.json"
    path.write_text(json.dumps(_square_request(tmp_path, pdk_root, pins)))
    rc = main(["gen-compose", str(path), "--format", "json"])
    assert rc == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "port_request_direction_inward"
    assert error["block"] == "dev"
