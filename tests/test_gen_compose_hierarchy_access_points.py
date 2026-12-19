"""One net promoted at more than one point of a composed cell (#9522).

A composed block reports exactly one addressable port per promoted *name*,
and a parent-level leg may approach a port only from the side it faces
(#1895). So a net shared by three sibling blocks in a row could not be wired
hierarchically: the middle block's single port faced one neighbour, and the
leg arriving from the other side was declined. ``pins[].name`` lets the same
``net`` be promoted at two points under two names, each addressable one level
up; ``pins[].request.direction_deg`` (tested in
``test_gen_compose_port_request.py``) states which side a port faces.

Synthetic sky130 fixtures only (open PDK layer numbers); every child is a
real ``klt gen-compose`` response fed back in unmodified, the way a caller
nests compositions (#1189).
"""

import hashlib

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen_compose
from klayout_tools.gen_compose import (
    GenComposeError,
    _parse_blocks,
    compose,
    compute_row_offsets,
    translate_bbox,
)
from test_gen_compose import _gen_block, _make_install

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: The rejection wording #1895 gives a leg that reaches a port from behind.
AWAY_FROM_PIN = "on the side *away* from its own pin"
REPEAT_NOTE = (
    "pin 'BUS' (block 'r2' port 'P2') repeats a net name already promoted into "
    "the composed cell's own ports[] -- only the first is addressable by name "
    "if this response is reused as a blocks[].generator_report"
)


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def _pdk(pdk_root):
    return {"variant": "sky130A", "root": str(pdk_root)}


def _strip(tmp_path, pdk_root, cell_name):
    return _gen_block(tmp_path, pdk_root, "resistor_strip", cell_name)


def _bus_pin(port, **extra):
    """A ``pins[]`` entry on ``r1.P1`` (west edge) or ``r2.P2`` (east edge)."""
    return {
        "net": "BUS",
        "block": "r1" if port == "P1" else "r2",
        "port": port,
        **extra,
    }


def _row(tmp_path, pdk_root, name, blocks, pins, routed=False, **extra):
    """Compose ``blocks`` (``{id: generator_report}``) in a row and promote
    ``pins``; with ``routed`` the first two are joined by a ``MID`` leg."""
    ids = list(blocks)
    request = {
        "pdk": _pdk(pdk_root),
        "blocks": [{"id": i, "generator_report": blocks[i]} for i in ids],
        "placement": {"strategy": "row", "order": ids, "spacing_um": 2.0},
        "pins": pins,
        "options": {"cell_name": name, "output": str(tmp_path / f"{name}.gds")},
    }
    if routed:
        request["connectivity"] = [
            {
                "net": "MID",
                "pins": [
                    {"block": ids[0], "port": "P2"},
                    {"block": ids[1], "port": "P1"},
                ],
            }
        ]
        request["routing"] = {"layer_role": "metal", "width_um": 0.17}
    return compose(request, **extra)


def _strips(tmp_path, pdk_root, name):
    """Two ``resistor_strip`` reports for ``name``'s ``r1`` / ``r2``."""
    return {
        "r1": _strip(tmp_path, pdk_root, f"{name}_r1"),
        "r2": _strip(tmp_path, pdk_root, f"{name}_r2"),
    }


def _child(tmp_path, pdk_root, name, pins):
    """One child of a hierarchical design: two strips with ``MID`` routed
    between them and ``pins`` promoted. ``P1`` of the west strip faces west at
    the child's west edge (x = 0) and ``P2`` of the east strip faces east at
    its east edge (x = 20.52); both sit at y = 0.21.
    """
    return _row(
        tmp_path, pdk_root, name, _strips(tmp_path, pdk_root, name), pins, routed=True
    )


def _parent(tmp_path, pdk_root, children, bus_pins, **net):
    """Place ``children`` (``{id: response}``) in a row and route ``BUS``
    through ``bus_pins`` at the parent level."""
    ids = list(children)
    return compose(
        {
            "pdk": _pdk(pdk_root),
            "blocks": [{"id": i, "generator_report": children[i]} for i in ids],
            "placement": {"strategy": "row", "order": ids, "spacing_um": 2.0},
            "connectivity": [{"net": "BUS", "pins": bus_pins, **net}],
            "routing": {"layer_role": "metal", "width_um": 0.17},
            "options": {"cell_name": "parent", "output": str(tmp_path / "parent.gds")},
        }
    )


def _legs(report):
    """``{(block, port) pair: leg}`` for the response's single net."""
    (net,) = report["nets"]
    return {
        tuple((p["block"], p["port"]) for p in leg["pins"]): leg for leg in net["legs"]
    }


def _reasons(legs):
    return [leg["reason"] for leg in legs.values()]


def _sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def _top_texts(gds_path):
    """``(text, x_um)`` labels on the written top cell itself, sorted."""
    layout = kdb.Layout()
    layout.read(gds_path)
    return sorted(
        (s.text.string, round(s.text.x * layout.dbu, 6))
        for s in layout.top_cell().shapes(layout.layer(67, 5)).each()
        if s.is_text()
    )


# --------------------------------------------------------------------------- #
# pins[].name -- a second access point for one net, addressable by name
# --------------------------------------------------------------------------- #


def test_same_net_pins_with_distinct_names_are_both_addressable_one_level_up(
    tmp_path, pdk_root
):
    # The middle block of a row: BUS is reachable at its west edge (toward the
    # west neighbour) and at its east edge (toward the east one). One net, two
    # points, two names.
    child = _child(
        tmp_path,
        pdk_root,
        "middle",
        [_bus_pin("P1", name="BUS_W"), _bus_pin("P2", name="BUS_E")],
    )

    assert [(p["name"], p["net"]) for p in child["ports"]] == [
        ("BUS_W", "BUS"),
        ("BUS_E", "BUS"),
    ]
    west, east = child["ports"]
    assert (west["x_um"], west["direction_deg"]) == (0.0, 180)
    assert (east["x_um"], east["direction_deg"]) == (20.52, 0)
    # Each entry still records the sub-block port it came from.
    assert (west["block"], west["port"]) == ("r1", "P1")
    assert (east["block"], east["port"]) == ("r2", "P2")
    # Distinct names need no repeat note -- nothing collapses one level up.
    assert child["drc_hints"]["notes"] == []

    # Addressable by name: the parent's own lookup keeps both ports.
    block = _parse_blocks([{"id": "m", "generator_report": child}])["m"]
    assert set(block["ports"]) == {"BUS_W", "BUS_E"}
    assert block["ports"]["BUS_W"]["direction_deg"] == 180
    assert block["ports"]["BUS_E"]["direction_deg"] == 0

    # The name is an address only: both labels still read BUS, so the two
    # points stay one net for `klt extract`.
    assert _top_texts(child["gds_path"]) == [
        ("BUS", 0.0),
        ("BUS", 20.52),
        ("MID", 10.26),
    ]


def test_a_pin_name_changes_nothing_in_the_written_stream(tmp_path, pdk_root):
    # `name` renames the address in ports[] and nothing else: the same request
    # with and without it writes byte-identical geometry and labels (same
    # cells, same streams -- only the output file differs), and the per-pin
    # response entries are the same.
    strips = _strips(tmp_path, pdk_root, "same")
    digests = {}
    for tag, pin in (
        ("named", _bus_pin("P1", name="BUS_W")),
        ("unnamed", _bus_pin("P1")),
    ):
        report = compose(
            {
                "pdk": _pdk(pdk_root),
                "blocks": [{"id": i, "generator_report": strips[i]} for i in strips],
                "placement": {
                    "strategy": "row",
                    "order": list(strips),
                    "spacing_um": 2.0,
                },
                "pins": [pin],
                "options": {
                    "cell_name": "same",
                    "output": str(tmp_path / f"{tag}.gds"),
                },
            }
        )
        digests[tag] = _sha256(report["gds_path"])
        assert report["pins"] == [
            {"net": "BUS", "block": "r1", "port": "P1", "labelled": True}
        ]
        assert [p["name"] for p in report["ports"]] == [pin.get("name", "BUS")]
    assert digests["named"] == digests["unnamed"]


def test_unnamed_same_net_entries_keep_their_net_name_and_the_repeat_note(
    tmp_path, pdk_root
):
    # Without `name` nothing changes from before #9522: both entries appear
    # under the net's own name, the note still reports the repeat, and one
    # level up only one of them is addressable.
    child = _child(tmp_path, pdk_root, "dup", [_bus_pin("P1"), _bus_pin("P2")])
    assert [p["name"] for p in child["ports"]] == ["BUS", "BUS"]
    assert child["drc_hints"]["notes"] == [REPEAT_NOTE]
    block = _parse_blocks([{"id": "d", "generator_report": child}])["d"]
    assert list(block["ports"]) == ["BUS"]


def test_same_net_entries_sharing_an_interface_label_still_warn(tmp_path, pdk_root):
    # The library-only interface mapping (#8617) names a promoted port by its
    # label text, so two same-net entries under one mapping share one name
    # with no `name` involved -- the repeat note must still fire.
    report = _row(
        tmp_path,
        pdk_root,
        "iface",
        _strips(tmp_path, pdk_root, "iface"),
        [_bus_pin("P1"), _bus_pin("P2")],
        interface_labels={"BUS": "VDD"},
    )
    assert [p["name"] for p in report["ports"]] == ["VDD", "VDD"]
    assert report["drc_hints"]["notes"] == [REPEAT_NOTE]


def test_an_explicit_name_wins_over_the_interface_label(tmp_path, pdk_root):
    # Precedence: the entry's own `name`, else its interface `label_text`,
    # else its `net`. The label written is the interface text either way.
    report = _row(
        tmp_path,
        pdk_root,
        "prec",
        _strips(tmp_path, pdk_root, "prec"),
        [_bus_pin("P1", name="BUS_W"), _bus_pin("P2")],
        interface_labels={"BUS": "VDD"},
    )
    assert [(p["name"], p["net"]) for p in report["ports"]] == [
        ("BUS_W", "BUS"),
        ("VDD", "BUS"),
    ]
    assert report["drc_hints"]["notes"] == []
    assert _top_texts(report["gds_path"]) == [("VDD", 0.0), ("VDD", 20.52)]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # Two entries stating the same name.
        ({"net": "A", "name": "X"}, {"net": "B", "name": "X"}),
        # A stated name equal to another entry's net-derived name.
        ({"net": "A"}, {"net": "B", "name": "A"}),
        ({"net": "A", "name": "A"}, {"net": "A"}),
        # The same net twice under one stated name.
        ({"net": "A", "name": "A2"}, {"net": "A", "name": "A2"}),
    ],
)
def test_a_pin_name_repeating_another_promoted_name_is_rejected(
    tmp_path, pdk_root, first, second
):
    # A stated name must be the entry's alone: a parent resolves a port by
    # name, so a repeat would silently replace the first port one level up.
    # Refused at request-parse time, before anything is drawn.
    pins = [
        {**first, "block": "r1", "port": "P1"},
        {**second, "block": "r2", "port": "P1"},
    ]
    with pytest.raises(
        GenComposeError, match="promotes the name '.*', which request.pins\\[0\\]"
    ) as info:
        _row(tmp_path, pdk_root, "clash", _strips(tmp_path, pdk_root, "clash"), pins)
    assert "give the second entry a distinct 'name'" in str(info.value)
    assert not (tmp_path / "clash.gds").exists()


@pytest.mark.parametrize(
    ("pins", "names"),
    [
        # Naming a port after its own net is the default spelled out.
        ([{"net": "A", "name": "A"}], ["A"]),
        ([{"net": "A", "name": "A"}, {"net": "A", "name": "A2"}], ["A", "A2"]),
        ([{"net": "A", "name": "A"}, {"net": "B", "name": "B"}], ["A", "B"]),
    ],
)
def test_distinct_names_never_clash(tmp_path, pdk_root, pins, names):
    report = _row(
        tmp_path,
        pdk_root,
        "distinct",
        _strips(tmp_path, pdk_root, "distinct"),
        [
            {**p, "block": "r1" if i == 0 else "r2", "port": "P1"}
            for i, p in enumerate(pins)
        ],
    )
    assert [p["name"] for p in report["ports"]] == names
    assert report["drc_hints"]["notes"] == []


@pytest.mark.parametrize("name", ["", 3, 1.5, True, ["A"]])
def test_a_pin_name_must_be_a_non_empty_string(tmp_path, pdk_root, name):
    with pytest.raises(
        GenComposeError,
        match=r"pins\[0\] \(net 'BUS'\)\.name must be a non-empty string",
    ):
        _row(
            tmp_path,
            pdk_root,
            "badname",
            _strips(tmp_path, pdk_root, "badname"),
            [_bus_pin("P1", name=name)],
        )


def test_a_null_pin_name_is_absent(tmp_path, pdk_root):
    report = _row(
        tmp_path,
        pdk_root,
        "nullname",
        _strips(tmp_path, pdk_root, "nullname"),
        [_bus_pin("P1", name=None)],
    )
    assert [p["name"] for p in report["ports"]] == ["BUS"]


# --------------------------------------------------------------------------- #
# The report: three sibling composed blocks in a row sharing one net
# --------------------------------------------------------------------------- #

TWO_POINTS = [_bus_pin("P1", name="BUS_W"), _bus_pin("P2", name="BUS_E")]
FOUR_BUS_PINS = [
    {"block": "c0", "port": "BUS"},
    {"block": "c1", "port": "BUS_W"},
    {"block": "c1", "port": "BUS_E"},
    {"block": "c2", "port": "BUS"},
]


def _three_in_a_row(tmp_path, pdk_root, middle_pins):
    """``c0`` exposes BUS at its east edge, ``c2`` at its west edge, and the
    middle ``c1`` as ``middle_pins`` says."""
    return {
        "c0": _child(tmp_path, pdk_root, "c0", [_bus_pin("P2")]),
        "c1": _child(tmp_path, pdk_root, "c1", middle_pins),
        "c2": _child(tmp_path, pdk_root, "c2", [_bus_pin("P1")]),
    }


def test_three_blocks_in_a_row_share_one_net_through_the_middle_blocks_two_points(
    tmp_path, pdk_root
):
    # Before #9522 the middle block could expose BUS once, facing one
    # neighbour; the leg arriving from the other side was declined with the
    # #1895 far-side rejection. With two named access points, each facing its
    # own neighbour, both parent-level legs are plain approaches.
    children = _three_in_a_row(tmp_path, pdk_root, TWO_POINTS)
    parent = _parent(tmp_path, pdk_root, children, FOUR_BUS_PINS)

    (net,) = parent["nets"]
    assert net["net"] == "BUS"
    assert parent["unrouted_nets"] == []
    assert net["status"] == "routed" and net["routed"] is True
    legs = _legs(parent)
    assert legs[("c0", "BUS"), ("c1", "BUS_W")]["routed"] is True
    assert legs[("c1", "BUS_E"), ("c2", "BUS")]["routed"] is True
    # Nothing is declined for reaching a port from behind.
    assert not any(r and AWAY_FROM_PIN in r for r in _reasons(legs))

    # The parent instantiates the three children whole, hierarchy intact.
    layout = kdb.Layout()
    layout.read(parent["gds_path"])
    assert len(list(layout.top_cell().each_inst())) == 3


def test_the_row_still_wires_when_only_two_blocks_share_the_net(tmp_path, pdk_root):
    # A net shared by two blocks only needs one point on each; the second
    # access point on the middle block is simply not named.
    children = _three_in_a_row(tmp_path, pdk_root, TWO_POINTS)
    parent = _parent(
        tmp_path,
        pdk_root,
        {"c0": children["c0"], "c1": children["c1"]},
        [{"block": "c0", "port": "BUS"}, {"block": "c1", "port": "BUS_W"}],
    )
    (net,) = parent["nets"]
    assert net["status"] == "routed"
    assert list(_legs(parent)) == [(("c0", "BUS"), ("c1", "BUS_W"))]


def _placed_row(children, spacing_um=2.0):
    """The parent's own view of a row of children: parsed blocks, placement
    offsets and placed bboxes, exactly as ``compose`` derives them."""
    blocks = _parse_blocks(
        [{"id": i, "generator_report": children[i]} for i in children]
    )
    order = list(children)
    bboxes = {i: blocks[i]["bbox_um"] for i in order}
    offsets = compute_row_offsets(order, bboxes, spacing_um=spacing_um)
    placed = {i: translate_bbox(bboxes[i], offsets[i]) for i in order}
    return blocks, offsets, placed


def _leg(row, block_a, port_a, block_b, port_b):
    """One parent-level leg between two promoted ports, on the children's
    own li1 plane -- the router alone, with no spanning-tree search, detour
    or plane climb to rescue it, so a rejection names its actual reason."""
    blocks, offsets, placed = row
    return gen_compose.route_two_pin(
        {"block": block_a, "port": port_a},
        {"block": block_b, "port": port_b},
        blocks,
        offsets,
        placed,
        0.17,
        route_layer=(67, 20),
    )


def test_without_a_second_access_point_the_far_leg_reaches_the_port_from_behind(
    tmp_path, pdk_root
):
    # The report's premise, on the router's own terms: the middle block
    # exposes BUS once (two unnamed entries, of which a parent addresses the
    # later -- the east edge, facing east), so the leg arriving from the west
    # is declined with the #1895 far-side rejection.
    children = _three_in_a_row(tmp_path, pdk_root, [_bus_pin("P1"), _bus_pin("P2")])
    row = _placed_row(children)
    far = _leg(row, "c0", "BUS", "c1", "BUS")
    assert far["routed"] is False
    assert AWAY_FROM_PIN in far["reason"]
    assert "which faces 0deg" in far["reason"]
    # The near leg, arriving on the side that one port does face, is fine.
    assert _leg(row, "c1", "BUS", "c2", "BUS")["routed"] is True


def test_each_access_point_is_approached_from_the_side_it_faces(tmp_path, pdk_root):
    # With two named access points the west leg lands on the west one and the
    # east leg on the east one; each is still refused from behind, so the
    # second point opens one approach without weakening the other.
    children = _three_in_a_row(tmp_path, pdk_root, TWO_POINTS)
    row = _placed_row(children)
    assert _leg(row, "c0", "BUS", "c1", "BUS_W")["routed"] is True
    assert _leg(row, "c1", "BUS_E", "c2", "BUS")["routed"] is True
    from_behind = _leg(row, "c0", "BUS", "c1", "BUS_E")
    assert from_behind["routed"] is False
    assert AWAY_FROM_PIN in from_behind["reason"]
