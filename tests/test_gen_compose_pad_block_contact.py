"""A landing pad must stay electrically separate from another net's block metal."""

from collections import Counter

import klayout.db as kdb
import pytest

from klayout_tools import gen_compose
from klayout_tools.extract import run_extract
from klayout_tools.gen_compose import compose
from klayout_tools.gen_compose_plane_climb import _climbable
from test_gen_compose import _isolate as _isolate

MET1, LI1 = (68, 20), (67, 20)


def _compose_cell_strips(tmp_path, specs, connectivity, *, extra_strips=None):
    """Hand-drawn ``blocks[].cell`` strips with declared ports, composed and
    extracted -- the fixture shape issue #7325's reproducer established.

    An empty sky130A root keeps every deck spacing rule unresolved, so the
    only rejection these tests can produce is an electrical-contact one.
    ``specs`` maps a block id to ``(layer, box, port_xy, direction_deg,
    origin)``; every net routes against the same metal2/metal3 request
    defaults the reproducer used.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    library = tmp_path / "library.gds"
    blocks = []
    for name, (layer, box, port_xy, direction_deg, _origin) in specs.items():
        cell = layout.create_cell(name)
        ports = []
        strips = [("P", layer, box, port_xy, direction_deg)]
        strips.extend((extra_strips or {}).get(name, []))
        for port, metal, rect, point, direction in strips:
            cell.shapes(layout.layer(*metal)).insert(
                kdb.DBox(*rect).to_itype(layout.dbu)
            )
            ports.append(
                {
                    "name": port,
                    "x_um": point[0],
                    "y_um": point[1],
                    "width_um": rect[3] - rect[1],
                    "direction_deg": direction,
                    "layer": {"layer": metal[0], "datatype": metal[1]},
                }
            )
        blocks.append(
            {
                "id": name,
                "cell": {"gds_path": str(library), "cell_name": name, "ports": ports},
            }
        )
    layout.write(str(library))
    (tmp_path / "pdk" / "sky130A" / "libs.tech").mkdir(parents=True)
    output = str(tmp_path / "top.gds")
    result = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(tmp_path / "pdk")},
            "blocks": blocks,
            "placement": {
                "strategy": "explicit",
                "order": list(specs),
                "origins_um": {
                    name: {"x": origin[0], "y": origin[1]}
                    for name, (_l, _b, _p, _d, origin) in specs.items()
                },
            },
            "connectivity": connectivity,
            "routing": {"layer_role": "metal2", "width_um": 0.14},
            "options": {"cell_name": "top", "output": output},
        },
        request_dir=str(tmp_path),
    )
    return result, run_extract(output, "sky130", top="top")


def _net_b_on_metal3():
    return {
        "net": "B",
        "pins": [{"block": "c", "port": "P"}, {"block": "d", "port": "P"}],
        "layer_role": "metal3",
        "width_um": 0.3,
    }


def _net_a(*blocks_):
    return {"net": "A", "pins": [{"block": b, "port": "P"} for b in blocks_]}


def test_intermediate_pad_sharing_an_edge_with_another_nets_block_wire(tmp_path):
    result, extracted = _compose_cell_strips(
        tmp_path,
        {
            "a1": (MET1, (0, 0, 1.0, 0.14), (1.0, 0.07), 0, (-1.0, -0.07)),
            "a2": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (4.0, -0.07)),
            "c": (LI1, (0, 0, 1.0, 0.17), (0.0, 0.085), 0, (4.31, -0.365)),
            "d": (LI1, (0, 0, 1.0, 0.17), (0.0, 0.085), 0, (9.31, -0.365)),
        },
        [_net_a("a1", "a2"), _net_b_on_metal3()],
    )
    assert result["unrouted_nets"] == ["B"]
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"]
    reason = statuses["B"]["legs"][0]["reason"]
    assert "block 'a2'" in reason
    assert "(68, 20)" in reason
    assert "net 'B'" in reason
    assert _climbable(reason)  # a higher plane may still lift this leg
    assert not extracted["merged_net_labels"]


def test_intermediate_pad_with_a_positive_gap_to_the_block_still_routes(tmp_path):
    result, extracted = _compose_cell_strips(
        tmp_path,
        {
            "a1": (MET1, (0, 0, 1.0, 0.14), (1.0, 0.07), 0, (-1.0, -0.07)),
            "a2": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (4.0, -0.07)),
            "c": (LI1, (0, 0, 1.0, 0.17), (0.0, 0.085), 0, (4.31, -0.5)),
            "d": (LI1, (0, 0, 1.0, 0.17), (0.0, 0.085), 0, (9.31, -0.5)),
        },
        [_net_a("a1", "a2"), _net_b_on_metal3()],
    )
    assert not result["unrouted_nets"]
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"] and statuses["B"]["routed"]
    assert not extracted["merged_net_labels"]


def test_far_pad_touching_another_nets_block_wire_at_a_corner_only(tmp_path):
    result, extracted = _compose_cell_strips(
        tmp_path,
        {
            "a1": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (6.02, -0.645)),
            "a2": (MET1, (0, 0, 1.0, 0.14), (1.0, 0.07), 0, (4.52, -0.645)),
            "c": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (4.31, -0.365)),
            "d": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (9.31, -0.365)),
        },
        [_net_a("a1", "a2"), _net_b_on_metal3()],
    )
    assert result["unrouted_nets"] == ["B"]
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"]
    reason = statuses["B"]["legs"][0]["reason"]
    assert "block 'a2'" in reason
    assert "net 'B'" in reason
    assert not extracted["merged_net_labels"]


def test_far_pad_with_a_positive_gap_merges_with_own_port_wire_only(tmp_path):
    result, extracted = _compose_cell_strips(
        tmp_path,
        {
            "a1": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (5.60, -0.70)),
            "a2": (MET1, (0, 0, 1.0, 0.14), (1.0, 0.07), 0, (4.10, -0.70)),
            "c": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (4.31, -0.365)),
            "d": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (9.31, -0.365)),
        },
        [_net_a("a1", "a2"), _net_b_on_metal3()],
    )
    assert not result["unrouted_nets"]
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"] and statuses["B"]["routed"]
    assert not extracted["merged_net_labels"]


def test_contact_check_reads_each_bystander_block_layer_once_per_request(
    tmp_path, monkeypatch
):
    """More nets mean more ``_leg_conflict`` calls, never more GDS reads of a
    block hosting no pin of any net.

    The contact check consults every block hosting no pin of the net being
    routed, for each pad of each candidate leg. It must go through the
    request's cached ``_own_block_layer_geometry`` so a bystander's drawn
    geometry on a layer is read once per ``(layer, scale)`` -- not once per
    pad, leg or net (issue #7325). Pin-hosting blocks are left out of the
    assertion: two older, separate readers also consult those.
    """
    reads: Counter = Counter()
    real = gen_compose.read_block_layer_geometry

    def counting(block_id, block, offset, layer, dbu=None):
        reads[(block_id, tuple(layer), dbu)] += 1
        return real(block_id, block, offset, layer, dbu)

    monkeypatch.setattr(gen_compose, "read_block_layer_geometry", counting)
    specs = {
        "a1": (MET1, (0, 0, 1.0, 0.14), (1.0, 0.07), 0, (-1.0, -0.07)),
        "a2": (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (4.0, -0.07)),
        "c": (LI1, (0, 0, 1.0, 0.17), (0.0, 0.085), 0, (4.31, -0.5)),
        "d": (LI1, (0, 0, 1.0, 0.17), (0.0, 0.085), 0, (9.31, -0.5)),
    }
    connectivity = [_net_a("a1", "a2"), _net_b_on_metal3()]
    for k in range(3):  # three more routed nets, each a fresh set of legs
        row = 10.0 * (k + 1)
        specs[f"p{k}a"] = (MET1, (0, 0, 1.0, 0.14), (1.0, 0.07), 0, (-1.0, row))
        specs[f"p{k}b"] = (MET1, (0, 0, 1.0, 0.14), (0.0, 0.07), 180, (4.0, row))
        connectivity.append(_net_a(f"p{k}a", f"p{k}b") | {"net": f"P{k}"})
    for i in range(6):  # bystanders: hosting no pin of any net
        specs[f"z{i}"] = (
            MET1,
            (0, 0, 1.0, 0.14),
            (0.0, 0.07),
            180,
            (20.0 + 3 * i, 30.0),
        )

    result, extracted = _compose_cell_strips(tmp_path, specs, connectivity)

    assert not result["unrouted_nets"]
    assert not extracted["merged_net_labels"]
    bystander_reads = {key: n for key, n in reads.items() if key[0].startswith("z")}
    assert bystander_reads, "the check never consulted a bystander block"
    assert {key: n for key, n in bystander_reads.items() if n > 1} == {}


@pytest.mark.parametrize("y,conflict", [(-0.365, True), (-0.5, False)])
@pytest.mark.parametrize("foreign_first", [True, False])
def test_pad_near_another_nets_port_on_its_endpoint_block(
    tmp_path, y, conflict, foreign_first
):
    # c.P is the LI endpoint of B. Independent c.Q anchors a longer M1 strip
    # on A. The via ladder at c.P just touches the far part of c.Q's strip.
    a = _net_a("a1", "c")
    a["pins"][1]["port"] = "Q"
    b = _net_b_on_metal3()
    m1_stub = ("Q", MET1, (-0.31, -0.07 - y, 0.69, 0.07 - y), (-0.31, -y), 180)
    result, extracted = _compose_cell_strips(
        tmp_path,
        {
            "a1": (MET1, (0, 0, 1, 0.14), (1, 0.07), 0, (-1, -0.07)),
            "c": (LI1, (0, 0, 1, 0.17), (0, 0.085), 0, (4.31, y)),
            "d": (LI1, (0, 0, 1, 0.17), (0, 0.085), 0, (9.31, y)),
        },
        [a, b] if foreign_first else [b, a],
        extra_strips={"c": [m1_stub]},
    )
    net_b = next(net for net in result["nets"] if net["net"] == "B")
    assert net_b["routed"] is not conflict
    if foreign_first:
        assert result["unrouted_nets"] == (["B"] if conflict else [])
    assert not extracted["merged_net_labels"]
    if conflict:
        reason = net_b["legs"][0]["reason"]
        assert "c.Q" in reason
        assert _climbable(reason)


LI1_PIN, MET1_PIN, MCON, MET3 = (67, 5), (68, 5), (67, 44), (70, 20)


def _labelled_request(
    tmp_path,
    *,
    b_box=(0, 0.9, 4.0, 1.04),
    extra=(),
    b_label=True,
    a_access=None,
    u1_dbu=0.001,
    u2_dbu=0.001,
    u1_orientation="none",
    u1_at=(0, 0),
):
    """Issue #8716's two-cell library, composed with an empty sky130A root.

    ``u1`` holds the li1-only strip ``A`` under an unrelated met1 strip ``B``
    with no cut between them, so they are two nets; ``u2`` holds li1 strip
    ``Y``. ``B`` is requested from labels and routed nowhere, so no
    connectivity entry declares it. ``A``'s label sits under ``B``'s strip,
    where the default ladder drops a met1 pad. ``b_box`` moves ``B``
    (its label follows), ``extra`` adds shapes to ``u1``, ``b_label=False`
    leaves the strip unlabelled and ``a_access`` opts ``A`` into the landing
    search; ``u1_dbu``, ``u1_orientation`` and ``u1_at`` place ``u1`` on
    another grid, mirrored, and off the origin. Only ``u1.A`` routes, to
    ``u2.Y`` on metal4.
    """
    labels = [(LI1_PIN, "A", 1.0, 0.97)]
    shapes = [(LI1, (0, 0, 2.0, 2.0)), (MET1, b_box), *extra]
    if b_label:
        labels.append(
            (MET1_PIN, "B", (b_box[0] + b_box[2]) / 2, (b_box[1] + b_box[3]) / 2)
        )

    def stream(name, dbu, cell_shapes, cell_labels):
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell(name)
        for layer, (x0, y0, x1, y1) in cell_shapes:
            top.shapes(layout.layer(*layer)).insert(kdb.DBox(x0, y0, x1, y1))
        for layer, text, x, y in cell_labels:
            top.shapes(layout.layer(*layer)).insert(kdb.DText(text, x, y))
        path = str(tmp_path / f"{name}.gds")
        layout.write(path)
        return path

    u1 = stream("u1", u1_dbu, shapes, labels)
    u2 = stream("u2", u2_dbu, [(LI1, (0, 0, 2.0, 2.0))], [(LI1_PIN, "Y", 1.0, 0.5)])
    (tmp_path / "pdk" / "sky130A" / "libs.tech").mkdir(parents=True)
    names = ["A", "B"] if b_label else ["A"]
    if a_access is not None:
        names = [{"name": "A", "access": a_access}, *names[1:]]
    pin_layers = [{"layer": 67, "datatype": 5}]
    output = str(tmp_path / "top.gds")
    return {
        "pdk": {"variant": "sky130A", "root": str(tmp_path / "pdk")},
        "blocks": [
            {
                "id": "u1",
                "orientation": u1_orientation,
                "cell": {
                    "gds_path": u1,
                    "cell_name": "u1",
                    "ports_from_labels": {
                        "layers": pin_layers + [{"layer": 68, "datatype": 5}],
                        "names": names,
                    },
                },
            },
            {
                "id": "u2",
                "cell": {
                    "gds_path": u2,
                    "cell_name": "u2",
                    "ports_from_labels": {"layers": pin_layers, "names": ["Y"]},
                },
            },
        ],
        "placement": {
            "strategy": "explicit",
            "order": ["u1", "u2"],
            "target_bbox_um": {
                "u1": {"x": u1_at[0], "y": u1_at[1]},
                "u2": {"x": 10, "y": 0},
            },
        },
        "connectivity": [
            {
                "net": "A",
                "pins": [
                    {"block": "u1", "port": "A"},
                    {"block": "u2", "port": "Y"},
                ],
            }
        ],
        "routing": {"layer_role": "metal4", "width_um": 0.3},
        "options": {"cell_name": "top", "output": output},
    }


def _run_labelled(tmp_path, request):
    result = compose(request, request_dir=str(tmp_path))
    return result, run_extract(request["options"]["output"], "sky130", top="top")


def _compose_labelled(tmp_path, **kwargs):
    return _run_labelled(tmp_path, _labelled_request(tmp_path, **kwargs))


def _routed_labels(extracted):
    """Every label extraction put on a net that carries more than one."""
    return {
        label for merged in extracted["merged_net_labels"] for label in merged["labels"]
    }


def _refusal(result):
    """The one leg reason ``A`` was refused with, asserted unrouted."""
    statuses = {net["net"]: net for net in result["nets"]}
    assert not statuses["A"]["routed"]
    assert result["unrouted_nets"] == ["A"]
    reason = statuses["A"]["legs"][0]["reason"]
    assert any(reason in note for note in result["drc_hints"]["notes"])
    return reason


# The pad spans x 0.79..1.21, y 0.76..1.18: the first strip overlaps it, the
# second shares only its top edge.
@pytest.mark.parametrize(
    "b_box", [(0, 0.9, 4.0, 1.04), (0, 1.18, 4.0, 1.32)], ids=["overlap", "edge"]
)
def test_intermediate_pad_merging_with_a_label_only_net_on_its_endpoint_block(
    tmp_path, b_box
):
    result, extracted = _compose_labelled(tmp_path, b_box=b_box)
    reason = _refusal(result)
    assert "touches foreign port 'u1.B'" in reason
    assert "layer (68, 20)" in reason
    assert not _routed_labels(extracted) & {"B"}


@pytest.mark.parametrize(
    "place",
    [{"u1_at": (3, -2)}, {"u1_orientation": "mirror_x"}],
    ids=["offset", "mirror"],
)
def test_label_only_net_contact_follows_the_placed_block_frame(tmp_path, place):
    result, extracted = _compose_labelled(tmp_path, **place)
    assert "touches foreign port 'u1.B'" in _refusal(result)
    assert not _routed_labels(extracted) & {"B"}


def test_label_only_net_contact_follows_a_rescaled_block_frame(tmp_path):
    # u2's 0.0005 um grid is the writer's; u1 is rescaled onto it from 0.001,
    # and its foreign metal must follow the same rescaling.
    result, extracted = _compose_labelled(tmp_path, u2_dbu=0.0005)
    assert "touches foreign port 'u1.B'" in _refusal(result)
    assert not _routed_labels(extracted) & {"B"}


def test_route_layer_pad_merging_with_unlabelled_metal_on_its_endpoint_block(tmp_path):
    # No label names the met3 stub west of the landing, so the reason names
    # the block's metal alone.
    result, extracted = _compose_labelled(
        tmp_path, b_box=(0, 1.5, 4.0, 1.64), extra=[(MET3, (0.3, 0.7, 0.8, 1.2))]
    )
    reason = _refusal(result)
    assert "touches foreign metal on endpoint block 'u1'" in reason
    assert "layer (70, 20)" in reason
    assert not _routed_labels(extracted)


def test_intermediate_pad_clear_of_a_label_only_net_still_routes(tmp_path):
    result, extracted = _compose_labelled(tmp_path, b_box=(0, 1.5, 4.0, 1.64))
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"]
    assert not result["unrouted_nets"]
    assert _routed_labels(extracted) == {"A", "Y"}


def test_intermediate_pad_merging_with_metal_already_on_its_own_net_still_routes(
    tmp_path,
):
    # The same strip, tied to A by a pre-existing cut, is A's own metal. One
    # label names that net, so the intended alias cannot read as a new short.
    result, extracted = _compose_labelled(
        tmp_path, extra=[(MCON, (1.5, 0.92, 1.67, 1.02))], b_label=False
    )
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"]
    assert not result["unrouted_nets"]
    assert _routed_labels(extracted) == {"A", "Y"}


def test_explicit_access_search_keeps_a_label_only_net_separate(tmp_path):
    result, extracted = _compose_labelled(tmp_path, a_access={"up_to": "metal4"})
    statuses = {net["net"]: net for net in result["nets"]}
    assert statuses["A"]["routed"]
    assert not result["unrouted_nets"]
    assert _routed_labels(extracted) == {"A", "Y"}
