"""``klt gen bjt_array`` on sg13g2: PDK ``npn13G2*`` HBT cells (issue #4850)."""

from __future__ import annotations

import json
from functools import partial

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.stream_reader_warnings import OFF_GRID_AREF_WARNING, write_warning_stream
from klayout_tools.cli import main
from klayout_tools.gen import GenError, generate

_SG13G2_VARIANT = "ihp-sg13g2"


pytestmark = pytest.mark.usefixtures("pdk_isolation")


_make_install = partial(make_install, assets=())


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


@pytest.fixture()
def sg13g2_pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, _SG13G2_VARIANT)
    return root


def _write_hbt_stand_in(install_root, cells=("npn13G2", "npn13G2L", "npn13G2V")):
    """Fabricate a tiny `sg13g2_pr.gds` holding stand-in HBT cells (CI never
    has the real PDK)."""
    import klayout.db as kdb

    gds_dir = install_root / _SG13G2_VARIANT / "libs.ref" / "sg13g2_pr" / "gds"
    gds_dir.mkdir(parents=True)
    lay = kdb.Layout()
    lay.dbu = 0.001
    m1 = lay.layer(8, 0)
    txt = lay.layer(63, 0)
    for name in cells:
        c = lay.create_cell(name)
        c.shapes(m1).insert(kdb.Box(-500, -500, 500, 500))
        c.shapes(txt).insert(kdb.Text("E", 0, 0))
        c.shapes(txt).insert(kdb.Text("B", 0, -300))
        c.shapes(txt).insert(kdb.Text("C", 0, 300))
    path = gds_dir / "sg13g2_pr.gds"
    lay.write(str(path))
    return path


@pytest.mark.parametrize(
    ("flavor", "cell"),
    [("npn13G2", "npn13G2"), ("npn13G2l", "npn13G2L"), ("npn13G2v", "npn13G2V")],
)
def test_sg13g2_bjt_array_instantiates_pdk_hbt_cell(
    flavor, cell, tmp_path, sg13g2_pdk_root
):
    """Issue #4850: `bjt_array` on sg13g2 places the PDK's own HBT cell on a
    rows x cols grid and reports flavor / count / source cell + GDS path."""
    import klayout.db as kdb

    src = _write_hbt_stand_in(sg13g2_pdk_root)
    output = tmp_path / "hbt.gds"
    report = generate(
        {
            "generator": "bjt_array",
            "pdk": {"variant": _SG13G2_VARIANT, "root": str(sg13g2_pdk_root)},
            "params": {"flavor": flavor, "rows": 2, "cols": 3},
            "options": {"output": str(output)},
        }
    )
    assert report["hbt"] == {
        "flavor": flavor,
        "cell": cell,
        "source_gds": str(src),
        "count": 6,
    }
    assert report["device_count"] == 6
    assert {p["name"] for p in report["ports"]} >= {"Q1_E", "Q6_B", "Q3_C"}
    lay = kdb.Layout()
    lay.read(str(output))
    top = lay.top_cell()
    assert sum(1 for _ in top.each_inst()) == 6
    # Issue #5808: the reported scheme matches the produced hierarchy -- the
    # sub-cell keeps the PDK cell's own name (no `__core` suffix).
    assert report["subcell_naming_scheme"] == "pdk-cell-v1"
    assert {top.layout().cell(i.cell_index).name for i in top.each_inst()} == {cell}
    m1 = lay.find_layer(8, 0)
    assert kdb.Region(top.begin_shapes_rec(m1)).count() == 6
    # Instances are disjoint (pitch = bbox + gap).
    assert kdb.Region(top.begin_shapes_rec(m1)).merged().count() == 6


def test_sg13g2_bjt_array_default_flavor_is_npn13g2(tmp_path, sg13g2_pdk_root):
    _write_hbt_stand_in(sg13g2_pdk_root)
    report = generate(
        {
            "generator": "bjt_array",
            "pdk": {"variant": _SG13G2_VARIANT, "root": str(sg13g2_pdk_root)},
            "options": {"output": str(tmp_path / "out.gds")},
        }
    )
    assert report["hbt"]["cell"] == "npn13G2"
    assert report["hbt"]["count"] == 9


def test_sg13g2_bjt_array_reader_warnings_stay_off_stdout(
    tmp_path, sg13g2_pdk_root, capfd
):
    """The PDK library read warns on stderr only (issue #9539): a library the
    GDS reader warns about used to put its ``Warning:`` lines on stdout, ahead
    of the ``--format json`` envelope."""
    gds_dir = sg13g2_pdk_root / _SG13G2_VARIANT / "libs.ref" / "sg13g2_pr" / "gds"
    gds_dir.mkdir(parents=True)
    write_warning_stream(gds_dir / "sg13g2_pr.gds", child="npn13G2")

    code = main(
        [
            "gen",
            "bjt_array",
            "--pdk",
            _SG13G2_VARIANT,
            "--pdk-root",
            str(sg13g2_pdk_root),
            "--params",
            json.dumps({"rows": 1, "cols": 2}),
            "-o",
            str(tmp_path / "out.gds"),
            "--format",
            "json",
        ]
    )
    captured = capfd.readouterr()
    assert code == 0, captured.err
    assert json.loads(captured.out)["hbt"] == {
        "flavor": "npn13G2",
        "cell": "npn13G2",
        "source_gds": str(gds_dir / "sg13g2_pr.gds"),
        "count": 2,
    }
    assert OFF_GRID_AREF_WARNING in captured.err
    assert "Warning:" not in captured.out


def test_sg13g2_bjt_array_missing_gds_is_actionable(tmp_path, sg13g2_pdk_root):
    with pytest.raises(GenError, match="PDK HBT library not found"):
        generate(
            {
                "generator": "bjt_array",
                "pdk": {"variant": _SG13G2_VARIANT, "root": str(sg13g2_pdk_root)},
                "options": {"output": str(tmp_path / "out.gds")},
            }
        )
    assert not (tmp_path / "out.gds").exists()


def test_sg13g2_bjt_array_missing_cell_is_actionable(tmp_path, sg13g2_pdk_root):
    _write_hbt_stand_in(sg13g2_pdk_root, cells=("npn13G2",))
    with pytest.raises(GenError, match=r"npn13G2L.*absent"):
        generate(
            {
                "generator": "bjt_array",
                "pdk": {"variant": _SG13G2_VARIANT, "root": str(sg13g2_pdk_root)},
                "params": {"flavor": "npn13G2l"},
                "options": {"output": str(tmp_path / "out.gds")},
            }
        )


def test_sg13g2_bjt_array_unknown_flavor_rejected(tmp_path, sg13g2_pdk_root):
    _write_hbt_stand_in(sg13g2_pdk_root)
    with pytest.raises(GenError, match="params.flavor must be one of"):
        generate(
            {
                "generator": "bjt_array",
                "pdk": {"variant": _SG13G2_VARIANT, "root": str(sg13g2_pdk_root)},
                "params": {"flavor": "npn99"},
                "options": {"output": str(tmp_path / "out.gds")},
            }
        )


def test_bjt_array_flavor_rejected_on_other_families(tmp_path, pdk_root):
    with pytest.raises(GenError, match="only supported on PDK family 'sg13g2'"):
        generate(
            {
                "generator": "bjt_array",
                "pdk": {"variant": "sky130A", "root": str(pdk_root)},
                "params": {"flavor": "npn13G2"},
                "options": {"output": str(tmp_path / "out.gds")},
            }
        )
