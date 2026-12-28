"""Claims ``klt chip check`` must not accept without evidence (issue #11567).

Each case damages one view or field of the fabricated ``gf180mcuD`` library of
``tests/helpers/io_library_fixtures.py`` and expects a finding or a refusal.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.io_library_fixtures import MET3, codes, lef_text, one
from helpers.io_library_fixtures import mini as mini
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import chip_check, io_library, io_library_shapes, io_library_views
from klayout_tools.cli import main
from klayout_tools.io_library import IoLibraryError

pytestmark = pytest.mark.usefixtures("pdk_isolation")

DESIGN_NOTE = (
    Path(__file__).resolve().parents[1] / "docs" / "design" / "chip-assembly.md"
)


def _rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, old
    path.write_text(text.replace(old, new))


def _lef(parts, name: str) -> Path:
    return parts["lib"] / "lef" / f"{name}.lef"


def _liberty(parts) -> Path:
    return parts["lib"] / "lib" / "mini_io__tt_025C_3v30.lib"


def test_feed_needs_no_label_layer_but_a_severed_path_still_fails(mini):
    root, parts, desc = mini
    layer_map = parts["lib"].parents[1] / "libs.tech/klayout/tech/gf180mcu.map"
    text = layer_map.read_text()
    layer_map.write_text(
        "".join(
            line
            for line in text.splitlines(keepends=True)
            if not (line.split()[0] in ("Metal2", "NAME") and "36 10" in line)
        )
    )
    assert codes(io_library.load_io_library(desc)) == []

    gds = str(parts["lib"] / "gds" / "mini_io.gds")
    layout = kdb.Layout()
    layout.read(gds)
    layout.cell("mini__pwr").shapes(layout.find_layer(38, 0)).clear()
    layout.write(gds)
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.feed_not_in_stream"]


def test_feed_on_a_layer_that_is_no_conductor_is_reported(mini):
    _, parts, desc = mini
    _rewrite(_lef(parts, "mini__pwr"), "LAYER Metal2", "LAYER Poly2")
    finding = one(io_library.load_io_library(desc), "chip.feed_not_in_stream")
    assert "Poly2 is not a PDK conductor" in finding["message"]


def test_joins_on_a_signal_pad_are_checked_against_the_stream(mini):
    _, _, desc = mini
    desc["cells"] = [desc["cells"][0], desc["cells"][2]]
    desc["cells"][0]["joins"] = ["DVDD", "VDD"]
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.joins_not_in_stream"]


def test_breaker_keeping_a_split_rail_fails(mini):
    _, parts, desc = mini
    _rewrite(
        _lef(parts, "mini__brk"),
        "RECT 0 246 5 253 ;",
        "RECT 0 246 2 253 ;\n      RECT 3 246 5 253 ;",
    )
    gds = str(parts["lib"] / "gds" / "mini_io.gds")
    layout = kdb.Layout()
    layout.read(gds)
    brk = layout.cell("mini__brk")
    index = layout.find_layer(*MET3)
    brk.shapes(index).clear()
    brk.shapes(index).insert(kdb.Box(0, 246000, 2000, 253000))
    brk.shapes(index).insert(kdb.Box(3000, 246000, 5000, 253000))
    layout.write(gds)
    finding = one(io_library.load_io_library(desc), "chip.breaker_rail_mismatch")
    assert "no metal-and-via path" in finding["message"]


L_SHAPE = "POLYGON 7.5 2 67.5 2 67.5 4 9.5 4 9.5 62 7.5 62 ;"  # 2 um arms, 60 um extent


def test_an_l_shaped_polygon_is_not_a_bond_landing(mini):
    _, parts, desc = mini
    _rewrite(_lef(parts, "mini__pad"), "RECT 7.5 2 67.5 62 ;", L_SHAPE)
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.pad_access_ambiguous"]
    assert "bond_center_um" not in result["io_library"]["cells"][0]


def test_pin_shapes_keep_the_outline():
    lef = lef_text("m", 75, [("P", "INOUT", "SIGNAL", [("Metal5", (0, 0, 1, 1))])])
    square = lef.replace("RECT 0 0 1 1 ;", "POLYGON 0 0 50 0 50 50 0 50 ;")
    assert io_library_shapes.pin_shapes(square)["m"]["P"] == [
        {"layer": "Metal5", "bbox_um": [0, 0, 50, 50], "rectangle": True}
    ]
    bent = lef.replace("RECT 0 0 1 1 ;", L_SHAPE)
    shapes = io_library_shapes.pin_shapes(bent)["m"]["P"]
    assert [s["bbox_um"] for s in shapes] == [[7.5, 2, 67.5, 4], [7.5, 4, 9.5, 62]]
    assert not any(s["rectangle"] for s in shapes)
    slanted = lef.replace("RECT 0 0 1 1 ;", "POLYGON 0 0 50 0 0 50 ;")
    assert io_library_shapes.pin_shapes(slanted)["m"]["P"] == []


def test_a_pad_macro_with_no_pins_fails(mini):
    _, parts, desc = mini
    _lef(parts, "mini__pad").write_text(lef_text("mini__pad", 75, []))
    desc["cells"][0] = {"name": "mini__pad", "role": "signal_bidir"} | {
        "pad_terminal": "PAD"
    }
    result = io_library.load_io_library(desc)
    assert "chip.pad_terminal_unknown" in codes(result)


@pytest.mark.parametrize("unit", ["1e999A", "1uFA", "0uA", "1u"])
def test_a_bad_current_unit_is_refused(unit):
    with pytest.raises(IoLibraryError, match="current_unit"):
        io_library_views.current_unit_amps(unit, "x.lib")


@pytest.mark.parametrize("raw", ["inf", "nan", "1e999"])
def test_a_non_finite_drive_current_is_no_limit(mini, raw):
    _, parts, desc = mini
    _rewrite(_liberty(parts), "24000.000000", raw)
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.pad_current_liberty_mismatch"]
    assert result["io_library"]["cells"][0]["pad_current"] is None


def test_rail_views_are_reconciled(mini):
    _, parts, desc = mini
    _rewrite(
        _liberty(parts),
        'current_unit : "1uA";\n',
        'current_unit : "1uA";\n  power_supply () { power_rail(WRONG, 3.3); }\n',
    )
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.rail_unknown"] * 4

    _rewrite(
        _liberty(parts),
        "power_rail(WRONG, 3.3);",
        "".join(f'power_rail("{r}", 3.3); ' for r in desc["rail_roles"]),
    )
    assert codes(io_library.load_io_library(desc)) == []

    _rewrite(
        _lef(parts, "mini__pad"),
        "  PIN VDD\n    DIRECTION INOUT ;\n    USE POWER ;",
        "  PIN VDD\n    DIRECTION INOUT ;\n    USE SIGNAL ;",
    )
    finding = one(io_library.load_io_library(desc), "chip.rail_role_mismatch")
    assert "USE SIGNAL" in finding["message"]


def test_a_rail_the_description_omits_fails(mini):
    _, _, desc = mini
    del desc["rail_roles"]["DVSS"]
    desc["cells"][3]["breaks"].remove("DVSS")
    result = io_library.load_io_library(desc)
    assert set(codes(result)) == {"chip.rail_unknown"}
    assert {f["subjects"][1]["name"] for f in result["findings"]} == {"DVSS"}


def test_declared_label_layers_must_carry_the_terminals(mini):
    _, _, desc = mini
    desc["pad_label"], desc["core_label"] = [81, 10], [36, 10]
    desc["cells"] = desc["cells"][:1]
    desc.pop("filler_policy")
    assert "chip.label_not_in_stream" not in codes(io_library.load_io_library(desc))
    desc["pad_label"], desc["core_label"] = [999, 123], [999, 124]
    result = io_library.load_io_library(desc)
    missing = [
        f["subjects"][1]["name"]
        for f in result["findings"]
        if f["code"] == "chip.label_not_in_stream"
    ]
    assert missing == ["PAD", "A", "Y"]


@pytest.mark.parametrize(
    "path, value",
    [
        (("cells", 0, "role"), ["filler"]),
        (("source", "kind"), ["stream"]),
        (("rail_roles", "VDD"), ["power"]),
        (("cells", 0, "esd"), {}),
        (("cells", 0, "modes"), False),
        (("cells", 0, "modes", "signal_bidir", "ties"), []),
        (("cells", 0, "core_terminals"), None),
        (("cells", 2, "pad_current"), None),
        (("pdk",), None),
        (("unused_cell",), None),
    ],
)
def test_a_supplied_value_that_breaks_the_schema_is_refused(mini, path, value):
    _, _, desc = mini
    target = desc
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(IoLibraryError):
        io_library.validate_io_library(desc)


def test_a_cell_without_a_lef_size_fails_in_both_renderers(mini, tmp_path, capsys):
    _, parts, desc = mini
    _rewrite(_lef(parts, "mini__fill"), "  SIZE 10 BY 350 ;\n", "")
    document = tmp_path / "mini_io.json"
    document.write_text(json.dumps(desc))
    assert main(["chip", "check", str(document)]) == 3
    out = capsys.readouterr().out
    assert "chip.cell_size_missing" in out and "no LEF size" in out


@pytest.mark.parametrize("name", ["check.json", "other.json"])
def test_the_report_never_overwrites_an_input(mini, tmp_path, capsys, name):
    _, _, desc = mini
    document = tmp_path / name
    document.write_text(json.dumps(desc))
    if name != "check.json":
        (tmp_path / "check.json").symlink_to(document)
    before = document.read_bytes()
    assert main(["chip", "check", str(document), "-o", str(tmp_path)]) == 1
    assert "refusing to write" in capsys.readouterr().err
    assert document.read_bytes() == before


def test_stream_source_and_pdk_override_are_reported_as_resolved(mini, tmp_path):
    root, parts, desc = mini
    lib = parts["lib"]
    desc["source"] = {
        "kind": "stream",
        "gds_path": str(lib / "gds" / "mini_io.gds"),
        "lef_paths": [str(p) for p in sorted((lib / "lef").glob("*.lef"))],
        "liberty_paths": [str(_liberty(parts))],
    }
    desc["pdk"] = {"variant": "unused_variant", "root": root}
    result = io_library.load_io_library(desc, pdk_variant="gf180mcuD")
    block = result["io_library"]
    assert block["pdk"] == {"variant": "gf180mcuD"}
    assert block["source"]["gds_path"] == "mini_io.gds"
    assert root not in json.dumps(block)


@pytest.mark.parametrize("passing", [True, False])
def test_emitted_envelope_validates_against_the_design_schema(mini, tmp_path, passing):
    jsonschema = pytest.importorskip("jsonschema")
    _, _, desc = mini
    if not passing:
        desc["unused_cell"] = "mini__fill"
    document = tmp_path / "mini_io.json"
    document.write_text(json.dumps(desc))
    report = chip_check.check_io_library(str(document))
    assert report["status"] == ("pass" if passing else "fail")
    blocks = re.findall(r"```json\n(.*?)```", DESIGN_NOTE.read_text(), re.S)
    schema = next(
        b for b in map(json.loads, blocks) if b.get("title") == "klt chip result"
    )
    jsonschema.Draft202012Validator(schema).validate(report)
    cell = report["stage_result"]["io_library"]["cells"][0]
    assert cell["pad_terminal"] == "PAD"
