"""Interface labels for ``compose`` (#8617): which text a routed net's label
carries, which routed nets are labelled at all, and ``pins[].labelled`` as a
statement about the stream rather than about the request.

``interface_labels`` is a Python-level argument of ``compose()`` (what
``klt layout-plan execute`` passes), not a request field: a ``gen-compose``
request keeps labelling every routed net by its own name.
"""

from __future__ import annotations

import collections

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_draw import apply_interface_labels, emitted_label_nets
from test_gen_compose import _conn_pins_request, _make_install
from test_gen_compose_blocking_net import _three_net_crossing_request

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _top_texts(gds_path: str) -> collections.Counter:
    """Every text on the top cell itself (not its sub-cells), with multiplicity."""
    layout = kdb.Layout()
    layout.read(gds_path)
    top = layout.top_cell()
    texts: collections.Counter = collections.Counter()
    for index in layout.layer_indexes():
        for shape in top.shapes(index).each():
            if shape.is_text():
                texts[shape.text_string] += 1
    return texts


def _request(tmp_path, pdk_root, out):
    # N1 is routed b1.P2 <-> b2.P1 and promoted through pins[] as well.
    return _conn_pins_request(
        tmp_path, pdk_root, [{"net": "N1", "block": "b1", "port": "P2"}], out=out
    )


def test_default_compose_labels_a_routed_net_with_its_own_name(tmp_path, pdk_root):
    report = compose(_request(tmp_path, pdk_root, "default.gds"))
    assert _top_texts(report["gds_path"]) == {"N1": 1}
    assert report["pins"][0]["labelled"] is True
    assert [p["name"] for p in report["ports"]] == ["N1"]


def test_interface_labels_rename_the_text_and_keep_the_net_identifier(
    tmp_path, pdk_root
):
    report = compose(
        _request(tmp_path, pdk_root, "renamed.gds"), interface_labels={"N1": "n1_port"}
    )
    assert _top_texts(report["gds_path"]) == {"n1_port": 1}
    # The JSON identifier stays the canonical net; the composed cell's port
    # is addressed by the text actually written to the stream.
    assert report["pins"] == [
        {"net": "N1", "block": "b1", "port": "P2", "labelled": True}
    ]
    assert [(p["name"], p["net"]) for p in report["ports"]] == [("n1_port", "N1")]
    assert [n["net"] for n in report["nets"]] == ["N1"]
    assert report["nets"][0]["routed"] is True


def test_a_routed_net_outside_the_interface_gets_no_label(tmp_path, pdk_root):
    # N1 still routes (same geometry, same response), but with no entry in
    # the interface it is an internal net: nothing is written for it, so the
    # pin promoted on it cannot be reported as labelled.
    report = compose(_request(tmp_path, pdk_root, "internal.gds"), interface_labels={})
    assert _top_texts(report["gds_path"]) == {}
    assert report["nets"][0]["routed"] is True
    assert report["pins"] == [
        {"net": "N1", "block": "b1", "port": "P2", "labelled": False}
    ]
    assert any("N1" in n and "no label" in n for n in report["drc_hints"]["notes"])


@pytest.mark.parametrize(
    ("pinned", "budget", "assignments", "open_nets"),
    [
        pytest.param(False, 32, {"NET_V2": "metal3"}, [], id="winning-assignment"),
        pytest.param(True, 1, {}, [], id="already-routed"),
        pytest.param(False, 1, {}, ["NET_V2"], id="budget-exhausted"),
    ],
)
def test_suggested_layout_and_replay_keep_interface_labels(
    tmp_path, pdk_root, pinned, budget, assignments, open_nets
):
    request, _ = _three_net_crossing_request(
        tmp_path, pdk_root, tmp_path / "search.gds"
    )
    if pinned:
        request["connectivity"][2]["layer_role"] = "metal3"
    labels = {"NET_H": "external_h"}
    request["routing"].update(suggest_layers=True, suggest_layers_budget=budget)
    result = compose(request, interface_labels=labels)
    suggested = result["layer_suggestions"]["assignments"]
    assert suggested == assignments

    del request["routing"]["suggest_layers"]
    del request["routing"]["suggest_layers_budget"]
    for net in request["connectivity"]:
        if net["net"] in suggested:
            net["layer_role"] = suggested[net["net"]]
    request["options"]["output"] = str(tmp_path / "replay.gds")
    replay = compose(request, interface_labels=labels)

    assert result["unrouted_nets"] == replay["unrouted_nets"] == open_nets
    assert (
        _top_texts(result["gds_path"])
        == _top_texts(replay["gds_path"])
        == {"external_h": 1}
    )


@pytest.mark.parametrize(
    ("interface_labels", "expected_texts"),
    [(None, {"N1": 1}), ({}, {}), ({"N1": "n1_port"}, {"n1_port": 1})],
)
def test_direct_pin_placement_obeys_the_interface(
    tmp_path, pdk_root, interface_labels, expected_texts
):
    request = _request(tmp_path, pdk_root, "direct.gds")
    del request["connectivity"]
    report = compose(request, interface_labels=interface_labels)

    assert _top_texts(report["gds_path"]) == expected_texts
    assert report["pins"] == [
        {"net": "N1", "block": "b1", "port": "P2", "labelled": bool(expected_texts)}
    ]


# --- the evidence helpers, on routed geometry that compose() cannot easily
# --- produce on demand (partial and layer-less nets) ------------------------


def _leg(net, *, label=True, layer=(67, 5), points=((0.0, 0.0), (1.0, 0.0))):
    return {"net": net, "points_um": list(points), "label": label, "label_layer": layer}


def test_partial_net_with_a_labelled_drawn_leg_counts_as_labelled():
    # Only the legs that drew are in routed_geometry; the first of them carries
    # the net's one label (compose marks it `label: True`).
    routed = [_leg("VDD", label=True), _leg("VDD", label=False)]
    assert emitted_label_nets(routed, None) == {"VDD"}


def test_a_net_that_drew_no_leg_has_no_label():
    # A net whose every candidate leg was rejected contributes nothing to
    # routed_geometry, so nothing can be named for it.
    assert emitted_label_nets([_leg("OTHER")], None) == {"OTHER"}
    assert "VDD" not in emitted_label_nets([_leg("OTHER")], None)
    assert emitted_label_nets([], None) == set()


def test_no_label_layer_or_a_degenerate_path_writes_no_text():
    routed = [
        _leg("NOLAYER", layer=None),
        _leg("SHORT", points=((0.0, 0.0),)),
        _leg("SUPPRESSED", label=False),
    ]
    assert emitted_label_nets(routed, None) == set()


def test_an_entry_without_its_own_label_layer_uses_the_default():
    entry = {"net": "N", "points_um": [(0.0, 0.0), (1.0, 0.0)]}
    assert emitted_label_nets([entry], (67, 5)) == {"N"}
    assert emitted_label_nets([entry], None) == set()


def test_apply_interface_labels_is_a_noop_without_an_interface():
    routed = [_leg("A"), _leg("B")]
    pins = [{"net": "A", "block": "b", "port": "p"}]
    assert apply_interface_labels(routed, pins, None, None) == {"A", "B"}
    assert all("label_text" not in leg for leg in routed)
    assert all(leg["label"] is True for leg in routed)
    assert "label_text" not in pins[0]


def test_apply_interface_labels_renames_interface_nets_and_mutes_the_rest():
    routed = [_leg("A"), _leg("B")]
    pins = [{"net": "A", "block": "b", "port": "p"}]
    assert apply_interface_labels(routed, pins, {"A": "a_port"}, None) == {"A"}
    assert routed[0]["label_text"] == "a_port" and routed[0]["label"] is True
    assert routed[1]["label"] is False and "label_text" not in routed[1]
    assert pins[0]["label_text"] == "a_port"


# --- Declare-only requests (#11244) ------------------------------------------
# No route is drawn, so no route carries a connectivity[] net's label: a
# pins[] entry on such a net is an ordinary pin labelled at its own port,
# not a promotion of a router label that does not exist.


def test_a_declare_only_request_labels_a_connectivity_wired_pin_at_its_port(
    tmp_path, pdk_root
):
    request = _request(tmp_path, pdk_root, "declare.gds")
    request["routing"] = {}
    report = compose(request)

    assert report["unrouted_nets"] == ["N1"]
    assert _top_texts(report["gds_path"]) == {"N1": 1}
    assert report["pins"] == [
        {"net": "N1", "block": "b1", "port": "P2", "labelled": True}
    ]
    assert [p["name"] for p in report["ports"]] == ["N1"]
    assert not any("was not labelled" in note for note in report["drc_hints"]["notes"])


def test_a_declare_only_pin_follows_the_interface_mapping(tmp_path, pdk_root):
    # The label is written under the interface spelling, and a pin outside
    # the declared interface still gets none.
    request = _request(tmp_path, pdk_root, "declare_interface.gds")
    del request["routing"]
    report = compose(request, interface_labels={"N1": "n1_port"})
    assert _top_texts(report["gds_path"]) == {"n1_port": 1}
    assert report["pins"][0]["labelled"] is True
    assert [(p["name"], p["net"]) for p in report["ports"]] == [("n1_port", "N1")]

    report = compose(
        _request(tmp_path, pdk_root, "declare_internal.gds"), interface_labels={}
    )
    assert _top_texts(report["gds_path"]) == {}
    assert report["pins"][0]["labelled"] is False


def test_a_routed_request_still_takes_the_pin_label_from_the_route(tmp_path, pdk_root):
    # The guard: with routing, the same pin keeps its pre-#11244 behaviour.
    report = compose(_request(tmp_path, pdk_root, "routed.gds"))
    assert report["unrouted_nets"] == []
    assert _top_texts(report["gds_path"]) == {"N1": 1}
    assert report["pins"][0]["labelled"] is True
