"""``klt gen res_array`` caps every sky130 poly end contact with ``npc``
(issue #11397).

sky130's ``licon.15`` asks ``npc`` 0.1 um around every ``licon`` on ``poly``.
Before this issue only the precision flavours carried ``npc`` -- a whole-unit
box the open_pdks Magic tech needs (issue #3077) -- so the plain
``res_generic_po`` flavour's end contacts were reported by the curated
``licon.enclosed.npc.1``. Every flavour's cuts are now capped by the same
``_draw_npc_over_poly_contacts`` pass ``mos_array``/``diff_pair`` use, and
the strict "DRC clean" bar is kept: no assertion here tolerates the rule.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from klayout_tools.gen_npc import _PDK_NPC_MARGIN_UM, npc_layer_params

pytestmark = pytest.mark.usefixtures("pdk_isolation")

LICON, POLY, NPC = (66, 44), (66, 20), (95, 20)
NPC_RULE = "licon.enclosed.npc.1"  # licon.15
NPC_WIDTH_RULE, NPC_SPACE_RULE = "npc.width.1", "npc.space.1"  # npc.1 / npc.2

#: Straight, folded (``rows``), series-jumpered and serpentine bodies -- the
#: shapes PR #11393's review saw the rule fail on for the plain flavour.
SHAPES = [
    ("plain", {}),
    ("folded", {"rows": 2, "num": 6}),
    ("series", {"series": True}),
    ("serpentine", {"runs": 4, "length_um": 12.0}),
]
FLAVORS = ["generic", "high", "xhigh"]


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    make_install(root, "gf180mcuD", assets=())
    return root


def _generate(tmp_path, pdk_root, name, params, variant="sky130A"):
    output = tmp_path / f"{name}.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(pdk_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    return output


def _regions(path):
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    regions = {
        (info.layer, info.datatype): kdb.Region(
            top.begin_shapes_rec(layout.layer(info))
        ).merged()
        for info in layout.layer_infos()
    }
    return layout.dbu, regions


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize(("shape", "shape_params"), SHAPES)
def test_every_sky130_end_contact_is_capped_with_npc(
    tmp_path, pdk_root, flavor, shape, shape_params
):
    """Each licon on the poly body is enclosed by ``npc`` by at least the
    ``licon.15`` margin, ``npc.1``/``npc.2`` are met, and the deck says so."""
    output = _generate(
        tmp_path, pdk_root, f"{flavor}_{shape}", {"flavor": flavor, **shape_params}
    )
    dbu, regions = _regions(output)
    poly_licons = regions[LICON].inside(regions[POLY])
    assert poly_licons.count() >= 2  # a body has two contacted heads at least
    assert poly_licons.count() == regions[LICON].count()  # every cut is on poly

    caps = poly_licons.sized(round(_PDK_NPC_MARGIN_UM["sky130"] / dbu))
    assert caps.inside(regions[NPC]).count() == caps.count()

    report = run_drc(str(output), "sky130")
    assert report["status"] == "clean", report["violations"]
    checked = set(report["coverage"]["rules_checked"])
    assert {NPC_RULE, NPC_WIDTH_RULE, NPC_SPACE_RULE} <= checked


@pytest.mark.parametrize(("shape", "shape_params"), SHAPES)
def test_generic_npc_layer_is_exactly_the_licon_caps(
    tmp_path, pdk_root, shape, shape_params
):
    output = _generate(
        tmp_path,
        pdk_root,
        f"generic_caps_{shape}",
        {"flavor": "generic", **shape_params},
    )
    dbu, regions = _regions(output)
    caps = (
        regions[LICON]
        .inside(regions[POLY])
        .sized(round(_PDK_NPC_MARGIN_UM["sky130"] / dbu))
    )

    assert (regions[NPC] ^ caps).is_empty()  # Region == is not geometric
    assert regions[NPC].width_check(270).is_empty()  # npc.1
    assert regions[NPC].space_check(270).is_empty()  # npc.2 (merged, so none)


def test_a_cap_is_merged_into_a_precision_flavours_whole_unit_box(tmp_path, pdk_root):
    """``high``/``xhigh`` keep the #3077 box around body and heads: the caps
    lie inside it, so their ``npc`` stays that one merged whole-unit polygon."""
    for flavor in ("high", "xhigh"):
        output = _generate(tmp_path, pdk_root, f"box_{flavor}", {"flavor": flavor})
        dbu, regions = _regions(output)
        caps = (
            regions[LICON]
            .inside(regions[POLY])
            .sized(round(_PDK_NPC_MARGIN_UM["sky130"] / dbu))
        )
        # The box encloses the unit's bounding poly (heads included) by 0.095um.
        assert caps.inside(regions[NPC]).count() == caps.count()
        assert regions[NPC].count() == 1 and regions[POLY].count() > 1


def test_other_families_and_metal_resistors_draw_no_npc(tmp_path, pdk_root):
    """``npc`` is sky130's: gf180mcu resolves none, and a sky130 ``metal_level``
    resistor's "contact" is a via on metal, not a poly licon."""
    assert npc_layer_params("sky130")["npc_present"] is True
    assert npc_layer_params("gf180mcu") == {
        "npc_layer": kdb.LayerInfo(0, 0),
        "npc_present": False,
        "npc_margin_um": 0.0,
        "npc_min_space_um": 0.0,
    }

    for name, variant, params in [
        ("gf", "gf180mcuD", {}),
        ("metal", "sky130A", {"metal_level": 1}),
    ]:
        output = _generate(tmp_path, pdk_root, name, params, variant=variant)
        _, regions = _regions(output)
        assert NPC not in regions
