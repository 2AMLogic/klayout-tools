"""A ``generator_report`` port that states no facing side (``direction_deg:
null``, #9527). Synthetic sky130 met1 strips only (open PDK layer numbers).

`klt gen-compose` promotes a label-derived port (#2927) into its response
with ``direction_deg: null``, but the level above defaulted only a *missing*
key to east and raised on ``None`` -- so no parent could name such a port in
``connectivity[]`` without a traceback. An explicit null is now dropped once,
when the report is read, so it behaves exactly like an absent field.
"""

import json

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.gen_compose import GenComposeError, _parse_blocks, compose
from test_gen_compose import _make_install

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _labelled_strip(tmp_path, labels):
    """A met1 (68/20) strip 2um wide per label, carrying one met1-pin (68/5)
    label per ``(text, x_um)`` in ``labels``, each centred on the strip's
    0.17um height -- the cell a leaf composition derives its ports from.
    Returns its GDS path (cell ``unit``)."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("unit")
    top.shapes(layout.layer(68, 20)).insert(kdb.DBox(0.0, 0.0, 2.0 * len(labels), 0.17))
    for text, x in labels:
        top.shapes(layout.layer(68, 5)).insert(kdb.DText(text, x, 0.085))
    path = tmp_path / "unit.gds"
    layout.write(str(path))
    return str(path)


def _label_port_leaf(tmp_path, pdk_root, labels=(("P", 0.5),)):
    """A leaf composition whose every promoted port derives from a label
    (``ports_from_labels``, #2927): its response's ``ports[]`` each state
    ``direction_deg: null``, as every such promotion does. The default is
    the geometry #9527 was reported with."""
    return compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {
                    "id": "u",
                    "cell": {
                        "gds_path": _labelled_strip(tmp_path, labels),
                        "cell_name": "unit",
                        "ports_from_labels": {
                            "layers": [{"layer": 68, "datatype": 5}],
                            "names": [text for text, _ in labels],
                        },
                    },
                }
            ],
            "placement": {
                "strategy": "explicit",
                "order": ["u"],
                "origins_um": {"u": {"x": 0.0, "y": 0.0}},
            },
            "options": {"cell_name": "leaf", "output": str(tmp_path / "leaf.gds")},
            "pins": [{"net": text, "block": "u", "port": text} for text, _ in labels],
        }
    )


def _stating_direction(report, direction_deg):
    """A fresh copy of ``report`` with every promoted port's ``direction_deg``
    replaced by ``direction_deg`` -- ``None`` removes the key. The controls an
    explicit null has to match."""
    copy = json.loads(json.dumps(report))
    for port in copy["ports"]:
        port.pop("direction_deg", None)
        if direction_deg is not None:
            port["direction_deg"] = direction_deg
    return copy


def _placed_copies(report, stated, count):
    """``count`` copies of ``report`` to place, each stating ``direction_deg``
    as ``stated``: ``"null"`` embeds the response exactly as `klt
    gen-compose` wrote it, ``None`` removes the key, a number states it."""
    if stated == "null":
        return [json.loads(json.dumps(report)) for _ in range(count)]
    return [_stating_direction(report, stated) for _ in range(count)]


def _parent_request(pdk_root, output, reports, nets):
    """A parent placing ``reports`` as blocks ``a``, ``b``, ... in a row with
    a 3um gap, wiring ``nets`` -- ``[(net, [(block, port), ...])]`` -- on
    ``metal2``, the promoted ports' own layer (met1)."""
    ids = [chr(ord("a") + index) for index in range(len(reports))]
    bbox = reports[0]["bbox_um"]
    pitch = bbox["x1"] - bbox["x0"] + 3.0
    return {
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "blocks": [
            {"id": id_, "generator_report": report}
            for id_, report in zip(ids, reports, strict=True)
        ],
        "placement": {
            "strategy": "explicit",
            "order": ids,
            "origins_um": {
                id_: {"x": pitch * n, "y": 0.0} for n, id_ in enumerate(ids)
            },
        },
        "options": {"cell_name": "parent", "output": str(output)},
        "connectivity": [
            {
                "net": net,
                "pins": [{"block": block, "port": port} for block, port in pins],
            }
            for net, pins in nets
        ],
        "routing": {"layer_role": "metal2", "width_um": 0.3},
    }


def _routing_view(response):
    """A compose response minus the output path, the one field two runs on
    behalf of two output files differ in."""
    return {k: v for k, v in response.items() if k != "gds_path"}


def _cli_gen_compose(tmp_path, capsys, name, request):
    """Run ``klt gen-compose --format json`` on ``request`` written to disk
    and return ``(exit_code, routing view of the response)``. A traceback
    anywhere, or anything at all on stderr, fails the test before the caller
    reads the response."""
    request_path = tmp_path / f"{name}.request.json"
    request_path.write_text(json.dumps(request))
    exit_code = main(["gen-compose", str(request_path), "--format", "json"])
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out + captured.err
    assert captured.err == ""
    return exit_code, _routing_view(json.loads(captured.out))


def _cli_null_matches_east(tmp_path, pdk_root, capsys, labels, count, nets):
    """Run one parent through the CLI twice, every embedded leaf port stating
    ``direction_deg`` as `klt gen-compose` wrote it (``null``) and then as
    ``0``. The two runs must answer identically (#9527); their shared
    ``(exit_code, response)`` is returned."""
    leaf = _label_port_leaf(tmp_path, pdk_root, labels)
    results = {
        stated: _cli_gen_compose(
            tmp_path,
            capsys,
            str(stated),
            _parent_request(
                pdk_root,
                tmp_path / f"{stated}.gds",
                _placed_copies(leaf, stated, count),
                nets,
            ),
        )
        for stated in ("null", 0)
    }
    assert results["null"] == results[0]
    return results["null"]


#: How each embedded copy of the leaf response states ``direction_deg``: as
#: written (``"null"``), with the key absent (``None``), or facing east.
_STATED = [
    pytest.param("null", id="null"),
    pytest.param(None, id="absent"),
    pytest.param(0, id="east"),
]


@pytest.mark.parametrize("stated", _STATED)
def test_compose_parent_routes_to_a_promoted_port_with_null_direction_deg(
    tmp_path, pdk_root, stated
):
    # #9527: a port promoted from a label-derived one reports `direction_deg:
    # null`, and each reader defaults only a *missing* key -- `int(None)` was
    # a TypeError (exit 1, a traceback) in `_snap_port_to_grid` and, past it,
    # in `route_two_pin`, for any parent naming such a port in
    # `connectivity[]`. The null the tool itself writes must compose exactly
    # like a port that omits the key or faces east.
    leaf = _label_port_leaf(tmp_path, pdk_root)
    assert (
        leaf["ports"][0]["direction_deg"] is None
    )  # the leaf response keeps its shape
    nets = [("N", [("a", "P"), ("b", "P")])]
    control = compose(
        _parent_request(
            pdk_root, tmp_path / "east.gds", _placed_copies(leaf, 0, 2), nets
        )
    )
    assert control["unrouted_nets"] == []
    assert control["nets"][0]["routed"] is True

    parent = compose(
        _parent_request(
            pdk_root, tmp_path / "parent.gds", _placed_copies(leaf, stated, 2), nets
        )
    )
    assert _routing_view(parent) == _routing_view(control)
    assert (tmp_path / "parent.gds").is_file()


@pytest.mark.parametrize("stated", _STATED)
def test_compose_self_net_is_checked_against_a_null_direction_sibling(
    tmp_path, pdk_root, stated
):
    # The third `int(direction_deg)` reader: a same-block leg is tested
    # against every *other* port of its own block on the route's layer
    # (`_same_layer_short_reason`), so a null-direction sibling the net never
    # names crashed the leg too. Here the sibling sits between the two pins
    # on their own strip; the leg routes.
    labels = (("P", 0.5), ("Q", 1.5), ("R", 2.5))
    leaf = _label_port_leaf(tmp_path, pdk_root, labels)
    nets = [("BUS", [("a", "P"), ("a", "R")])]
    control = compose(
        _parent_request(
            pdk_root, tmp_path / "east.gds", _placed_copies(leaf, 0, 1), nets
        )
    )
    assert control["unrouted_nets"] == []
    assert control["nets"][0]["routed"] is True

    parent = compose(
        _parent_request(
            pdk_root, tmp_path / "parent.gds", _placed_copies(leaf, stated, 1), nets
        )
    )
    assert _routing_view(parent) == _routing_view(control)


def test_cli_gen_compose_null_direction_deg_on_a_routed_pin(tmp_path, pdk_root, capsys):
    # Through the CLI (#9527): the issue's own three-call reproduction -- a
    # leaf whose promoted port states no facing side, placed twice and wired
    # by the parent. It answers exactly as the same request does when every
    # port states `direction_deg: 0`: a JSON envelope on stdout, exit 0,
    # nothing on stderr, never a traceback.
    exit_code, response = _cli_null_matches_east(
        tmp_path, pdk_root, capsys, (("P", 0.5),), 2, [("N", [("a", "P"), ("b", "P")])]
    )
    assert exit_code == 0
    assert response["unrouted_nets"] == []
    assert response["nets"][0]["routed"] is True


def test_cli_gen_compose_null_direction_deg_on_an_unrouted_pin(
    tmp_path, pdk_root, capsys
):
    # The pins the router declines matter as much: `_snap_routed_ports_to_grid`
    # walks every pin named in `connectivity[]`, routed or not. `N` is
    # declined as reaching its east-facing pins from behind (#1895) -- the
    # usual answer for these ports -- so the run is a partial success, exit 3
    # with the JSON envelope, while `CROSS` routes.
    nets = [
        ("N", [("a", "P"), ("b", "P")]),
        ("CROSS", [("a", "Q"), ("c", "Q")]),
    ]
    exit_code, response = _cli_null_matches_east(
        tmp_path, pdk_root, capsys, (("P", 0.5), ("Q", 1.5)), 3, nets
    )
    assert exit_code == 3
    assert response["unrouted_nets"] == ["N"]
    assert response["nets"][1]["routed"] is True
    (declined,) = response["nets"][0]["legs"]
    assert "reaches the pin from behind" in declined["reason"]


def test_cli_gen_compose_non_numeric_direction_deg_is_an_error_envelope(
    tmp_path, pdk_root, capsys
):
    # A report is trusted, not licensed to crash: `direction_deg: "east"`
    # reached `int("east")` as a ValueError traceback. It is refused when the
    # report is read, as the shared error envelope.
    leaf = _label_port_leaf(tmp_path, pdk_root)
    report = _stating_direction(leaf, 0)
    report["ports"][0]["direction_deg"] = "east"
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            _parent_request(
                pdk_root,
                tmp_path / "parent.gds",
                [report, leaf],
                [("N", [("a", "P"), ("b", "P")])],
            )
        )
    )
    assert main(["gen-compose", str(request_path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    assert json.loads(captured.err)["error"]["message"] == (
        "blocks[0] (id 'a').generator_report.ports[0] (name 'P').direction_deg "
        "must be a finite number or null, got 'east'"
    )
    assert not (tmp_path / "parent.gds").exists()


@pytest.mark.parametrize("direction_deg", [0, 90, 180, 270])
def test_parse_blocks_drops_a_null_report_port_direction_and_keeps_a_stated_one(
    direction_deg,
):
    # #9527: an explicit `direction_deg: null` in a generator_report port is
    # dropped once, when the report is read, so every reader's
    # `.get("direction_deg", 0)` default applies to it. A stated direction is
    # untouched and the caller's own report is never rewritten.
    def report(stated):
        port = {
            "name": "P",
            "x_um": 1.0,
            "y_um": 0.085,
            "layer": {"layer": 68, "datatype": 20},
        }
        if stated != "absent":
            port["direction_deg"] = stated
        return {
            "generator": "gen-compose",
            "cell_name": "leaf",
            "gds_path": "leaf.gds",
            "bbox_um": {"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 0.17},
            "ports": [port],
        }

    def port_of(stated):
        blocks = _parse_blocks([{"id": "a", "generator_report": report(stated)}])
        return blocks["a"]["ports"]["P"]

    absent = port_of("absent")
    assert port_of(None) == absent
    assert "direction_deg" not in port_of(None)
    assert port_of(direction_deg) == {**absent, "direction_deg": direction_deg}


def test_parse_blocks_leaves_the_callers_report_as_it_wrote_it():
    # The null is dropped from a copy: the report the caller handed in (and a
    # level below's own response, which it may still print or write) keeps
    # stating `direction_deg: null`.
    report = {
        "generator": "gen-compose",
        "cell_name": "leaf",
        "gds_path": "leaf.gds",
        "bbox_um": {"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 0.17},
        "ports": [{"name": "P", "direction_deg": None}],
    }
    blocks = _parse_blocks([{"id": "a", "generator_report": report}])
    assert "direction_deg" not in blocks["a"]["ports"]["P"]
    assert report["ports"][0] == {"name": "P", "direction_deg": None}


@pytest.mark.parametrize(
    "direction_deg",
    ["east", True, float("nan"), float("inf"), 10**400],
    ids=["string", "bool", "nan", "inf", "huge-int"],
)
def test_parse_blocks_rejects_a_non_numeric_report_port_direction(direction_deg):
    # Every value `int()` cannot take was a traceback from whichever
    # `direction_deg` reader met it first (#9527); none is a direction a
    # `klt` verb reports.
    report = {
        "generator": "gen-compose",
        "cell_name": "leaf",
        "gds_path": "leaf.gds",
        "bbox_um": {"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 0.17},
        "ports": [
            {"name": "P", "x_um": 1.0, "y_um": 0.085, "direction_deg": direction_deg}
        ],
    }
    with pytest.raises(
        GenComposeError, match=r"ports\[0\] \(name 'P'\)\.direction_deg must be"
    ):
        _parse_blocks([{"id": "a", "generator_report": report}])
