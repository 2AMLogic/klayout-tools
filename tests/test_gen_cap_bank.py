"""gf180mcuD separate-plate parallel MiM bank for ``cap_array`` (issue #8882)."""

import json

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.decks import get_deck
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate
from test_gen import (
    _GF180_CAP_BOTTOM_PLATE_LAYER,
    _GF180_CAP_TOP_PLATE_LAYER,
    _GF180_CAP_TOP_PLATE_REQUIRES,
    _GF180_CAP_TOP_VIA_LAYER,
    _GF180_CAP_TOP_VIA_METAL_LAYER,
    _assert_gds_geometry_equal,
    _make_install,
)
from test_gen import both_pdk_root as both_pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_CAP_CLASS = "cap_mim_2f0_m4m5_noshield"
_GF180_VIA3_LAYER = (40, 0)
_GF180_METAL5_LABEL_LAYER = (81, 10)

_UNIT = {"plate_w_um": 40.0, "plate_h_um": 40.0, "spacing_um": 1.2}
_L_SITES = [[0, 0], [1, 0], [0, 1]]

#: 42.12um bottom plate + two 0.44um Metal5 trunks + 0.46um clearance.
_PITCH = 43.46
_PLATE_EXTENT = 40.0 + 2 * 1.06
_MARGIN = 1.06
_PLATE_AREA_LIMIT_UM2 = 10_000.0


def test_cap_bank_unverified_gf180_variant_is_rejected(tmp_path, both_pdk_root):
    """``connect="parallel"`` is verified on sky130 and on PDK variant
    gf180mcuD only: another gf180mcu variant is rejected by name instead of
    silently drawing the gf180mcuD bank."""
    _make_install(both_pdk_root, "gf180mcuC")
    with pytest.raises(GenError, match="only verified.*gf180mcuC"):
        generate(
            {
                "generator": "cap_array",
                "pdk": {"variant": "gf180mcuC", "root": str(both_pdk_root)},
                "params": {"connect": "parallel"},
                "options": {"output": str(tmp_path / "unverified.gds")},
            }
        )


def _gen_bank(tmp_path, root, name="bank", sites=None, **params):
    output = tmp_path / f"{name}.gds"
    request = {
        "generator": "cap_array",
        "pdk": {"variant": "gf180mcuD", "root": str(root)},
        "params": {"connect": "parallel", **_UNIT, **params},
        "options": {"output": str(output)},
    }
    if sites is not None:
        request["params"]["sites"] = sites
    return output, generate(request)


def _read(path):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    return layout, layout.top_cell()


def _region(layout, top, pair):
    import klayout.db as kdb

    return kdb.Region(top.begin_shapes_rec(layout.layer(*pair)))


def _box(dbu, x0, y0, x1, y1):
    import klayout.db as kdb

    return kdb.Box(round(x0 / dbu), round(y0 / dbu), round(x1 / dbu), round(y1 / dbu))


def _flat_copy(source, dest, labels=(), drop=None):
    """Copy ``source`` shape-by-shape into one flat cell -- the generated
    stream's top cell is a PCell proxy that would regenerate anything erased
    in place -- optionally dropping polygons for which ``drop(info, polygon)``
    holds and adding a Metal5 pin label per ``(name, port)``."""
    import klayout.db as kdb

    layout, top = _read(source)
    flat = kdb.Layout()
    flat.dbu = layout.dbu
    cell = flat.create_cell("bank")
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        target = flat.layer(info)
        kept = kdb.Region()
        for polygon in kdb.Region(top.begin_shapes_rec(index)).each():
            if drop is None or not drop((info.layer, info.datatype), polygon):
                kept.insert(polygon)
        cell.shapes(target).insert(kept)
        cell.shapes(target).insert(kdb.Texts(top.begin_shapes_rec(index)))
    for name, port in labels:
        cell.shapes(flat.layer(*_GF180_METAL5_LABEL_LAYER)).insert(
            kdb.Text(
                name,
                round(port["x_um"] / flat.dbu),
                round(port["y_um"] / flat.dbu),
            )
        )
    flat.write(str(dest))
    return dest


def _labelled(source, tmp_path, report, name="labelled"):
    return _flat_copy(
        source,
        tmp_path / f"{name}.gds",
        labels=[(p["name"].lower(), p) for p in report["ports"]],
    )


def _caps(gds_path):
    report = run_extract(str(gds_path), "gf180mcu")
    return [d for d in report["devices"] if d["class"] == _CAP_CLASS]


def _net_pairs(caps):
    return {tuple(sorted(c["nets"].values())) for c in caps}


def _plate_origins(layout, top, pair):
    return sorted(
        (p.bbox().left * layout.dbu, p.bbox().bottom * layout.dbu)
        for p in _region(layout, top, pair).merged().each()
    )


def _pad_polygon(metal5, dbu, port):
    """The merged Metal5 polygon a reported port's landing pad sits on."""
    import klayout.db as kdb

    half = port["width_um"] / 2.0
    pad = kdb.Region(
        _box(
            dbu,
            port["x_um"] - half,
            port["y_um"] - half,
            port["x_um"] + half,
            port["y_um"] + half,
        )
    )
    return metal5.interacting(pad)


def test_cap_bank_cli_examples_succeed(tmp_path, both_pdk_root, capsys):
    """The two commands from issue #8882: a row of three 40 x 40um units,
    and the same units in an L that leaves the upper-right site vacant."""
    pdk_args = ["--pdk", "gf180mcuD", "--pdk-root", str(both_pdk_root)]
    for name, params in (
        ("row", {**_UNIT, "num": 3}),
        ("shaped", {**_UNIT, "num": 3, "sites": _L_SITES}),
    ):
        output = tmp_path / f"{name}.gds"
        params_json = json.dumps({"connect": "parallel", **params})
        exit_code = main(
            ["gen", "cap_array", *pdk_args, "--params", params_json, "-o", str(output)]
            + ["--format", "json"]
        )
        assert exit_code == 0
        report = json.loads(capsys.readouterr().out)
        assert output.is_file()
        assert report["device_count"] == 1
        assert [p["name"] for p in report["ports"]] == ["C_BOT", "C_TOP"]


def test_cap_bank_without_sites_places_units_in_a_row(tmp_path, both_pdk_root):
    output, report = _gen_bank(tmp_path, both_pdk_root, num=3, top_via_pitch_um=2.0)
    layout, top = _read(output)
    assert _plate_origins(layout, top, _GF180_CAP_TOP_PLATE_LAYER) == [
        (_MARGIN, _MARGIN),
        (_PITCH + _MARGIN, _MARGIN),
        (2 * _PITCH + _MARGIN, _MARGIN),
    ]
    assert report["navigable_regions"] == []


def test_cap_bank_sites_place_units_on_the_unit_plus_spacing_pitch(
    tmp_path, both_pdk_root
):
    output, report = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES)
    layout, top = _read(output)
    assert _plate_origins(layout, top, _GF180_CAP_TOP_PLATE_LAYER) == [
        (_MARGIN, _MARGIN),
        (_MARGIN, _PITCH + _MARGIN),
        (_PITCH + _MARGIN, _MARGIN),
    ]
    fuse = _region(layout, top, _GF180_CAP_TOP_PLATE_LAYER).merged()
    side = round(40.0 / layout.dbu)
    sizes = {(p.bbox().width(), p.bbox().height()) for p in fuse.each()}
    assert sizes == {(side, side)} and fuse.count() == 3
    for mask in _GF180_CAP_TOP_PLATE_REQUIRES:
        assert (fuse - _region(layout, top, mask)).is_empty()
    assert report["navigable_regions"] == [
        {
            "x0_um": _PITCH,
            "y0_um": _PITCH,
            "x1_um": _PITCH + _PLATE_EXTENT,
            "y1_um": _PITCH + _PLATE_EXTENT,
        }
    ]
    assert any("vacant" in note for note in report["drc_hints"]["notes"])
    assert report["drc_hints"]["matched_group_id"] == "cap_array:3"


def test_cap_bank_vacant_site_footprint_is_clear(tmp_path, both_pdk_root):
    """The unused fourth site holds no plate, mask, via or strap: nothing the
    bank draws intersects its unit footprint (the Metal4 plate a unit would
    occupy there)."""
    import klayout.db as kdb

    output, report = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES)
    layout, top = _read(output)
    everything = kdb.Region()
    for index in layout.layer_indexes():
        everything += kdb.Region(top.begin_shapes_rec(index))
    (vacant,) = report["navigable_regions"]
    footprint = kdb.Region(
        _box(
            layout.dbu,
            vacant["x0_um"],
            vacant["y0_um"],
            vacant["x1_um"],
            vacant["y1_um"],
        )
    )
    assert (everything & footprint).is_empty()
    assert len(_plate_origins(layout, top, _GF180_CAP_TOP_PLATE_LAYER)) == 3


def test_cap_bank_repeated_requests_are_identical(tmp_path, both_pdk_root):
    first, report_a = _gen_bank(tmp_path, both_pdk_root, "first", sites=_L_SITES)
    second, report_b = _gen_bank(tmp_path, both_pdk_root, "second", sites=_L_SITES)
    _assert_gds_geometry_equal(first, second)
    assert report_a["ports"] == report_b["ports"]
    assert report_a["bbox_um"] == report_b["bbox_um"]


def test_cap_bank_exposes_exactly_two_landing_metal_terminals(tmp_path, both_pdk_root):
    """``C_BOT`` and ``C_TOP`` sit on drawn landing-metal pads that belong to
    two different conductors -- one contact per terminal reaches the bank."""
    output, report = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES)
    layout, top = _read(output)
    assert [p["name"] for p in report["ports"]] == ["C_BOT", "C_TOP"]
    metal5 = _region(layout, top, _GF180_CAP_TOP_VIA_METAL_LAYER).merged()
    pads = {}
    for port in report["ports"]:
        assert (port["layer"]["layer"], port["layer"]["datatype"]) == (81, 0)
        pad = _pad_polygon(metal5, layout.dbu, port)
        assert pad.count() == 1, port["name"]
        assert (pad - metal5).is_empty()
        pads[port["name"]] = pad
    assert pads["C_BOT"] != pads["C_TOP"]
    assert metal5.count() == 2


def test_cap_bank_extracts_equal_units_across_two_labelled_nets(
    tmp_path, both_pdk_root
):
    """A parent names each terminal once, at the reported port: extraction
    then finds three equal devices, each between those same two nets."""
    output, report = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES)
    caps = _caps(_labelled(output, tmp_path, report))
    assert len(caps) == 3
    assert _net_pairs(caps) == {("c_bot", "c_top")}
    assert len({round(c["params"]["c_f"], 21) for c in caps}) == 1
    assert sum(c["params"]["c_f"] for c in caps) == pytest.approx(
        report["expected"]["capacitance_f"], rel=0.02
    )


def test_cap_bank_capacitance_matches_independent_units(tmp_path, both_pdk_root):
    output, _ = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES)
    independent = tmp_path / "independent.gds"
    generate(
        {
            "generator": "cap_array",
            "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
            "params": {"num": 3, **_UNIT},
            "options": {"output": str(independent)},
        }
    )
    assert sum(c["params"]["c_f"] for c in _caps(output)) == pytest.approx(
        sum(c["params"]["c_f"] for c in _caps(independent))
    )


def test_cap_bank_is_drc_clean(tmp_path, both_pdk_root):
    for name, params in (
        ("l", {"sites": _L_SITES}),
        ("seven", {"num": 7}),
        ("default", {"plate_w_um": 5.0, "plate_h_um": 5.0}),
    ):
        output, _ = _gen_bank(tmp_path, both_pdk_root, name, **params)
        report = run_drc(str(output), "gf180mcu")
        assert report["status"] == "clean", (name, report["violations"])


def test_cap_bank_seven_units_keep_separate_bottom_plates(tmp_path, both_pdk_root):
    """MIMTM.8b / MIMTM.11 cap one connected MiM bottom plate at 10,000um2
    and MIMTM.10 forbids Via3 on it: seven 40 x 40um units (11,200um2 of
    FuseTop) keep one Metal4 plate each, every plate reached from above
    through Via4 by the common C_BOT network, and all seven devices still
    share the two terminal nets."""
    import klayout.db as kdb

    output, report = _gen_bank(tmp_path, both_pdk_root, num=7)
    layout, top = _read(output)
    dbu = layout.dbu
    plates = [
        kdb.Region(p)
        for p in _region(layout, top, _GF180_CAP_BOTTOM_PLATE_LAYER).each()
    ]
    areas = [p.area() * dbu * dbu for p in plates]
    assert len(plates) == 7
    assert len(set(areas)) == 1
    assert max(areas) <= _PLATE_AREA_LIMIT_UM2
    assert 7 * 40.0 * 40.0 > _PLATE_AREA_LIMIT_UM2
    assert _region(layout, top, _GF180_VIA3_LAYER).is_empty()

    metal5 = _region(layout, top, _GF180_CAP_TOP_VIA_METAL_LAYER).merged()
    common = _pad_polygon(metal5, dbu, report["ports"][0])
    via4 = _region(layout, top, _GF180_CAP_TOP_VIA_LAYER)
    fuse = _region(layout, top, _GF180_CAP_TOP_PLATE_LAYER)
    for plate in plates:
        bottom_contacts = via4 & plate - fuse
        assert not bottom_contacts.is_empty()
        assert not (bottom_contacts & common).is_empty()
    caps = _caps(_labelled(output, tmp_path, report))
    assert len(caps) == 7
    assert _net_pairs(caps) == {("c_bot", "c_top")}


def test_cap_bank_open_bottom_contact_breaks_the_common_terminal(
    tmp_path, both_pdk_root
):
    """Electrical negative control: with unit (0, 0)'s bottom-contact cuts
    gone -- plates and both parent contacts intact -- that unit no longer
    reaches C_BOT, so the same connectivity comparison fails."""
    import klayout.db as kdb

    output, report = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES)
    intact = _labelled(output, tmp_path, report)
    assert _net_pairs(_caps(intact)) == {("c_bot", "c_top")}

    def is_unit0_bottom_via(pair, polygon):
        box = polygon.bbox()
        return (
            pair == _GF180_CAP_TOP_VIA_LAYER
            and box.bottom < round(_MARGIN / 0.001)
            and box.left < round(_PLATE_EXTENT / 0.001)
        )

    cut = _flat_copy(intact, tmp_path / "cut.gds", drop=is_unit0_bottom_via)
    layout, top = _read(cut)
    intact_layout, intact_top = _read(intact)
    assert _region(layout, top, _GF180_CAP_TOP_PLATE_LAYER).count() == 3
    assert _region(layout, top, _GF180_CAP_BOTTOM_PLATE_LAYER).count() == 3
    assert (
        kdb.Texts(top.begin_shapes_rec(layout.layer(*_GF180_METAL5_LABEL_LAYER))).size()
        == 2
    )
    assert _region(layout, top, _GF180_CAP_TOP_VIA_LAYER).count() == (
        _region(intact_layout, intact_top, _GF180_CAP_TOP_VIA_LAYER).count() - 1
    )
    caps = _caps(cut)
    assert len(caps) == 3
    assert _net_pairs(caps) != {("c_bot", "c_top")}


@pytest.mark.parametrize(
    "sites,message",
    [
        ([[0]], r"must be a \[column, row\] pair"),
        ([[0, 0, 1]], r"must be a \[column, row\] pair"),
        ([[0, "1"]], "non-negative integers"),
        ([[0, 1.5]], "non-negative integers"),
        ([[0, -1]], "non-negative integers"),
        ([[0, 0], [0, 0]], "more than once"),
    ],
)
def test_cap_bank_rejects_malformed_and_duplicate_sites(
    tmp_path, both_pdk_root, sites, message
):
    with pytest.raises(GenError, match=message):
        _gen_bank(tmp_path, both_pdk_root, sites=sites)


def test_cap_bank_num_disagreeing_with_sites_is_rejected(tmp_path, both_pdk_root):
    """An explicit ``num`` must equal the site count. Omitted -- as every
    other ``sites`` test here omits it -- it defaults to the site count."""
    with pytest.raises(GenError, match="disagrees with the 2 site"):
        _gen_bank(tmp_path, both_pdk_root, sites=[[0, 0], [1, 0]], num=3)
    output, report = _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES, num=3)
    assert len(_plate_origins(*_read(output), _GF180_CAP_TOP_PLATE_LAYER)) == 3
    assert report["drc_hints"]["matched_group_id"] == "cap_array:3"


def test_cap_bank_single_site_is_one_unit(tmp_path, both_pdk_root):
    output, report = _gen_bank(tmp_path, both_pdk_root, sites=[[0, 0]])
    assert _plate_origins(*_read(output), _GF180_CAP_TOP_PLATE_LAYER) == [
        (_MARGIN, _MARGIN)
    ]
    assert report["navigable_regions"] == []
    assert report["device_count"] == 1


def test_cap_bank_sites_require_the_separate_plate_bank(tmp_path, both_pdk_root):
    with pytest.raises(GenError, match="only applies to connect='parallel'"):
        generate(
            {
                "generator": "cap_array",
                "pdk": {"variant": "gf180mcuD", "root": str(both_pdk_root)},
                "params": {"num": 3, "sites": _L_SITES},
                "options": {"output": str(tmp_path / "independent.gds")},
            }
        )
    with pytest.raises(GenError, match="requires stack=1"):
        _gen_bank(tmp_path, both_pdk_root, sites=_L_SITES, stack=2)
    with pytest.raises(GenError, match="only supported on the gf180mcuD"):
        generate(
            {
                "generator": "cap_array",
                "pdk": {"variant": "sky130A", "root": str(both_pdk_root)},
                "params": {"connect": "parallel", "num": 3, "sites": _L_SITES},
                "options": {"output": str(tmp_path / "sky.gds")},
            }
        )
    with pytest.raises(GenError, match="params.sites must be an array"):
        _gen_bank(tmp_path, both_pdk_root, sites="0,0")


def test_cap_bank_rejects_a_unit_over_the_bottom_plate_area_limit(
    tmp_path, both_pdk_root
):
    """A single plate over MIMTM.8b / MIMTM.11's 10,000um2 cannot be split by
    the generator, so the request is refused rather than drawn."""
    with pytest.raises(GenError, match="10000um2"):
        _gen_bank(tmp_path, both_pdk_root, plate_w_um=98.0, plate_h_um=98.0)
    output, _ = _gen_bank(tmp_path, both_pdk_root, plate_w_um=97.0, plate_h_um=97.0)
    assert output.is_file()


def test_cap_bank_floors_cover_the_curated_deck():
    from klayout_tools.gen_cap_bank import _CAP_BANK_VARIANTS

    thresholds = {rule.id: rule.threshold_dbu * 0.001 for rule in get_deck("gf180mcu")}
    bank = _CAP_BANK_VARIANTS["gf180mcuD"]
    assert bank["cap_bank_metal_min_w_um"] >= thresholds["metal5.width.1"]
    assert bank["cap_bank_metal_space_um"] >= thresholds["metal5.space.1"]
    assert bank["cap_bank_plate_enclose_via_um"] == thresholds["mim.enclosing.via4.1"]


@pytest.mark.parametrize(
    "spacing_um,enclosure,message",
    [
        (1.2, 1.0, "cannot host"),
        (0.5, 0.4, "leaves less than"),
    ],
)
def test_cap_bank_refuses_floors_it_cannot_fit(spacing_um, enclosure, message):
    """No gf180mcuD request reaches these guards -- the curated floors always
    fit -- so they are exercised on the layout function directly: a bottom
    contact that does not fit the plate's ring, and a corridor too narrow for
    the two trunks."""
    from klayout_tools.gen import _cap_unit_layout
    from klayout_tools.gen_cap_bank import cap_array_cells, cap_bank_layout

    unit = _cap_unit_layout(5.0, 5.0, 0.0, 0.26, 1.06)
    cells = cap_array_cells(
        2,
        unit["total_w_um"] + spacing_um,
        unit["total_h_um"] + spacing_um,
        [],
        True,
    )
    geometry = {
        "cap_bank_metal_min_w_um": 0.44,
        "cap_bank_metal_space_um": 0.46,
        "cap_bank_plate_enclose_via_um": enclosure,
    }
    with pytest.raises(GenError, match=message):
        cap_bank_layout(unit, cells, spacing_um, 0.0, 0.26, geometry)
