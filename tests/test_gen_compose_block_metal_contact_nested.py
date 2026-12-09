"""Block-interior net-contact backstop on a *real* nested composition (#9620).

``test_gen_compose_block_metal_contact.py`` draws its nested block by hand to
control every shape. These tests use no hand-drawn geometry or hand-written
report: the child is a real ``klt gen-compose`` response built from real ``klt
gen`` ``resistor_strip`` blocks, placed as a block by a real parent
``compose()``, so the attribution rests on the ``ports[]`` a real response
reports (``promote_composed_ports``) and not on a fixture written to agree with
the check. ``klt extract`` confirms the short on the written stream.

The last tests cover what no port reports (#9628): an internal net the child
drew but never promoted, named only by the text label ``klt extract`` reads.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.extract import run_extract
from klayout_tools.gen_compose import compose
from test_gen_compose import _gen_block
from test_gen_compose import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")


LI1 = (67, 20)


def _real_child(tmp_path, pdk_root):
    """A real ``klt gen-compose`` response -- ``rw | r1 | r2`` -- as a block.

    Its promoted ports are ``W`` (``rw``'s west pad, the child's west edge),
    ``IN`` (``r1``'s west pad, so ``rw``'s metal lies between ``IN`` and the
    edge ``IN`` faces) and ``OUT`` (``r2``'s east pad, on the east edge).
    """
    blocks = {
        name: _gen_block(tmp_path, pdk_root, "resistor_strip", name)
        for name in ("rw", "r1", "r2")
    }
    return compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [{"id": n, "generator_report": r} for n, r in blocks.items()],
            "placement": {"strategy": "row", "order": list(blocks), "spacing_um": 2.0},
            "connectivity": [
                {
                    "net": "MID",
                    "pins": [
                        {"block": "r1", "port": "P2"},
                        {"block": "r2", "port": "P1"},
                    ],
                }
            ],
            "routing": {"layer_role": "metal", "width_um": 0.17},
            "pins": [
                {"net": "IN", "block": "r1", "port": "P1"},
                {"net": "W", "block": "rw", "port": "P1"},
                {"net": "OUT", "block": "r2", "port": "P2"},
            ],
            "options": {"cell_name": "child", "output": str(tmp_path / "child.gds")},
        }
    )


def _compose_parent(tmp_path, pdk_root, child, order, pins):
    """``child`` as block ``sub`` beside a fresh ``resistor_strip`` ``s``."""
    strip = _gen_block(tmp_path, pdk_root, "resistor_strip", "s")
    output = tmp_path / "parent.gds"
    report = compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [
                {"id": "s", "generator_report": strip},
                {"id": "sub", "generator_report": child},
            ],
            "placement": {"strategy": "row", "order": order, "spacing_um": 6.0},
            "connectivity": [{"net": "CHAIN", "pins": pins}],
            "routing": {"layer_role": "metal", "width_um": 0.17},
            "options": {"cell_name": "parent", "output": str(output)},
        }
    )
    return report, run_extract(str(output), "sky130", top="parent")


def test_a_real_nested_responses_promoted_ports_lie_on_their_own_metal(
    tmp_path, pdk_root
):
    # The premise the attribution rests on, checked on real output rather than
    # on a hand-written report: every promoted port sits on drawn metal of the
    # layer it reports.
    child = _real_child(tmp_path, pdk_root)
    layout = kdb.Layout()
    layout.read(child["gds_path"])
    metal = kdb.Region(layout.top_cell().begin_shapes_rec(layout.find_layer(*LI1)))
    metal.merge()
    assert {p["name"] for p in child["ports"]} == {"IN", "W", "OUT"}

    for port in child["ports"]:
        assert (port["layer"]["layer"], port["layer"]["datatype"]) == LI1
        x, y = round(port["x_um"] / 0.001), round(port["y_um"] / 0.001)
        probe = kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))
        assert not metal.interacting(probe).is_empty(), port["name"]


def test_a_real_nested_composition_routed_across_another_pins_metal_warns(
    tmp_path, pdk_root
):
    # `IN` faces west and `rw`'s pad sits between it and the child's west edge,
    # so a leg from the strip west of the child runs straight over `W`'s metal:
    # the issue's mechanism with no hand-drawn geometry anywhere.
    child = _real_child(tmp_path, pdk_root)

    report, extracted = _compose_parent(
        tmp_path,
        pdk_root,
        child,
        ["s", "sub"],
        [{"block": "s", "port": "P2"}, {"block": "sub", "port": "IN"}],
    )

    assert [net["routed"] for net in report["nets"]] == [True]
    assert report["unrouted_nets"] == []
    # The short is real: the route's label, `IN`'s and `W`'s share one node.
    (merged,) = extracted["merged_net_labels"]
    assert {"CHAIN", "IN", "W"} <= set(merged["labels"])

    (warning,) = report["warnings"]
    assert "net 'CHAIN'" in warning and "net 'W'" in warning
    assert "block 'sub'" in warning and "port 'W'" in warning
    assert "'IN'" in warning and "67/20" in warning


def test_a_real_nested_composition_routed_to_a_clear_pin_raises_nothing(
    tmp_path, pdk_root
):
    # Negative control on the same real response: `OUT` faces east on the
    # child's east edge, and a leg from the east crosses none of its metal.
    child = _real_child(tmp_path, pdk_root)

    report, extracted = _compose_parent(
        tmp_path,
        pdk_root,
        child,
        ["sub", "s"],
        [{"block": "sub", "port": "OUT"}, {"block": "s", "port": "P1"}],
    )

    assert [net["routed"] for net in report["nets"]] == [True]
    assert report["warnings"] == []
    assert all("W" not in m["labels"] for m in extracted["merged_net_labels"])


#: ``ra | rb | rc`` with ``MID`` joining ``rb`` to ``rc``, never promoted.
MID = {
    "net": "MID",
    "pins": [{"block": "rb", "port": "P2"}, {"block": "rc", "port": "P1"}],
}


def _label_only_child(tmp_path, pdk_root, connectivity):
    """A real ``klt gen-compose`` response whose only pin is ``IN``, facing east.

    ``IN`` is ``ra``'s east pad, so a leg arriving from the east crosses ``rb``
    and ``rc`` on the way: whatever those two draw is between the pin and the
    edge it faces, and none of it is a promoted port.
    """
    blocks = {
        name: _gen_block(tmp_path, pdk_root, "resistor_strip", name)
        for name in ("ra", "rb", "rc")
    }
    return compose(
        {
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "blocks": [{"id": n, "generator_report": r} for n, r in blocks.items()],
            "placement": {"strategy": "row", "order": list(blocks), "spacing_um": 2.0},
            "connectivity": connectivity,
            "routing": {"layer_role": "metal", "width_um": 0.17},
            "pins": [{"net": "IN", "block": "ra", "port": "P2"}],
            "options": {"cell_name": "child", "output": str(tmp_path / "child.gds")},
        }
    )


def _route_into_label_only_child(tmp_path, pdk_root, connectivity):
    child = _label_only_child(tmp_path, pdk_root, connectivity)
    assert [port["name"] for port in child["ports"]] == ["IN"]
    report, extracted = _compose_parent(
        tmp_path,
        pdk_root,
        child,
        ["sub", "s"],
        [{"block": "sub", "port": "IN"}, {"block": "s", "port": "P1"}],
    )
    assert [net["routed"] for net in report["nets"]] == [True]
    assert report["unrouted_nets"] == []
    return report, extracted


def test_a_leg_across_a_nested_compositions_unpromoted_net_warns_by_its_label(
    tmp_path, pdk_root
):
    report, extracted = _route_into_label_only_child(tmp_path, pdk_root, [MID])

    # The short is real: the leg, the pin and the child's internal `MID` share
    # one node, and `MID` is in no `ports[]` of the block.
    (merged,) = extracted["merged_net_labels"]
    assert {"CHAIN", "IN", "MID"} <= set(merged["labels"])

    (warning,) = report["warnings"]
    assert "net 'CHAIN'" in warning and "carries net 'MID'" in warning
    assert "block 'sub'" in warning and "67/20" in warning
    assert "text label" in warning and "port 'MID'" not in warning
    assert "pin 'IN'" in warning


def test_a_leg_across_a_nested_compositions_unlabelled_metal_raises_nothing(
    tmp_path, pdk_root
):
    # Negative control, same child and same leg with no internal net drawn:
    # `rb` and `rc` are still between `IN` and the east edge, but their pads
    # carry no label, so there is no net to attribute them to.
    report, extracted = _route_into_label_only_child(tmp_path, pdk_root, [])

    assert report["warnings"] == []
    assert all("MID" not in m["labels"] for m in extracted["merged_net_labels"])
