"""``ports_from_labels.direction_deg`` -- the facing side of a label-derived
port (#9525).

The router reads a port with no ``direction_deg`` as facing east (#1895's
far-side approach check), and a label-derived port could not be given one:
``ports_from_labels`` accepted only ``layers``/``names``/``access``. So in a
row of pre-labelled cells a leg into the west side of a cell was declined as
reaching the pin "from behind". An explicit ``direction_deg`` -- per name,
or as a shared default -- is the fix; nothing is inferred from the label
position. Synthetic sky130 macros only (open PDK layer numbers).
"""

import json
import re

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.gen_compose import GenComposeError, _parse_blocks, compose
from test_gen_compose import pdk_root as pdk_root
from test_gen_compose_port_derivation import _make_macro

pytestmark = pytest.mark.usefixtures("pdk_isolation")

MET1, MET1_PIN = (68, 20), (68, 5)
WHERE = "blocks[0] (id 'a').cell.ports_from_labels"
PROMOTE_A = [{"net": "N", "block": "a", "port": "P"}]


def _unit_cell(tmp_path):
    """The issue's pre-labelled cell: a 2.0 x 0.17 um met1 bar labelled ``P``."""
    return _make_macro(
        tmp_path, [(MET1, (0.0, 0.0, 2.0, 0.17))], [(MET1_PIN, "P", 0.5, 0.085)]
    )


def _spec(names=("P",), **extra):
    spec = {
        "layers": [{"layer": MET1_PIN[0], "datatype": MET1_PIN[1]}],
        "names": list(names),
    }
    spec.update(extra)
    return spec


def _declared(direction_deg):
    """The issue's control: ``P`` hand-declared where the label derives it."""
    return {
        "name": "P",
        "x_um": 0.5,
        "y_um": 0.085,
        "layer": {"layer": MET1[0], "datatype": MET1[1]},
        "direction_deg": direction_deg,
    }


def _request(gds, tmp_path, pdk_root, cells, output="top.gds", pins=None, pinned=False):
    """Two instances of ``gds`` 3 um apart on one net; ``cells`` maps a block
    id to its ``cell`` body (everything but ``gds_path``/``cell_name``).
    ``pinned`` names the net's own plane, which turns the automatic plane
    climb (#6920) off."""
    net = {
        "net": "N",
        "pins": [{"block": "a", "port": "P"}, {"block": "b", "port": "P"}],
    }
    if pinned:
        net["layer_role"] = "metal2"
    request = {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": [
            {
                "id": block_id,
                "cell": {"gds_path": gds, "cell_name": "macro", **cells[block_id]},
            }
            for block_id in ("a", "b")
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["a", "b"],
            "origins_um": {"a": {"x": 0.0, "y": 0.0}, "b": {"x": 3.0, "y": 0.0}},
        },
        "connectivity": [net],
        "routing": {"layer_role": "metal2", "width_um": 0.3},
        "options": {"cell_name": "top", "output": str(tmp_path / output)},
    }
    if pins is not None:
        request["pins"] = pins
    return request


def _block(gds, cell):
    return _parse_blocks(
        [{"id": "a", "cell": {"gds_path": gds, "cell_name": "macro", **cell}}],
        None,
        "sky130A",
    )["a"]


DERIVED = {
    "a": {"ports_from_labels": _spec([{"name": "P", "direction_deg": 0}])},
    "b": {"ports_from_labels": _spec([{"name": "P", "direction_deg": 180}])},
}
DECLARED = {"a": {"ports": [_declared(0)]}, "b": {"ports": [_declared(180)]}}


def _drawn(path):
    """Every polygon of the flattened top cell, per layer, as sorted text."""
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    drawn = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        region = kdb.Region(top.begin_shapes_rec(index))
        if not region.is_empty():
            drawn[(info.layer, info.datatype)] = sorted(str(p) for p in region.each())
    return drawn


def test_without_a_direction_the_leg_reaches_the_second_pin_from_behind(
    tmp_path, pdk_root
):
    gds = _unit_cell(tmp_path)
    cell = {"ports_from_labels": _spec()}
    result = compose(
        _request(gds, tmp_path, pdk_root, {"a": cell, "b": cell}, pinned=True)
    )
    assert result["unrouted_nets"] == ["N"]
    leg = result["nets"][0]["legs"][0]
    assert not leg["routed"]
    reason = leg["reason"]
    assert "block 'b''s interior on the side *away* from its own pin 'P'" in reason
    assert "(which faces 0deg)" in reason
    assert "reaches the pin from behind" in reason


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned-plane", "climb-allowed"])
def test_a_direction_per_name_routes_like_the_declared_control(
    tmp_path, pdk_root, pinned
):
    """The facing side is the only difference between the two requests, so
    both compose the same layout."""
    gds = _unit_cell(tmp_path)
    for label, cells in (("derived", DERIVED), ("declared", DECLARED)):
        output = f"{label}.gds"
        result = compose(
            _request(gds, tmp_path, pdk_root, cells, output=output, pinned=pinned)
        )
        assert result["unrouted_nets"] == [], label
        assert result["nets"][0]["routed"], label
        drc = run_drc(str(tmp_path / output), "sky130")
        assert (drc["status"], drc["violation_count"]) == ("clean", 0), label
    assert _drawn(tmp_path / "derived.gds") == _drawn(tmp_path / "declared.gds")


def test_derived_port_and_report_carry_the_direction(tmp_path, pdk_root):
    gds = _unit_cell(tmp_path)
    cells = {"a": {"ports_from_labels": _spec(direction_deg=90)}}
    request = _request(
        gds, tmp_path, pdk_root, {**cells, "b": cells["a"]}, pins=PROMOTE_A
    )
    result = compose(request)
    assert result["blocks"][0]["derived_ports"][0] == {
        "name": "P",
        "label_um": {"x": 0.5, "y": 0.085},
        "layer": {"layer": 68, "datatype": 20},
        "direction_deg": 90,
        "landing": None,
        "label_composed_um": {"x": 0.5, "y": 0.085},
        "direction_composed_deg": 90,
    }
    assert result["ports"][0]["direction_deg"] == 90
    assert _block(gds, cells["a"])["ports"]["P"] == {
        "name": "P",
        "net": "P",
        "x_um": 0.5,
        "y_um": 0.085,
        "layer": {"layer": 68, "datatype": 20},
        "direction_deg": 90,
    }


def test_omitted_direction_adds_no_key_anywhere(tmp_path, pdk_root):
    """No ``direction_deg`` key on the port, the report, or the block's report
    entry; a promoted ``ports[]`` entry keeps its usual ``null``."""
    gds = _unit_cell(tmp_path)
    cells = {"a": {"ports_from_labels": _spec()}}
    request = _request(
        gds, tmp_path, pdk_root, {**cells, "b": cells["a"]}, pins=PROMOTE_A
    )
    result = compose(request)
    for entry in result["blocks"]:
        assert entry["derived_ports"][0] == {
            "name": "P",
            "label_um": {"x": 0.5, "y": 0.085},
            "layer": {"layer": 68, "datatype": 20},
            "landing": None,
            "label_composed_um": {"x": entry["offset_um"]["x"] + 0.5, "y": 0.085},
        }
    assert result["ports"][0]["direction_deg"] is None
    block = _block(gds, cells["a"])
    assert block["ports"]["P"] == {
        "name": "P",
        "net": "P",
        "x_um": 0.5,
        "y_um": 0.085,
        "layer": {"layer": 68, "datatype": 20},
    }
    assert block["derived_ports"][0] == {
        "name": "P",
        "label_um": {"x": 0.5, "y": 0.085},
        "layer": {"layer": 68, "datatype": 20},
        "landing": None,
    }


def test_shared_default_applies_to_every_name_and_a_name_overrides_it(tmp_path):
    gds = _make_macro(
        tmp_path,
        [(MET1, (0.0, 0.0, 4.0, 0.17))],
        [(MET1_PIN, "P", 0.5, 0.085), (MET1_PIN, "Q", 3.5, 0.085)],
    )
    spec = _spec(["P", {"name": "Q", "direction_deg": 180}], direction_deg=270)
    ports = _block(gds, {"ports_from_labels": spec})["ports"]
    assert ports["P"]["direction_deg"] == 270
    assert ports["Q"]["direction_deg"] == 180
    assert isinstance(ports["P"]["direction_deg"], int)


def test_shared_default_with_an_access_landing(tmp_path):
    """The direction rides along with the landing search unchanged."""
    gds = _make_macro(
        tmp_path,
        [(MET1, (0.0, 0.0, 4.0, 0.5))],
        [(MET1_PIN, "P", 3.0, 0.25)],
    )
    spec = _spec(direction_deg=90, access={"up_to": "metal3"})
    block = _block(gds, {"ports_from_labels": spec})
    assert block["ports"]["P"]["direction_deg"] == 90
    assert block["derived_ports"][0]["landing"] is not None
    assert block["derived_ports"][0]["direction_deg"] == 90


@pytest.mark.parametrize("per_name", [False, True], ids=["shared", "per-name"])
@pytest.mark.parametrize(
    "direction",
    [
        pytest.param(45, id="diagonal"),
        pytest.param(360, id="full-turn"),
        pytest.param(-90, id="negative"),
        pytest.param("east", id="string"),
        pytest.param(True, id="true"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(10**400, id="huge"),
    ],
)
def test_invalid_direction_names_the_field(tmp_path, per_name, direction):
    gds = _unit_cell(tmp_path)
    where = WHERE + (".names[0] (name 'P')" if per_name else "")
    spec = (
        _spec([{"name": "P", "direction_deg": direction}])
        if per_name
        else _spec(direction_deg=direction)
    )
    message = (
        rf"^{re.escape(where)}\.direction_deg must be one of 0, 90, 180, 270 "
        r"\(a port faces an axis, never a diagonal\)$"
    )
    with pytest.raises(GenComposeError, match=message):
        _block(gds, {"ports_from_labels": spec})


@pytest.mark.parametrize(
    "direction", [0, 90.0, 180, 270], ids=["0", "90.0", "180", "270"]
)
def test_valid_directions_are_normalised_to_int(tmp_path, direction):
    gds = _unit_cell(tmp_path)
    spec = _spec([{"name": "P", "direction_deg": direction}])
    port = _block(gds, {"ports_from_labels": spec})["ports"]["P"]
    assert port["direction_deg"] == int(direction)


def test_cli_reports_the_field_in_the_error_envelope(tmp_path, pdk_root, capsys):
    gds = _unit_cell(tmp_path)
    request = _request(
        gds,
        tmp_path,
        pdk_root,
        {"a": {"ports_from_labels": _spec(direction_deg="east")}, "b": {}},
    )
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    assert main(["gen-compose", str(request_path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    response = json.loads(captured.err)
    assert response["error"]["message"] == (
        f"{WHERE}.direction_deg must be one of 0, 90, 180, 270 "
        "(a port faces an axis, never a diagonal)"
    )
    assert "Traceback" not in captured.err
    assert not (tmp_path / "top.gds").exists()


@pytest.mark.parametrize(
    "orientation,expected",
    [
        ("none", 0),
        ("mirror_x", 180),
        ("mirror_y", 0),
        ("rotate_180", 180),
    ],
)
def test_orientation_transforms_a_derived_direction_like_a_declared_one(
    tmp_path, pdk_root, orientation, expected
):
    """The promoted port faces ``expected`` for either declaration; the report
    keeps the request's own source-frame value beside its composed mirror."""
    gds = _unit_cell(tmp_path)
    for label, cell in (
        ("derived", {"ports_from_labels": _spec(direction_deg=0)}),
        ("declared", {"ports": [_declared(0)]}),
    ):
        request = _request(
            gds,
            tmp_path,
            pdk_root,
            {"a": cell, "b": cell},
            output=f"{label}.gds",
            pins=PROMOTE_A,
        )
        request["blocks"][0]["orientation"] = orientation
        result = compose(request)
        port = next(p for p in result["ports"] if p["block"] == "a")
        assert port["direction_deg"] == expected, label
        if label == "derived":
            derived = result["blocks"][0]["derived_ports"][0]
            assert derived["direction_deg"] == 0
            assert derived["direction_composed_deg"] == expected
