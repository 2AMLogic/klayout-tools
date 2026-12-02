"""gf180mcu ``res_array`` ``metal_level=4`` -- the ``rm4`` resistor (issue #8363).

Level 4 draws a Metal4 body under the ``metal4_res`` marker with fixed 0.26um
Via4 cuts up to Metal5 landings, on the 5LM variants (``gf180mcuC`` 9K and
``gf180mcuD`` 11K) only. The native 4LM stack extracts the same Metal4 strip as
``tm11k`` (0.24 ohm against 0.54 ohm for one six-square strip), so ``gf180mcuA``
(3LM) and ``gf180mcuB`` (4LM) are refused before any output exists.

Metal5 is the 5LM top metal, whose native ``MT.1``/``MT.4``/``MT.2a`` rules the
curated deck cannot express -- see ``pdk_top_metal_floors`` -- so the
last test drives the real native runset when one is installed.

PDK resolution uses a **fabricated** install (mirrors ``test_gen.py``) except
for that native test, which skips without ``PDK_ROOT`` and a ``klayout`` binary.
"""

from __future__ import annotations

import json
import os
import shutil

import klayout.db as kdb
import pytest

from klayout_tools import gen_layer_params, pdk
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate
from klayout_tools.gen_res_metal_floors import (
    _check_metal_res_variant,
    _metal_res_landing_floors_um,
)
from klayout_tools.layout_plan_execute import execute_layout_plan_document
from klayout_tools.pdk_native_drc import native_drc_main_script
from test_layout_plan_execute import _one_res_request

# Captured at import: the autouse fixture below scrubs PDK_ROOT for every test.
_HOST_PDK_ROOT = os.environ.get("PDK_ROOT")

BODY, MARKER, VIA, LANDING = (46, 0), (110, 14), (41, 0), (81, 0)
SHEET_RHO = 0.09  # rm4, ohm/sq (the deck's rm1..rm4 all share it)
LENGTH_UM = 4.0
LANDING_SIDE_UM = 0.75  # max(MT.1 = 0.44, sqrt(MT.4 = 0.5625))
MT2A_UM = 0.46
VARIANTS_5LM = ("gf180mcuC", "gf180mcuD")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    """A fabricated open_pdks-layout install of all four gf180mcu variants."""
    root = tmp_path / "pdk_install"
    for variant in ("gf180mcuA", "gf180mcuB", "gf180mcuC", "gf180mcuD"):
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


def _gen(root, variant, output, level=4, **params):
    return generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": {
                "length_um": LENGTH_UM,
                "dummy": 0,
                "metal_level": level,
                **params,
            },
            "options": {"output": str(output)},
        }
    )


def _layers(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _region(layout, layer):
    index = layout.find_layer(*layer)
    region = kdb.Region()
    if index is not None:
        region = kdb.Region(layout.top_cell().begin_shapes_rec(index))
    return region.merged()


def _boxes(path, layer):
    """Merged polygons' bounding boxes in um, ``(x0, y0, x1, y1)``, sorted."""
    layout = _layers(path)
    dbu = layout.dbu
    return sorted(
        tuple(
            round(v * dbu, 6)
            for v in (p.bbox().left, p.bbox().bottom, p.bbox().right, p.bbox().top)
        )
        for p in _region(layout, layer).each()
    )


# --- generation, extraction and geometry on the 5LM variants ---------------- #


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize("width_um", (1.0, 0.42))
@pytest.mark.parametrize("num", (1, 3))
def test_rm4_draws_the_requested_body_cuts_and_floored_landings(
    tmp_path, pdk_root, variant, width_um, num
):
    output = tmp_path / "rm4.gds"
    report = _gen(pdk_root, variant, output, width_um=width_um, num=num)
    assert report["device_count"] == num

    layout = _layers(output)
    drawn = {
        (layout.get_info(i).layer, layout.get_info(i).datatype)
        for i in layout.layer_indexes()
    }
    assert drawn == {BODY, MARKER, VIA, LANDING}  # Metal5 landings carry no marker

    markers, cuts, landings = (_boxes(output, lyr) for lyr in (MARKER, VIA, LANDING))
    assert len(markers) == num
    assert all(m[2] - m[0] == pytest.approx(LENGTH_UM) for m in markers)
    assert all(m[3] - m[1] == pytest.approx(width_um) for m in markers)  # body kept
    assert len(cuts) == len(landings) == 2 * num
    assert all(c[2] - c[0] == pytest.approx(0.26) == c[3] - c[1] for c in cuts)
    for x0, y0, x1, y1 in landings:  # native MT.1 (0.44) and MT.4 (0.5625um^2)
        assert x1 - x0 >= LANDING_SIDE_UM - 1e-9
        assert y1 - y0 >= LANDING_SIDE_UM - 1e-9
        assert (x1 - x0) * (y1 - y0) >= 0.5625
    body, marker, cut, landing = (
        _region(layout, lyr) for lyr in (BODY, MARKER, VIA, LANDING)
    )
    assert (marker - body).is_empty()
    assert (cut - body).is_empty() and (cut - landing).is_empty()

    assert run_drc(str(output), "gf180mcu")["status"] == "clean"
    extracted = run_extract(str(output), "gf180mcu")
    assert extracted["device_counts"] == {"rm4": num}
    assert [d["class"] for d in extracted["devices"]] == ["rm4"] * num
    for device in extracted["devices"]:
        expected = LENGTH_UM / width_um * SHEET_RHO
        assert device["params"]["r_ohm"] == pytest.approx(expected)
    if width_um == 1.0:
        assert extracted["devices"][0]["params"]["r_ohm"] == pytest.approx(0.36)


@pytest.mark.parametrize("variant", VARIANTS_5LM)
def test_rm4_ports_agree_with_the_drawn_pads(tmp_path, pdk_root, variant):
    output = tmp_path / "rm4_ports.gds"
    report = _gen(pdk_root, variant, output, width_um=0.42, num=3)
    landings = _boxes(output, LANDING)
    body = _region(_layers(output), BODY)
    assert len(report["ports"]) == 6
    for port in report["ports"]:
        assert (port["layer"]["layer"], port["layer"]["datatype"]) == BODY
        pad = [
            b
            for b in landings
            if (b[0] + b[2]) / 2 == pytest.approx(port["x_um"])
            and (b[1] + b[3]) / 2 == pytest.approx(port["y_um"])
        ]
        assert len(pad) == 1, port
        assert pad[0][3] - pad[0][1] == pytest.approx(port["width_um"])
    assert body.count() == 3


@pytest.mark.parametrize("variant", VARIANTS_5LM)
def test_rm4_landings_are_spaced_by_mt2a(tmp_path, pdk_root, variant):
    """A request below native MT.2a (0.46um) is widened and says so; one above
    it is drawn exactly, including the row-to-row gap of a folded array."""
    tight = _gen(
        pdk_root, variant, tmp_path / "tight.gds", width_um=0.42, num=3, spacing_um=0.3
    )
    assert tight["drc_hints"]["min_spacing_um"] == pytest.approx(MT2A_UM)
    assert tight["drc_hints"]["foreign_clearance_um"] == pytest.approx(MT2A_UM)
    assert any("widened from 0.3um to 0.46um" in n for n in tight["drc_hints"]["notes"])
    xs = _boxes(tmp_path / "tight.gds", LANDING)
    # Sorted by x: unit i's left/right landings are xs[2i]/xs[2i + 1].
    gaps = [xs[2 * i + 2][0] - xs[2 * i + 1][2] for i in range(2)]
    assert gaps == [pytest.approx(MT2A_UM)] * 2

    wide = _gen(
        pdk_root, variant, tmp_path / "wide.gds", width_um=0.42, num=2, spacing_um=0.8
    )
    assert wide["drc_hints"]["min_spacing_um"] == pytest.approx(0.8)
    assert not any("widened" in n for n in wide["drc_hints"]["notes"])

    folded = _gen(
        pdk_root,
        variant,
        tmp_path / "fold.gds",
        width_um=0.42,
        num=4,
        rows=2,
        spacing_um=0.3,
    )
    assert folded["drc_hints"]["min_spacing_um"] == pytest.approx(MT2A_UM)
    rows = sorted({(b[1], b[3]) for b in _boxes(tmp_path / "fold.gds", LANDING)})
    assert len(rows) == 2
    assert rows[1][0] - rows[0][1] >= MT2A_UM - 1e-9


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize(("rows", "series"), ((2, False), (1, True), (2, True)))
def test_rm4_folded_and_series_arrays_stay_curated_drc_clean(
    tmp_path, pdk_root, variant, rows, series
):
    output = tmp_path / "rm4_fold.gds"
    _gen(
        pdk_root,
        variant,
        output,
        width_um=0.42,
        num=4,
        rows=rows,
        series=series,
        spacing_um=0.3,
    )
    assert run_drc(str(output), "gf180mcu")["status"] == "clean"
    assert run_extract(str(output), "gf180mcu")["device_counts"] == {"rm4": 4}


@pytest.mark.parametrize("variant", VARIANTS_5LM)
@pytest.mark.parametrize(
    ("length_um", "width_um", "num", "rows"),
    [(4.0, 1.0, 3, 2), (4.0, 1.0, 4, 2), (4.0, 1.0, 6, 3), (0.46, 1.5, 4, 2)],
)
def test_rm4_series_turns_preserve_every_resistance(
    tmp_path, pdk_root, variant, length_um, width_um, num, rows
):
    """A folded Metal4 joint must not touch either marked resistor sidewall."""
    output = tmp_path / "folded.gds"
    _gen(
        pdk_root,
        variant,
        output,
        length_um=length_um,
        width_um=width_um,
        num=num,
        rows=rows,
        series=True,
        spacing_um=MT2A_UM,
    )
    extracted = run_extract(str(output), "gf180mcu")
    assert extracted["device_counts"] == {"rm4": num}
    ohms = [device["params"]["r_ohm"] for device in extracted["devices"]]
    assert ohms == pytest.approx([SHEET_RHO * length_um / width_um] * num)


# --- the variant gate and the unchanged lower levels ------------------------ #


@pytest.mark.parametrize(
    ("variant", "stack"), (("gf180mcuA", "3LM"), ("gf180mcuB", "4LM"))
)
def test_rm4_is_refused_on_3lm_and_4lm_before_any_output(
    tmp_path, pdk_root, variant, stack
):
    output = tmp_path / "refused.gds"
    with pytest.raises(GenError) as excinfo:
        _gen(pdk_root, variant, output)
    message = str(excinfo.value)
    assert f"'{variant}' ({stack})" in message
    assert "5LM" in message and "gf180mcuC" in message and "gf180mcuD" in message
    assert "tm11k" in message and "0.24 ohm" in message and "0.54 ohm" in message
    assert not output.exists()


@pytest.mark.parametrize("variant", VARIANTS_5LM)
def test_gf180mcu_metal_level_5_is_still_rejected(tmp_path, pdk_root, variant):
    with pytest.raises(GenError, match="not a recognised metal-resistor level"):
        _gen(pdk_root, variant, tmp_path / "l5.gds", level=5)


@pytest.mark.parametrize(
    "variant", ("gf180mcuA", "gf180mcuB", "gf180mcuC", "gf180mcuD")
)
@pytest.mark.parametrize(
    ("level", "landing_layer"), ((1, (36, 0)), (2, (42, 0)), (3, (46, 0)))
)
def test_levels_1_to_3_keep_their_geometry_and_spacing_on_every_variant(
    tmp_path, pdk_root, variant, level, landing_layer
):
    """Pinned against the pre-#8363 geometry: 0.46um square-cut pads, spacing
    requested verbatim -- gf180mcuB's Metal4 (level 3's landing) is its 4LM top
    metal, but the MT.2a floor is a Metal5/5LM rule and must not reach it."""
    output = tmp_path / "low.gds"
    report = _gen(pdk_root, variant, output, level=level, width_um=1.0, num=2)
    landings = _boxes(output, landing_layer)
    assert [b[0] for b in landings] == pytest.approx([0.0, 4.46, 5.42, 9.88])
    assert all(b[2] - b[0] == pytest.approx(0.46) for b in landings)
    assert all(b[3] - b[1] == pytest.approx(1.0) for b in landings)
    assert {p["width_um"] for p in report["ports"]} == {1.0}
    tight = _gen(
        pdk_root,
        variant,
        tmp_path / "tight.gds",
        level=level,
        num=2,
        width_um=1.0,
        spacing_um=0.3,
    )
    assert tight["drc_hints"]["min_spacing_um"] == pytest.approx(0.3)
    assert tight["drc_hints"]["foreign_clearance_um"] == pytest.approx(0.4)


def test_landing_floors_apply_only_to_the_5lm_top_metal():
    assert _metal_res_landing_floors_um("gf180mcuC", LANDING) == (
        LANDING_SIDE_UM,
        MT2A_UM,
    )
    assert _metal_res_landing_floors_um("gf180mcuD", LANDING) == (
        LANDING_SIDE_UM,
        MT2A_UM,
    )
    for variant, layer in (
        ("gf180mcuC", (46, 0)),  # Metal4 is not their top metal
        ("gf180mcuB", (46, 0)),  # 4LM top metal: a space entry but no width/area entry
        ("gf180mcuA", LANDING),
        ("sky130A", (72, 20)),
    ):
        assert _metal_res_landing_floors_um(variant, layer) == (0.0, 0.0)
    _check_metal_res_variant("gf180mcu", "gf180mcuB", 3)  # lower levels: any variant
    _check_metal_res_variant("sky130", "sky130A", 4)  # other families unaffected
    with pytest.raises(GenError, match="not supported on PDK variant 'gf180mcuB'"):
        _check_metal_res_variant("gf180mcu", "gf180mcuB", 4)


# --- layout-plan class-substitution guard ----------------------------------- #


@pytest.fixture()
def plan_root(tmp_path):
    root = tmp_path / "plan_pdk_install"
    (root / "gf180mcuD" / "libs.tech").mkdir(parents=True)
    return root


def _plan_warnings(tmp_path, plan_root, params):
    request = _one_res_request(tmp_path, plan_root, "rm4", params=params)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    return response, [
        w for w in response["warnings"] if "device_class" in w and "draw" in w
    ]


def test_plan_declaring_rm4_and_drawing_level_4_does_not_warn(tmp_path, plan_root):
    response, warnings = _plan_warnings(tmp_path, plan_root, {"metal_level": 4})
    assert warnings == []
    assert response["device_groups"][0]["resolved_params"]["metal_level"] == 4


def test_plan_declaring_rm4_without_metal_level_warns_about_the_poly_body(
    tmp_path, plan_root
):
    _, warnings = _plan_warnings(tmp_path, plan_root, None)
    assert any(
        "device_class 'RM4'" in w and "draw 'ppolyf_u' instead" in w for w in warnings
    )


def test_plan_declaring_rm4_but_drawing_another_level_warns_naming_both(
    tmp_path, plan_root
):
    _, warnings = _plan_warnings(tmp_path, plan_root, {"metal_level": 3})
    assert any(
        "device_class 'RM4'" in w and "draw 'rm3' instead" in w for w in warnings
    )


# --- the real native runset (MT.1 / MT.2a / MT.4) --------------------------- #


def _native_drc(tmp_path, variant, gds):
    report_path = tmp_path / f"{gds.stem}.json"
    main(
        [
            "drc",
            "--engine",
            "klayout",
            "--pdk",
            variant,
            "--pdk-root",
            _HOST_PDK_ROOT,
            "--deck-var",
            "decks=all,-density",
            "--format",
            "json",
            "-o",
            str(report_path),
            str(gds),
        ]
    )
    return json.loads(report_path.read_text())


@pytest.fixture()
def native_runset():
    if not _HOST_PDK_ROOT or not shutil.which("klayout"):
        pytest.skip("needs PDK_ROOT with gf180mcuC/D and a klayout binary")
    for variant in VARIANTS_5LM:
        if not native_drc_main_script(variant=variant, root=_HOST_PDK_ROOT):
            pytest.skip(f"needs the {variant} native deck")


@pytest.mark.slow
@pytest.mark.parametrize("variant", VARIANTS_5LM)
def test_rm4_arrays_pass_the_native_top_metal_rules(tmp_path, native_runset, variant):
    """Native ``decks=all,-density`` (the standalone-cell die-density findings
    are out of scope): the 0.42um body with the tightest spacing exercises MT.1,
    MT.4 and MT.2a together, and nothing requested is silently skipped."""
    gds = tmp_path / "rm4.gds"
    _gen(_HOST_PDK_ROOT, variant, gds, width_um=0.42, num=3, spacing_um=0.3)
    report = _native_drc(tmp_path, variant, gds)
    selection = report["native_deck"]["deck_selection"]
    assert report["violation_count"] == 0, report["violations"]
    assert selection["omitted"] == ["density"] and selection["not_reached"] == []


@pytest.mark.slow
def test_native_runset_flags_the_pre_floor_landings(
    tmp_path, native_runset, monkeypatch
):
    """Negative control: with the landing floor off the same request is the old
    0.46um pad, and the native MT.4 fires once per landing -- so the test above
    cannot pass vacuously. (The curated deck reports both as clean.)"""
    monkeypatch.setattr(
        gen_layer_params, "_metal_res_landing_floors_um", lambda v, p: (0.0, 0.0)
    )
    gds = tmp_path / "rm4_nofloor.gds"
    _gen(_HOST_PDK_ROOT, "gf180mcuC", gds, width_um=1.0, num=1)
    assert run_drc(str(gds), "gf180mcu")["status"] == "clean"
    report = _native_drc(tmp_path, "gf180mcuC", gds)
    assert [v["rule"] for v in report["violations"]] == ["MT.4", "MT.4"]
