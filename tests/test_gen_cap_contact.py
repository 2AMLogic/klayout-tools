"""sg13g2 ``cap_array``'s reference ``cmim`` top contact (issue #11782).

Everything goes through ``klt gen`` on a minimal PDK root (no vendor Python,
so no ``cni`` shim) and is read back from the written GDS. The curated deck has
no rule reading ``Vmim`` (129/0), so the cut geometry is measured directly.
"""

import json

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen_cap_unit import _cap_unit_layout, cap_top_contact_array
from test_gen import sg13g2_pdk_root as sg13g2_pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_MIM = (36, 0)
_VMIM = (129, 0)
_METAL5 = (67, 0)
_TOPMETAL1 = (126, 0)
_METAL5_LABEL = (67, 25)
_TOPMETAL1_LABEL = (126, 25)


def _generate(capsys, root, output, **params):
    argv = ["gen", "cap_array", "--pdk", "ihp-sg13g2", "--pdk-root", str(root)]
    argv += ["--params", json.dumps(params), "-o", str(output), "--format", "json"]
    assert main(argv) == 0
    return json.loads(capsys.readouterr().out)


def _read(path):
    """``(layout, {layer: merged Region})`` accessor over a written GDS."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()

    def region(layer):
        return kdb.Region(top.begin_shapes_rec(layout.layer(*layer))).merged()

    return layout, region


def _plates(region):
    return sorted((p.bbox() for p in region(_MIM).each()), key=lambda b: b.left)


def _cuts_in(region, plate):
    import klayout.db as kdb

    return [p.bbox() for p in (region(_VMIM) & kdb.Region(plate)).each()]


def _polygon_at(region_, port):
    """The one merged polygon under a reported port."""
    import klayout.db as kdb

    x, y = round(port["x_um"] * 1000), round(port["y_um"] * 1000)
    hits = region_.interacting(kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1)))
    assert hits.count() == 1, port
    return next(iter(hits.each()))


def _assert_drc_clean(path):
    report = run_drc(str(path), "sg13g2")
    assert report["status"] == "clean", report["violations"]


def _labelled_device_nets(path, ports, tmp_path):
    """Name each port's net with a label at the reported point, extract, and
    return the set of net pairs the ``cap_cmim`` devices connect."""
    import klayout.db as kdb

    layout, _ = _read(path)
    top = layout.top_cell()
    for port in ports:
        is_top = port["name"].endswith("_TOP")
        layer = _TOPMETAL1_LABEL if is_top else _METAL5_LABEL
        at = kdb.Trans(round(port["x_um"] * 1000), round(port["y_um"] * 1000))
        top.shapes(layout.layer(*layer)).insert(kdb.Text(port["name"], at))
    labelled = tmp_path / "labelled.gds"
    layout.write(str(labelled))
    report = run_extract(str(labelled), "sg13g2")
    assert report["device_counts"] == {"cap_cmim": len(ports) // 2}
    return {frozenset(d["nets"].values()) for d in report["devices"]}


def test_reference_plate_draws_the_pdk_contact_array(tmp_path, capsys, sg13g2_pdk_root):
    """Two 7 x 6um units: 5 x 4 cuts of 0.42um at 1.26um pitch, centred, under
    a 6.30 x 5.04um TopMetal1 cover that reaches its own escape pad."""
    import klayout.db as kdb

    assert not list(sg13g2_pdk_root.rglob("cni*"))
    output = tmp_path / "caps.gds"
    report = _generate(
        capsys, sg13g2_pdk_root, output, num=2, plate_w_um=7, plate_h_um=6
    )
    assert report["warnings"] == []
    assert report["drc_hints"]["min_spacing_um"] == 0.5
    ports = {p["name"]: p for p in report["ports"]}
    _layout, region = _read(output)
    plates = _plates(region)
    assert len(plates) == 2
    assert region(_VMIM).count() == 40

    top_nets, bottom_nets = [], []
    for i, plate in enumerate(plates):
        cuts = _cuts_in(region, plate)
        assert len(cuts) == 20
        assert {(c.width(), c.height()) for c in cuts} == {(420, 420)}
        xs = sorted({c.left for c in cuts})
        ys = sorted({c.bottom for c in cuts})
        assert [b - a for a, b in zip(xs, xs[1:], strict=False)] == [1260] * 4
        assert [b - a for a, b in zip(ys, ys[1:], strict=False)] == [1260] * 3
        array = kdb.Box(xs[0], ys[0], xs[-1] + 420, ys[-1] + 420)
        assert abs(array.center().x - plate.center().x) <= 5
        assert abs(array.center().y - plate.center().y) <= 5

        cover = array.enlarged(420, 420)
        assert (cover.width(), cover.height()) == (6300, 5040)
        assert (kdb.Region(cover) - region(_TOPMETAL1)).is_empty()

        top = _polygon_at(region(_TOPMETAL1), ports[f"C{i}_TOP"])
        assert (kdb.Region(cover) - kdb.Region(top)).is_empty()
        bottom = _polygon_at(region(_METAL5), ports[f"C{i}_BOT"])
        assert bottom.bbox() == plate.enlarged(600, 600)
        # The cover is exactly the vendor size; above it is only the escape.
        assert (top.bbox().width(), top.bbox().bottom) == (6300, cover.bottom)
        assert ports[f"C{i}_TOP"]["y_um"] * 1000 > bottom.bbox().top
        top_nets.append(top.bbox())
        bottom_nets.append(bottom.bbox())
    assert top_nets[0] != top_nets[1]
    assert bottom_nets[0] != bottom_nets[1]

    _assert_drc_clean(output)
    assert _labelled_device_nets(output, report["ports"], tmp_path) == {
        frozenset({"C0_TOP", "C0_BOT"}),
        frozenset({"C1_TOP", "C1_BOT"}),
    }


@pytest.mark.parametrize(
    "plate_w,plate_h,per_unit,cover,spacing",
    [
        # One cut each way: the 1.26um enclosure is widened to TM1.a's 1.64um,
        # and the pitch grows to keep TM1.b between units.
        (1.14, 1.14, 1, (1640, 1640), 0.94),
        # One column: widened in x only.
        (2.0, 6.0, 4, (1640, 5040), 0.5),
        # The six-column cover overhangs the plate by 0.06um a side.
        (7.44, 6.0, 24, (7560, 5040), 0.56),
    ],
)
def test_contact_array_boundaries_stay_legal(
    tmp_path, capsys, sg13g2_pdk_root, plate_w, plate_h, per_unit, cover, spacing
):
    import klayout.db as kdb

    output = tmp_path / "boundary.gds"
    report = _generate(
        capsys,
        sg13g2_pdk_root,
        output,
        level=1,
        num=2,
        plate_w_um=plate_w,
        plate_h_um=plate_h,
    )
    assert report["warnings"] == []
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(spacing)
    widened = [n for n in report["drc_hints"]["notes"] if "TM1.b" in n]
    assert bool(widened) == (spacing > 0.5)

    _layout, region = _read(output)
    assert region(_TOPMETAL1).isolated_check(1640).is_empty()
    for plate in _plates(region):
        cuts = _cuts_in(region, plate)
        assert len(cuts) == per_unit
        assert {(c.width(), c.height()) for c in cuts} == {(420, 420)}
        array = kdb.Region(cuts).bbox()
        drawn = kdb.Box(0, 0, *cover).moved(
            array.center().x - cover[0] // 2, array.center().y - cover[1] // 2
        )
        assert (kdb.Region(drawn) - region(_TOPMETAL1)).is_empty()
    _assert_drc_clean(output)
    assert len(_labelled_device_nets(output, report["ports"], tmp_path)) == 2


@pytest.mark.parametrize("plate_w,plate_h", [(1.135, 6.0), (6.0, 0.42)])
def test_plate_too_small_for_one_cut_keeps_the_single_cut_and_says_so(
    tmp_path, capsys, sg13g2_pdk_root, plate_w, plate_h
):
    """Below ``MIM.a`` (1.14um) no 0.42um cut fits: the request stays usable."""
    output = tmp_path / "tiny.gds"
    report = _generate(
        capsys, sg13g2_pdk_root, output, num=2, plate_w_um=plate_w, plate_h_um=plate_h
    )
    assert any("MIM.a" in w for w in report["warnings"])
    _layout, region = _read(output)
    for plate in _plates(region):
        assert [(c.width(), c.height()) for c in _cuts_in(region, plate)] == [
            (220, 220)
        ]
    _assert_drc_clean(output)
    assert len(_labelled_device_nets(output, report["ports"], tmp_path)) == 2


def test_contact_array_is_sg13g2_only():
    for family in ("sky130", "gf180mcu", "sg13cmos5l"):
        assert cap_top_contact_array(family) == []
    single = _cap_unit_layout(7.0, 6.0)
    assert len(single["boxes_um"]["top_via"]) == 1
    assert single["min_spacing_um"] == 0.0
