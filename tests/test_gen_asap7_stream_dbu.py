"""The asap7 entry of `_REQUIRED_STREAM_DBU_UM` (issue #12081) as `klt gen`
and `klt gen-compose` consume it -- the two other writers of the shared
family policy `klt place-and-route`'s merge uses.

Before the entry, both resolved an asap7 install with a readable tech LEF
at the LEF's own `DATABASE MICRONS 1000` (0.001), and the packaged FinFET
extraction deck refused that stream (`finfet_dbu_mismatch`) exactly as it
refused a default route stream. With the entry, `klt gen` writes at the
deck's 0.00025 and `klt gen-compose` refines every coarser block onto it.
"""

from functools import partial

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate
from klayout_tools.gen_compose import GenComposeError, compose

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_make_install = partial(make_install, assets=("libs_ref",))

_CELL_LIBRARY = "asap7sc7p5t_rvt"


def _asap7_install_with_lef_dbu(root, database_microns=1000):
    """An asap7A install whose tech LEF declares ``DATABASE MICRONS``:
    1000 is the pinned ``asap7_tech.lef``'s own value (0.001 um)."""
    variant_dir = _make_install(root, "asap7A")
    techlef_dir = variant_dir / "libs.ref" / _CELL_LIBRARY / "techlef"
    techlef_dir.mkdir(parents=True)
    (techlef_dir / f"{_CELL_LIBRARY}__nom.tlef").write_text(
        f"UNITS\n  DATABASE MICRONS {database_microns} ;\nEND UNITS\n",
        encoding="utf-8",
    )
    return variant_dir


def test_generate_writes_the_finfet_deck_grid_despite_the_tech_lef(tmp_path):
    """``klt gen asap7_finfet`` on an install whose tech LEF declares
    ``DATABASE MICRONS 1000`` writes at the deck's 0.00025, not the LEF's
    0.001, so the generator's own stream is one the packaged deck reads."""
    root = tmp_path / "install"
    _asap7_install_with_lef_dbu(root)
    output = tmp_path / "finfet.gds"

    info = pdk.find_pdk(variant="asap7A", root=str(root))
    assert pdk.resolve_pdk_dbu(info) == pytest.approx(0.001)

    report = generate(
        {
            "generator": "asap7_finfet",
            "pdk": {"variant": "asap7A", "root": str(root)},
            "params": {"nfin": 3, "nf": 1},
            "options": {"output": str(output)},
        }
    )

    assert report["dbu_um"] == pytest.approx(0.00025)
    layout = kdb.Layout()
    layout.read(str(output))
    assert layout.dbu == pytest.approx(0.00025)
    (device,) = run_extract(str(output), "asap7", output=str(tmp_path / "d.spice"))[
        "devices"
    ]
    assert device["class"] == "nmos_rvt"
    assert device["params"]["nfin"] == 3
    assert device["params"]["l_um"] == pytest.approx(0.020)


def test_compose_refines_a_lef_grid_block_onto_the_finfet_deck_grid(tmp_path):
    """``klt gen-compose`` targets the deck's 0.00025 for asap7: a block
    still at the tech LEF's 0.001 (what a `place-and-route` stream before
    #12081 was) is refined onto it with the usual warning, losslessly."""
    root = tmp_path / "install"
    _asap7_install_with_lef_dbu(root)
    output = tmp_path / "finfet.gds"
    finfet_report = generate(
        {
            "generator": "asap7_finfet",
            "pdk": {"variant": "asap7A", "root": str(root)},
            "params": {"nfin": 2, "nf": 1},
            "options": {"cell_name": "fin0", "output": str(output)},
        }
    )

    block = kdb.Layout()
    block.dbu = 0.001
    block.create_cell("macro_top").shapes(block.layer(67, 20)).insert(
        kdb.Box(0, 0, 5000, 5000)
    )
    macro_gds = str(tmp_path / "macro.gds")
    block.write(macro_gds)
    composed = tmp_path / "composed.gds"

    report = compose(
        {
            "pdk": {"variant": "asap7A", "root": str(root)},
            "blocks": [
                {"id": "fin", "generator_report": finfet_report},
                {
                    "id": "macro",
                    "cell": {"gds_path": macro_gds, "cell_name": "macro_top"},
                },
            ],
            "placement": {
                "strategy": "row",
                "order": ["fin", "macro"],
                "spacing_um": 1.0,
            },
            "options": {"cell_name": "composed_0", "output": str(composed)},
        }
    )

    assert report["dbu_um"] == pytest.approx(0.00025)
    rescaled = [w for w in report["warnings"] if "rescaled" in w]
    assert len(rescaled) == 1, report["warnings"]
    assert "block 'macro'" in rescaled[0] and "ratio 4" in rescaled[0], rescaled[0]
    composed_layout = kdb.Layout()
    composed_layout.read(str(composed))
    assert composed_layout.dbu == pytest.approx(0.00025)
    # 5 um square, now in 0.25 nm units.
    box = kdb.Region(
        composed_layout.cell("macro__macro_top").begin_shapes_rec(
            composed_layout.find_layer(67, 20)
        )
    ).bbox()
    assert box == kdb.Box(0, 0, 20000, 20000)


def test_compose_refuses_a_refinement_that_would_wrap_a_coordinate(tmp_path):
    """A lone 10 um block on the 0.001 grid still enters the x4 refinement for
    asap7. Its far-off child coordinates would not fit once scaled, although
    the opposite displacement keeps the block itself near the origin."""
    root = tmp_path / "install"
    _asap7_install_with_lef_dbu(root)
    block = kdb.Layout()
    block.dbu = 0.001
    top = block.create_cell("macro_top")
    child = block.create_cell("far_child")
    child.shapes(block.layer(67, 20)).insert(
        kdb.Box(600_000_000, 0, 600_010_000, 10_000)
    )
    offset = kdb.Trans(kdb.Vector(-600_000_000, 0))
    top.insert(kdb.CellInstArray(child.cell_index(), offset))
    macro_gds = str(tmp_path / "macro.gds")
    block.write(macro_gds)
    composed = tmp_path / "composed.gds"

    with pytest.raises(GenComposeError) as excinfo:
        compose(
            {
                "pdk": {"variant": "asap7A", "root": str(root)},
                "blocks": [
                    {
                        "id": "macro",
                        "cell": {"gds_path": macro_gds, "cell_name": "macro_top"},
                    }
                ],
                "placement": {"strategy": "row", "order": ["macro"]},
                "options": {"cell_name": "composed_0", "output": str(composed)},
            }
        )

    message = str(excinfo.value)
    assert "block 'macro'" in message and macro_gds in message, message
    assert "signed 32-bit limit" in message, message
    assert not composed.exists()


def _compose_lone_block(tmp_path, child_shape, offset_x: int) -> str:
    """Compose one asap7 block whose 0.001 grid child is placed ``offset_x``
    dbu along x; return the composed stream's path."""
    root = tmp_path / "install"
    _asap7_install_with_lef_dbu(root)
    block = kdb.Layout()
    block.dbu = 0.001
    top = block.create_cell("macro_top")
    child = block.create_cell("far_child")
    child.shapes(block.layer(67, 20)).insert(child_shape)
    offset = kdb.Trans(kdb.Vector(offset_x, 0))
    top.insert(kdb.CellInstArray(child.cell_index(), offset))
    macro_gds = str(tmp_path / "macro.gds")
    block.write(macro_gds)
    composed = str(tmp_path / "composed.gds")
    compose(
        {
            "pdk": {"variant": "asap7A", "root": str(root)},
            "blocks": [
                {
                    "id": "macro",
                    "cell": {"gds_path": macro_gds, "cell_name": "macro_top"},
                }
            ],
            "placement": {"strategy": "row", "order": ["macro"]},
            "options": {"cell_name": "composed_0", "output": composed},
        }
    )
    return composed


def test_compose_refines_a_child_at_the_most_negative_coordinate(tmp_path):
    """The child's left edge scales to exactly -2**31, which fits."""
    composed = _compose_lone_block(
        tmp_path, kdb.Box(-536_870_912, 0, -536_869_912, 1000), 536_868_912
    )

    layout = kdb.Layout()
    layout.read(composed)
    top = layout.cell("composed_0")
    assert top.bbox().width() * layout.dbu == pytest.approx(1.0)
    assert kdb.Region(top.begin_shapes_rec(layout.layer(67, 20))).area() == 4000**2


def test_compose_refuses_a_refinement_that_would_empty_a_polygon(tmp_path):
    """Each vertex fits once scaled, but the polygon's width does not."""
    shape = kdb.Polygon(
        [
            kdb.Point(-300_000_000, 0),
            kdb.Point(300_000_000, 20_000),
            kdb.Point(0, 100_000),
        ]
    )

    with pytest.raises(GenComposeError, match=r"spans 600000000 x 100000 dbu"):
        _compose_lone_block(tmp_path, shape, 0)

    assert not (tmp_path / "composed.gds").exists()
