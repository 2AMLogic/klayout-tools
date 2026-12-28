"""The ``klt.io_library/1`` loader on a miniature ``gf180mcuD`` install with
real LEF, Liberty and GDS views (issue #11567).

Fabricated through the shared ``pdk_isolation`` fixture, so the host's real
PDK never leaks in: ``tests/helpers/io_library_fixtures.py`` builds the
four-cell library ``mini_io``. Each test asserts one acceptance criterion of
design note section 12 row 2a on the description's own claims, or one
refusal. Source resolution and the conductor model are
``tests/test_io_library_sources.py``; the real ``gf180mcu_fd_io`` acceptance
run is ``tests/test_chip_check_gf180mcu.py``.
"""

from __future__ import annotations

import json

import pytest

from helpers.io_library_fixtures import (
    MET5,
    RAILS,
    VIA2,
    VIA3,
    codes,
    description,
    lef_text,
    liberty_text,
    mini_library,
    one,
    rail_pin,
    stripe,
)
from helpers.io_library_fixtures import mini as mini
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import io_library
from klayout_tools.io_library import IoLibraryError


def test_load_passes_and_reports_lef_liberty_and_stream_facts(mini):
    root, _, desc = mini
    result = io_library.load_io_library(desc, description_path=__file__)
    assert result["findings"] == []
    assert [c["status"] for c in result["checks"]] == ["pass"] * len(io_library.CHECKS)
    assert [c["name"] for c in result["checks"]] == [
        name for name, _ in io_library.CHECKS
    ]
    assert result["pdk"]["variant"] == "gf180mcuD"
    assert [i["role"] for i in result["inputs"]] == [
        "io_library",
        "lef",
        "lef",
        "lef",
        "lef",
        "lef",
        "liberty",
        "gds",
    ]
    assert all(i["content_hash"].startswith("sha256:") for i in result["inputs"])
    assert all(
        i["scope"] == "external" and i["path"] is None for i in result["inputs"][1:]
    )
    assert result["inputs"][0]["scope"] == "repo"

    lib = result["io_library"]
    assert lib["schema_version"] == 1 and lib["name"] == "mini_io"
    assert lib["source"] == {"kind": "pdk_library", "library": "mini_io"}
    assert lib["pdk"] == {"variant": "gf180mcuD"}
    pad, pwr, fill, brk = lib["cells"]
    assert pad["size_um"] == [75.0, 350.0] and pad["site"] == "GF_IO_Site"
    assert pad["symmetry"] == ["X", "Y", "R90"]
    assert {"A", "CS"} & {p["name"] for p in pad["pins"]} == {"A"}
    assert next(p for p in pad["pins"] if p["name"] == "A") == {
        "name": "A",
        "direction": "INPUT",
        "use": "SIGNAL",
    }
    assert pad["bond_landing_um"] == [7.5, 2.0, 67.5, 62.0]
    assert pad["bond_center_um"] == [37.5, 32.0] and pad["bond_layer"] == "Metal5"
    assert pad["core_terminals"] == [
        {
            "name": "A",
            "direction": "INPUT",
            "layer": "Metal2",
            "access_um": [69.4, 264.31, 69.78, 350.0],
        },
        {
            "name": "Y",
            "direction": "OUTPUT",
            "layer": "Metal2",
            "access_um": [70.86, 319.75, 71.24, 350.0],
        },
    ]
    assert pad["pad_current"] == {
        "value_ma": 24.0,
        "source": "liberty",
        "limit_kind": "liberty_drive_current",
        "corner": "tt_025C_3v30",
    }
    assert pad["esd"] == {"structures": ["mini_esd"], "rating": None}
    assert pwr["feeds"] == "DVDD" and pwr["joins"] == ["DVDD", "VDD"]
    assert pwr["pad_current"] is None  # drive_current 0: no usable limit
    assert pwr["bond_center_um"] == [37.5, 32.0]
    assert fill["size_um"] == [10.0, 350.0] and "pad_current" not in fill
    assert brk["breaks"] == ["DVDD", "DVSS", "VDD"] and brk["keeps"] == ["VSS"]
    assert "core_terminals" not in fill and "bond_landing_um" not in fill
    assert root not in json.dumps(
        result["io_library"]
    )  # the report block carries no paths


def test_cell_with_no_lef_macro_fails_naming_it(mini):
    _, _, desc = mini
    desc["cells"].append(
        {"name": "mini__ghost", "role": "filler", "esd": {"structures": []}}
    )
    result = io_library.load_io_library(desc)
    ghost = one(result, "chip.cell_lef_missing")
    assert ghost["subjects"] == [{"kind": "cell", "name": "mini__ghost"}]
    assert "mini__ghost" in ghost["message"]
    assert one(result, "chip.cell_gds_missing")["subjects"][0]["name"] == "mini__ghost"
    assert result["io_library"]["cells"][-1]["size_um"] is None
    assert result["io_library"]["cells"][-1]["pins"] == []
    assert {c["name"] for c in result["checks"] if c["status"] == "fail"} == {
        "lef_macro"
    }


def test_core_terminal_that_is_not_a_signal_pin_fails_naming_cell_and_pin(mini):
    _, _, desc = mini
    desc["cells"][0]["core_terminals"] = ["A", "DVDD", "NOPE"]
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.core_terminal_not_signal"] * 2
    first, second = result["findings"]
    assert first["subjects"] == [
        {"kind": "cell", "name": "mini__pad"},
        {"kind": "pin", "name": "DVDD"},
    ]
    assert "USE POWER" in first["message"]
    assert (
        second["subjects"][1]["name"] == "NOPE" and "not a LEF pin" in second["message"]
    )
    assert [c["name"] for c in result["io_library"]["cells"][0]["core_terminals"]] == [
        "A"
    ]


@pytest.mark.parametrize(
    "min_side, rects, why", [(100, 0, "0 rectangles"), (20, 2, "2 rectangles")]
)
def test_landing_rule_matching_none_or_two_fails_naming_the_cell(
    mini, tmp_path, min_side, rects, why
):
    root, parts, desc = mini
    import klayout.db as kdb

    if rects == 2:  # a second >= 20 um Metal5 rectangle on PAD, in both views
        pad_lef = parts["lib"] / "lef" / "mini__pad.lef"
        pad_lef.write_text(
            pad_lef.read_text().replace(
                "      RECT 7.5 2 67.5 62 ;\n",
                "      RECT 7.5 2 67.5 62 ;\n      RECT 7.5 70 67.5 92 ;\n",
            )
        )
        layout = parts["layout"]
        layout.cell("mini__pad").shapes(layout.find_layer(*MET5)).insert(
            kdb.Box(7500, 70000, 67500, 92000)
        )
        layout.write(str(parts["lib"] / "gds" / "mini_io.gds"))
    desc["cells"][0]["bond_landing"] = {"layer": "Metal5", "min_side_um": min_side}
    result = io_library.load_io_library(desc)
    ambiguous = one(result, "chip.pad_access_ambiguous")
    assert ambiguous["subjects"] == [
        {"kind": "cell", "name": "mini__pad"},
        {"kind": "pin", "name": "PAD"},
    ]
    assert f"matches {why}" in ambiguous["message"]
    assert "bond_landing_um" not in result["io_library"]["cells"][0]
    # The library-wide default still selects the supply pad's landing.
    assert result["io_library"]["cells"][1]["bond_landing_um"] == [7.5, 2.0, 67.5, 62.0]


def test_core_terminal_with_no_rectangle_on_the_core_edge_is_ambiguous(mini):
    _, parts, desc = mini
    pad_lef = parts["lib"] / "lef" / "mini__pad.lef"
    pad_lef.write_text(
        pad_lef.read_text().replace(
            "RECT 69.4 264.31 69.78 350 ;", "RECT 69.4 264.31 69.78 300 ;"
        )
    )
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.pad_access_ambiguous")
    assert "core terminal 'A'" in finding["message"] and "y = 350" in finding["message"]
    assert [c["name"] for c in result["io_library"]["cells"][0]["core_terminals"]] == [
        "Y"
    ]


def test_pad_terminal_that_is_no_lef_pin_fails_naming_cell_and_pin(mini):
    _, _, desc = mini
    desc["cells"][0]["pad_terminal"] = "LAND"
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.pad_terminal_unknown")
    assert finding["subjects"] == [
        {"kind": "cell", "name": "mini__pad"},
        {"kind": "pin", "name": "LAND"},
    ]
    assert result["io_library"]["cells"][0]["pad_current"] is None


def test_joins_the_stream_does_not_show_fail(mini):
    _, parts, desc = mini
    desc["cells"][1]["joins"] = ["DVDD", "DVSS"]
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.joins_not_in_stream")
    assert finding["subjects"] == [
        {"kind": "cell", "name": "mini__pwr"},
        {"kind": "pin", "name": "DVDD"},
        {"kind": "pin", "name": "DVSS"},
    ]
    assert "each rail is a separate net" in finding["message"]
    assert result["io_library"]["cells"][1]["joins"] == ["DVDD", "DVSS"]


def test_joins_with_a_severed_strap_fail_and_a_repaired_one_pass(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    desc = description(root)

    layout = parts["layout"]
    pwr = layout.cell("mini__pwr")
    # Remove the via that lands the strap on the VDD stripe: VDD becomes its
    # own net (DVDD is also the landing, which the strap still reaches).
    vias = pwr.shapes(layout.find_layer(*VIA3))
    for shape in list(vias.each()):
        if shape.box.bottom > 250000:
            vias.erase(shape)
    layout.write(str(parts["lib"] / "gds" / "mini_io.gds"))
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.joins_not_in_stream")
    assert finding["subjects"][0] == {"kind": "cell", "name": "mini__pwr"}
    # The pad landing still reaches DVDD, so the feed itself is fine.
    assert "chip.feed_not_in_stream" not in codes(result)


def test_feed_the_stream_does_not_show_fails(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    desc = description(root)
    layout = parts["layout"]
    pwr = layout.cell("mini__pwr")
    vias = pwr.shapes(layout.find_layer(*VIA2))
    for shape in list(vias.each()):
        vias.erase(shape)  # the core-edge access no longer reaches the DVDD stripe
    layout.write(str(parts["lib"] / "gds" / "mini_io.gds"))
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.feed_not_in_stream")
    assert finding["subjects"] == [
        {"kind": "cell", "name": "mini__pwr"},
        {"kind": "pin", "name": "DVDD"},
    ]
    assert "chip.joins_not_in_stream" not in codes(result)


def test_liberty_current_the_file_does_not_carry_fails_naming_the_cell(mini):
    _, _, desc = mini
    desc["cells"][0]["pad_current"]["value"] = 25
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.pad_current_liberty_mismatch")
    assert finding["subjects"] == [
        {"kind": "cell", "name": "mini__pad"},
        {"kind": "pin", "name": "PAD"},
    ]
    assert "25.0 mA" in finding["message"] and "24.0 mA" in finding["message"]
    assert result["io_library"]["cells"][0]["pad_current"]["value_ma"] == 24.0


def test_liberty_current_absent_from_the_file_fails(mini):
    _, parts, desc = mini
    lib = parts["lib"] / "lib" / "mini_io__tt_025C_3v30.lib"
    lib.write_text(
        liberty_text("  cell(mini__pad) { pin(PAD) { drive_current : 0; } }\n")
    )
    result = io_library.load_io_library(desc)
    assert (
        "absent or not positive"
        in one(result, "chip.pad_current_liberty_mismatch")["message"]
    )
    assert result["io_library"]["cells"][0]["pad_current"] is None


def test_curated_current_is_reported_with_its_citation_over_liberty(mini):
    _, _, desc = mini
    desc["cells"][0]["pad_current"] = {
        "value": 30,
        "source": "curated",
        "citation": "DRM table 4",
    }
    result = io_library.load_io_library(desc)
    assert result["findings"] == []
    assert result["io_library"]["cells"][0]["pad_current"] == {
        "value_ma": 30.0,
        "source": "curated",
        "limit_kind": "curated",
        "citation": "DRM table 4",
    }


def test_without_a_liberty_current_nothing_is_read_and_every_limit_is_null(mini):
    _, _, desc = mini
    del desc["cells"][0]["pad_current"]
    result = io_library.load_io_library(desc)
    assert result["findings"] == []
    assert all(i["role"] != "liberty" for i in result["inputs"])
    assert all(
        "pad_current" not in c or c["pad_current"] is None
        for c in result["io_library"]["cells"]
    )


def test_esd_structure_not_under_the_cell_fails_naming_cell_and_structure(mini):
    _, _, desc = mini
    desc["cells"][2]["esd"]["structures"] = ["mini_esd"]
    desc["cells"][0]["esd"]["structures"] = ["mini_esd", "mini_esd_clamp"]
    result = io_library.load_io_library(desc)
    assert codes(result) == ["chip.esd_structure_not_in_stream"] * 2
    assert result["findings"][0]["subjects"] == [{"kind": "cell", "name": "mini__pad"}]
    assert "'mini_esd_clamp'" in result["findings"][0]["message"]
    assert result["findings"][1]["subjects"] == [{"kind": "cell", "name": "mini__fill"}]


def test_mode_naming_a_terminal_outside_core_terminals_fails(mini):
    _, _, desc = mini
    desc["cells"][0]["modes"]["signal_bidir"] = {
        "data_terminal": "A",
        "ties": {"OE": "1"},
    }
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.mode_terminal_unknown")
    assert finding["subjects"] == [
        {"kind": "cell", "name": "mini__pad"},
        {"kind": "pin", "name": "OE"},
    ]
    assert "mode 'signal_bidir'" in finding["message"]


def test_rail_claims(mini):
    _, _, desc = mini
    desc["rail_roles"]["VDD"] = "ground"
    desc["cells"][1]["feeds"] = "DVSS"
    result = io_library.load_io_library(desc)
    mismatch = [f for f in result["findings"] if f["code"] == "chip.rail_role_mismatch"]
    assert {f["subjects"][0]["name"] for f in mismatch} == {"mini__pad", "mini__fill"}
    invalid = one(result, "chip.feed_rail_invalid")
    assert (
        "rail_roles.DVSS is 'ground' but the cell's role is 'power'"
        in invalid["message"]
    )
    assert invalid["subjects"] == [
        {"kind": "cell", "name": "mini__pwr"},
        {"kind": "pin", "name": "DVSS"},
    ]


def test_rail_roles_key_no_cell_declares_fails(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    desc = description(root)
    desc["rail_roles"]["VDD"] = "power"
    for cell in desc["cells"]:
        cell.pop("joins", None)
        cell["esd"]["structures"] = []
    desc["cells"] = [c for c in desc["cells"] if c["name"] == "mini__brk"]
    desc["cells"][0]["breaks"] = ["DVSS"]
    result = io_library.load_io_library(desc)
    unknown = [f for f in result["findings"] if f["code"] == "chip.rail_unknown"]
    assert {f["subjects"][0]["name"] for f in unknown} == {"DVDD", "DVSS", "VDD"}
    assert all("not a POWER or GROUND LEF pin" in f["message"] for f in unknown)


def test_breaker_breaks_and_keeps_are_verified_against_the_lef(mini):
    root, _, _ = mini
    desc = description(root)
    desc["cells"][3]["keeps"] = ["VSS", "VDD"]
    desc["cells"][3]["breaks"] = ["DVDD", "DVSS"]
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.breaker_rail_mismatch")
    assert finding["subjects"][0] == {"kind": "cell", "name": "mini__brk"}
    assert "'VDD' does not cross" in finding["message"]

    desc = description(root)
    desc["cells"][3]["breaks"] = ["DVDD", "DVSS"]
    result = io_library.load_io_library(desc)
    assert "unclassified: 'VDD'" in one(result, "chip.breaker_rail_mismatch")["message"]


def test_supply_pad_without_a_reaching_feed_rail_is_ambiguous(mini):
    _, parts, desc = mini
    lef = parts["lib"] / "lef" / "mini__pwr.lef"
    lef.write_text(
        lef.read_text().replace("RECT 30 200 36 350 ;", "RECT 30 200 36 340 ;")
    )
    result = io_library.load_io_library(desc)
    finding = one(result, "chip.pad_access_ambiguous")
    assert "fed rail 'DVDD'" in finding["message"]
    assert finding["subjects"] == [
        {"kind": "cell", "name": "mini__pwr"},
        {"kind": "pin", "name": "DVDD"},
    ]


def test_supply_pad_with_no_feeds_fails(mini):
    _, _, desc = mini
    del desc["cells"][1]["feeds"]
    result = io_library.load_io_library(desc)
    assert "names no feeds rail" in one(result, "chip.feed_rail_invalid")["message"]


def test_library_policy_findings(mini):
    _, _, desc = mini
    desc["unused_cell"] = "mini__fill"
    desc["filler_policy"]["order"] = ["mini__fill", "mini__pad"]
    result = io_library.load_io_library(desc)
    assert one(result, "chip.unused_cell_invalid")["subjects"] == [
        {"kind": "cell", "name": "mini__fill"}
    ]
    assert one(result, "chip.filler_policy_invalid")["subjects"] == [
        {"kind": "cell", "name": "mini__pad"}
    ]


def test_filler_order_must_be_widest_first(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    desc = description(root)

    layout = parts["layout"]
    (parts["lib"] / "lef" / "mini__fill2.lef").write_text(
        lef_text("mini__fill2", 2, [rail_pin(r, 2) for r in RAILS])
    )
    cell = layout.create_cell("mini__fill2")
    for rail in RAILS:
        stripe(layout, cell, rail, 2, 1)
    layout.write(str(parts["lib"] / "gds" / "mini_io.gds"))
    desc["cells"].insert(
        3, {"name": "mini__fill2", "role": "filler", "esd": {"structures": []}}
    )
    desc["filler_policy"]["order"] = ["mini__fill2", "mini__fill"]
    finding = one(io_library.load_io_library(desc), "chip.filler_policy_invalid")
    assert "not widest first" in finding["message"]
    desc["filler_policy"]["order"] = ["mini__fill", "mini__fill2"]
    assert io_library.load_io_library(desc)["findings"] == []


def test_two_liberty_corners_in_one_description_is_an_error(mini):
    _, _, desc = mini
    desc["cells"][1]["pad_current"] = {
        "value": 1,
        "source": "liberty",
        "corner": "ss_125C_4v50",
    }
    with pytest.raises(
        IoLibraryError, match="several corners.*ss_125C_4v50, tt_025C_3v30"
    ):
        io_library.load_io_library(desc)
