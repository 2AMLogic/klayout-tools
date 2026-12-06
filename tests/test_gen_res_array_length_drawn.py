"""``res_array`` states the body length it actually draws (issue #9066).

``_insert_boxes`` rounds each box edge to the layout dbu independently, after
the unit's placement offset is added, so a ``length_um`` that is not a whole
number of dbu is rounded per unit: a series chain then misses an off-grid
total, and units placed in different columns need not draw the same length.
The geometry is unchanged (distributing the remainder was rejected as a
separate matter); the report now states what was drawn --
``drc_hints.length_drawn`` plus a ``warnings[]`` entry naming the numbers --
and these tests hold that report to the body boxes read back from the written
GDS.

PDK resolution runs against a fabricated install (``libs.tech`` only), as in
``tests/test_gen.py`` -- CI never downloads a real PDK.
"""

import json

import pytest

from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.gen import generate
from klayout_tools.gen_layer_params import PDK_ROLE_LAYERS, _metal_res_layers

_GENERIC_GRID_WARNING = "one or more dimensions were rounded to the technology grid"

#: Resistor-ID layer of each family's poly resistor: the recognised body
#: segment a device's `L` is measured from.
_BODY_LAYER = {
    "sg13g2": PDK_ROLE_LAYERS["sg13g2"]["res_mark"],
    "sky130": PDK_ROLE_LAYERS["sky130"]["res_mark"],
}

#: The issue's reproduction: a 285.7um string over 8 units on ihp-sg13g2.
_REPRO = {
    "length_um": 35.7125,
    "width_um": 2.0,
    "num": 8,
    "rows": 8,
    "series": True,
    "snap": True,
    "dummy": 0,
}

#: What the reproduction reports: every unit 1nm short, so the chain is 4nm
#: short of `num x length_um`.
_REPRO_DRAWN = {
    "requested_um": 35.7125,
    "drawn_um": 35.712,
    "grid_um": 0.001,
    "requested_total_um": 285.7,
    "drawn_total_um": 285.696,
}


#: A spacing at which the single-row bodies of `_REPRO`'s length still split
#: across columns after the column pitch is rounded up onto the dbu (issue
#: #9076): at the 0.5um default every unit then draws alike.
_SPLITTING_SPACING_UM = 0.6


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Scrub PDK env vars and empty the host search space -- see test_gen.py."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    for variant in ("ihp-sg13g2", "sky130A"):
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


def _gen(tmp_path, pdk_root, tag, variant="ihp-sg13g2", **params):
    output = tmp_path / f"{tag}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(pdk_root)},
            "params": {"width_um": 2.0, "num": 8, "rows": 8, "dummy": 0, **params},
            "options": {"output": str(output), "cell_name": tag},
        }
    )
    return output, report


def _drawn_bodies_um(gds, layer):
    """Body length (um) of every resistor-ID body box on ``layer`` in
    ``gds`` -- the recognised resistive segment a device's ``L`` is measured
    from -- read back from the stream, sorted by position (left to right,
    then bottom to top), which is ``R<i>`` order in a single-row or
    one-unit-per-row layout."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    top = layout.top_cell()
    top.flatten(-1)
    shapes = top.shapes(layout.layer(*layer))
    boxes = sorted(
        (shape.box for shape in shapes.each()), key=lambda box: (box.left, box.bottom)
    )
    return [round((box.right - box.left) * layout.dbu, 9) for box in boxes]


def _fmt(value_um):
    return f"{value_um:.12g}um"


# --------------------------------------------------------------------------- #
# The issue's reproduction
# --------------------------------------------------------------------------- #


def test_issue_reproduction_reports_drawn_length_and_total(tmp_path, pdk_root):
    gds, report = _gen(tmp_path, pdk_root, "repro", **_REPRO)

    assert report["drc_hints"]["length_drawn"] == _REPRO_DRAWN
    assert report["drc_hints"]["snapped_to_grid"] is True
    assert _drawn_bodies_um(gds, _BODY_LAYER["sg13g2"]) == [35.712] * 8
    # The generic warning is replaced by one naming the same numbers.
    (warning,) = report["warnings"]
    assert "params.length_um=35.7125um" in warning
    assert "each of the 8 unit bodies is drawn 35.712um long" in warning
    assert (
        "the series chain of 8 totals 285.696um against the requested 285.7um"
        in warning
    )


def test_cli_reproduction(tmp_path, pdk_root, capsys):
    """The issue's `klt gen res_array ... --format json` command."""
    output = tmp_path / "r.gds"
    exit_code = main(
        [
            "gen",
            "res_array",
            "--pdk",
            "ihp-sg13g2",
            "--pdk-root",
            str(pdk_root),
            "--params",
            json.dumps(_REPRO),
            "--cell-name",
            "r",
            "--format",
            "json",
            "-o",
            str(output),
        ]
    )

    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["drc_hints"]["length_drawn"] == _REPRO_DRAWN
    assert _drawn_bodies_um(output, _BODY_LAYER["sg13g2"]) == [35.712] * 8


# --------------------------------------------------------------------------- #
# `drawn_um` is what the stream holds, unit by unit
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("series", [True, False])
@pytest.mark.parametrize("length_um", [35.7125, 10.0015])
def test_drawn_um_is_the_body_length_in_the_stream(
    tmp_path, pdk_root, length_um, series
):
    gds, report = _gen(
        tmp_path,
        pdk_root,
        f"readback-{series}-{length_um}",
        length_um=length_um,
        series=series,
    )

    record = report["drc_hints"]["length_drawn"]
    assert record["requested_um"] == length_um
    assert record["grid_um"] == report["dbu_um"] == 0.001
    assert _drawn_bodies_um(gds, _BODY_LAYER["sg13g2"]) == [record["drawn_um"]] * 8
    if series:
        assert record["requested_total_um"] == 8 * length_um
        assert record["drawn_total_um"] == 8 * record["drawn_um"]
    else:
        assert "requested_total_um" not in record
        assert "drawn_total_um" not in record


@pytest.mark.parametrize(
    ("length_um", "drawn_um"),
    [
        (10.0014, 10.001),
        (10.0015, 10.002),
        (10.0035, 10.004),
        (35.7125, 35.712),
    ],
)
def test_single_unit_rounds_as_the_issue_observed(
    tmp_path, pdk_root, length_um, drawn_um
):
    """The filer's single-unit readings: each body edge lands where
    `int(round(edge / dbu))` puts it, half-dbu ties included."""
    gds, report = _gen(tmp_path, pdk_root, "single", length_um=length_um, num=1, rows=1)

    assert report["drc_hints"]["length_drawn"] == {
        "requested_um": length_um,
        "drawn_um": drawn_um,
        "grid_um": 0.001,
    }
    assert _drawn_bodies_um(gds, _BODY_LAYER["sg13g2"]) == [drawn_um]


def test_units_in_different_columns_report_their_own_lengths(tmp_path, pdk_root):
    """A unit's body edges are rounded where its own column offset puts them
    on the grid, so the units of one array need not draw the same length.

    The column pitch is rounded up onto the dbu (issue #9076), so a request
    only splits where an edge's half-dbu tie falls the other way in another
    column; a 0.5um spacing no longer does (see
    ``test_the_default_spacing_draws_every_unit_alike``), a 0.6um one does."""
    gds, report = _gen(
        tmp_path,
        pdk_root,
        "columns",
        length_um=35.7125,
        spacing_um=_SPLITTING_SPACING_UM,
        rows=1,
        series=True,
    )

    record = report["drc_hints"]["length_drawn"]
    drawn = _drawn_bodies_um(gds, _BODY_LAYER["sg13g2"])
    assert sorted(set(drawn)) == [35.712, 35.713]
    assert record == {
        "requested_um": 35.7125,
        "drawn_units_um": drawn,
        "grid_um": 0.001,
        "requested_total_um": 285.7,
        "drawn_total_um": round(sum(drawn), 9),
    }
    (warning,) = report["warnings"]
    assert "the 8 unit bodies are drawn 35.712um to 35.713um long" in warning
    assert (
        f"totals {_fmt(record['drawn_total_um'])} against the requested 285.7um"
        in warning
    )


def test_drawn_total_follows_the_fold(tmp_path, pdk_root):
    """The same 8 units, folded two ways: one unit per row rounds every unit
    down, while the column offsets of a single row split them."""
    split = {**_REPRO, "spacing_um": _SPLITTING_SPACING_UM}
    gds8, by_column = _gen(tmp_path, pdk_root, "fold8", **split)
    gds1, by_row = _gen(tmp_path, pdk_root, "fold1", **{**split, "rows": 1})

    layer = _BODY_LAYER["sg13g2"]
    assert by_column["drc_hints"]["length_drawn"]["drawn_total_um"] == 285.696
    assert _drawn_bodies_um(gds8, layer) == [35.712] * 8
    # Two of the single row's eight bodies round up, so its chain is longer.
    drawn = _drawn_bodies_um(gds1, layer)
    assert sorted(set(drawn)) == [35.712, 35.713]
    assert by_row["drc_hints"]["length_drawn"]["drawn_total_um"] == round(sum(drawn), 9)
    assert round(sum(drawn), 9) == 285.698


def test_the_default_spacing_draws_every_unit_alike(tmp_path, pdk_root):
    """Rounding the column pitch up onto the dbu (issue #9076) puts every
    column on the grid, so the 0.5um default no longer splits the units of
    one row: the folds agree and the single warning still names the length."""
    gds, by_row = _gen(tmp_path, pdk_root, "alike", **{**_REPRO, "rows": 1})

    assert _drawn_bodies_um(gds, _BODY_LAYER["sg13g2"]) == [35.712] * 8
    assert by_row["drc_hints"]["length_drawn"] == _REPRO_DRAWN
    assert by_row["drc_hints"]["min_spacing_um"] == 0.5005
    (warning,) = by_row["warnings"]
    assert "each of the 8 unit bodies is drawn 35.712um long" in warning


# --------------------------------------------------------------------------- #
# Nothing to report: an on-grid length, and the #4666 snap
# --------------------------------------------------------------------------- #


def test_on_dbu_length_reports_nothing(tmp_path, pdk_root):
    _, report = _gen(tmp_path, pdk_root, "ondbu", length_um=35.712)

    assert "length_drawn" not in report["drc_hints"]
    assert report["drc_hints"]["snapped_to_grid"] is False
    assert report["warnings"] == []


@pytest.mark.parametrize("rounded", [{"width_um": 2.0005}, {"spacing_um": 0.5005}])
def test_generic_warning_stays_for_a_rounded_width_or_spacing(
    tmp_path, pdk_root, rounded
):
    _, report = _gen(tmp_path, pdk_root, "other", length_um=35.712, **rounded)

    assert "length_drawn" not in report["drc_hints"]
    assert report["drc_hints"]["snapped_to_grid"] is True
    assert report["warnings"] == [_GENERIC_GRID_WARNING]


def test_generic_warning_stays_alongside_when_width_also_rounds(tmp_path, pdk_root):
    _, length_only = _gen(tmp_path, pdk_root, "length", **_REPRO)
    _, both = _gen(tmp_path, pdk_root, "both", **{**_REPRO, "width_um": 2.0005})

    assert _GENERIC_GRID_WARNING not in length_only["warnings"]
    assert both["warnings"] == [_GENERIC_GRID_WARNING, *length_only["warnings"]]
    assert both["drc_hints"]["length_drawn"] == _REPRO_DRAWN


def test_sky130_snap_to_an_on_dbu_length_adds_no_record(tmp_path, pdk_root):
    _, report = _gen(
        tmp_path, pdk_root, "sky", variant="sky130A", length_um=3.343, rows=1
    )

    assert report["drc_hints"]["length_snap"]["realised_um"] == 3.345
    assert "length_drawn" not in report["drc_hints"]
    assert report["drc_hints"]["snapped_to_grid"] is False
    (warning,) = report["warnings"]
    assert "was drawn as 3.345um" in warning


def test_sky130_snap_false_off_dbu_length_reports_both_roundings(tmp_path, pdk_root):
    gds, report = _gen(
        tmp_path,
        pdk_root,
        "skyverb",
        variant="sky130A",
        length_um=3.3435,
        snap=False,
    )

    record = report["drc_hints"]["length_drawn"]
    assert record == {
        "requested_um": 3.3435,
        "drawn_um": 3.344,
        "grid_um": 0.001,
    }
    assert _drawn_bodies_um(gds, _BODY_LAYER["sky130"]) == [3.344] * 8
    # The #2933 manufacturing-grid advisory is unchanged.
    (mfg,) = [w for w in report["warnings"] if "manufacturing grid" in w]
    assert "params.length_um=3.3435um" in mfg


@pytest.mark.parametrize("rows", [1, 8])
def test_metal_level_resistor_reports_its_drawn_bodies(tmp_path, pdk_root, rows):
    """A `metal_level` resistor takes the same code path: one row splits the
    units across columns, one unit per row keeps them alike."""
    gds, report = _gen(
        tmp_path,
        pdk_root,
        f"met{rows}",
        variant="sky130A",
        length_um=3.3435,
        width_um=1.0,
        spacing_um=_SPLITTING_SPACING_UM,
        metal_level=1,
        series=True,
        rows=rows,
    )

    record = report["drc_hints"]["length_drawn"]
    drawn = _drawn_bodies_um(gds, _metal_res_layers("sky130", 1)["marker"])
    assert len(set(drawn)) == (2 if rows == 1 else 1)
    assert record.get("drawn_units_um", [record.get("drawn_um")] * 8) == drawn
    assert record["drawn_total_um"] == round(sum(drawn), 9)


# --------------------------------------------------------------------------- #
# The reference docs state the record
# --------------------------------------------------------------------------- #


def test_docs_gen_md_documents_length_drawn():
    """`docs/cli/gen.md` names the record in the `res_array` section and
    lists its fields in the `drc_hints` table -- the same
    docs-next-to-the-behaviour discipline `test_gen.py` enforces for
    `res_array`'s width floor."""
    from pathlib import Path

    doc = (Path(__file__).resolve().parents[1] / "docs" / "cli" / "gen.md").read_text(
        encoding="utf-8"
    )
    section = doc.split("### `res_array`")[1].split("### `cap_array`")[0]
    assert "`drc_hints.length_drawn`" in section
    assert "285.696" in section
    row = next(line for line in doc.splitlines() if line.startswith("| `length_drawn`"))
    for field in (
        "requested_um",
        "drawn_um",
        "grid_um",
        "requested_total_um",
        "drawn_total_um",
        "drawn_units_um",
    ):
        assert f"`{field}`" in row
