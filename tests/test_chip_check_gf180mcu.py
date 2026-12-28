"""``klt chip check`` on the shipped ``gf180mcu_fd_io`` description against a
real ``gf180mcuD`` install (issue #11567): the acceptance criteria of
``docs/design/chip-assembly.md`` section 12, row 2a, end to end.

Skipped when no ``gf180mcuD`` install resolves (``--pdk-root``/``$PDK_ROOT``
or the usual search roots). Everything else the stage does is covered on a
fabricated install by ``tests/test_io_library.py`` and
``tests/test_chip_check_cli.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from klayout_tools import chip_check, io_library
from klayout_tools.cli import main
from klayout_tools.pdk import PdkNotFoundError, find_pdk


def _has_fd_io() -> bool:
    try:
        info = find_pdk(variant="gf180mcuD")
    except PdkNotFoundError:
        return False
    libs_ref = info["assets"].get("libs_ref")
    return bool(libs_ref) and os.path.isdir(
        os.path.join(libs_ref, "gf180mcu_fd_io", "lef")
    )


pytestmark = pytest.mark.skipif(
    not _has_fd_io(), reason="needs a gf180mcuD install with libs.ref/gf180mcu_fd_io"
)


@pytest.fixture(scope="module")
def report() -> dict:
    return chip_check.check_io_library("gf180mcu_fd_io")


def _cells(report: dict) -> dict[str, dict]:
    return {
        cell["name"]: cell for cell in report["stage_result"]["io_library"]["cells"]
    }


def test_every_claim_of_the_shipped_description_holds(report):
    assert report["findings"] == []
    assert report["status"] == "pass" and report["stage"] == "check"
    assert report["chip"] == "gf180mcu_fd_io"
    assert all(check["status"] == "pass" for check in report["stage_result"]["checks"])
    assert report["provenance"]["pdk"]["name"] == "gf180mcuD"
    assert report["provenance"]["deck"] is None
    assert report["inputs"][0]["scope"] == "repo"
    assert report["inputs"][0]["path"] == "data/io_libraries/gf180mcu_fd_io.json"
    assert all(entry["scope"] == "external" for entry in report["inputs"][1:])
    assert {entry["role"] for entry in report["inputs"]} == {
        "io_library",
        "lef",
        "liberty",
        "gds",
    }
    assert [e["name"] for e in report["inputs"] if e["role"] == "liberty"] == [
        "gf180mcu_fd_io__tt_025C_3v30.lib"
    ]


def test_fourteen_cells_with_lef_derived_sizes_and_pins(report):
    cells = _cells(report)
    assert len(cells) == 14
    assert len(report["stage_result"]["io_library"]["cells"]) == 14
    for name, cell in cells.items():
        if name.endswith("__cor"):
            assert cell["size_um"] == [355.0, 355.0] and cell["site"] == "GF_COR_Site"
        elif name.endswith("__fill10"):
            assert cell["size_um"] == [10.0, 350.0]
        elif name.endswith("__fill5"):
            assert cell["size_um"] == [5.0, 350.0]
        elif name.endswith("__fill1"):
            assert cell["size_um"] == [1.0, 350.0]
        elif name.endswith("__fillnc"):
            assert cell["size_um"] == [0.1, 350.0]
        elif name.endswith("__brk5"):
            assert cell["size_um"] == [5.0, 350.0]
        elif name.endswith("__brk2"):
            assert cell["size_um"] == [2.0, 350.0]
        else:
            assert cell["size_um"] == [75.0, 350.0] and cell["site"] == "GF_IO_Site", (
                name
            )
        assert cell["symmetry"] == ["X", "Y", "R90"]
        assert cell["pins"], name
    pads = cells["gf180mcu_fd_io__bi_24t"]["pins"]
    assert {"name": "A", "direction": "INPUT", "use": "SIGNAL"} in pads
    assert {"name": "Y", "direction": "OUTPUT", "use": "SIGNAL"} in pads
    assert {"name": "PAD", "direction": "INOUT", "use": "SIGNAL"} in pads
    assert {"name": "DVDD", "direction": "INOUT", "use": "POWER"} in pads
    assert len(pads) == 13
    assert len(cells["gf180mcu_fd_io__bi_t"]["pins"]) == 15
    assert [c["name"] for c in cells["gf180mcu_fd_io__bi_24t"]["core_terminals"]] == [
        "A",
        "Y",
        "CS",
        "SL",
        "IE",
        "OE",
        "PU",
        "PD",
    ]
    assert cells["gf180mcu_fd_io__bi_24t"]["core_terminals"][0]["access_um"][3] == 350.0


def test_pad_current_comes_from_liberty(report):
    cells = _cells(report)
    assert cells["gf180mcu_fd_io__bi_24t"]["pad_current"] == {
        "value_ma": 24.0,
        "source": "liberty",
        "limit_kind": "liberty_drive_current",
        "corner": "tt_025C_3v30",
    }
    assert cells["gf180mcu_fd_io__bi_t"]["pad_current"] == {
        "value_ma": 16.0,
        "source": "liberty",
        "limit_kind": "liberty_drive_current",
        "corner": "tt_025C_3v30",
    }
    for name in ("asig_5p0", "dvdd", "dvss", "in_c", "in_s"):
        assert cells[f"gf180mcu_fd_io__{name}"]["pad_current"] is None, name
    for name in ("cor", "fill10", "fill5", "fill1", "fillnc", "brk5", "brk2"):
        assert "pad_current" not in cells[f"gf180mcu_fd_io__{name}"], name


def test_every_pad_bearing_cell_yields_one_bond_landing_at_37_5_32(report):
    for name in ("in_c", "in_s", "bi_t", "bi_24t", "asig_5p0", "dvdd", "dvss"):
        cell = _cells(report)[f"gf180mcu_fd_io__{name}"]
        assert cell["bond_landing_um"] == [7.5, 2.0, 67.5, 62.0], name
        assert cell["bond_center_um"] == [37.5, 32.0], name
        assert cell["bond_layer"] == "Metal5", name
    for name in ("cor", "fill10", "fill5", "fill1", "fillnc", "brk5", "brk2"):
        assert "bond_landing_um" not in _cells(report)[f"gf180mcu_fd_io__{name}"], name


def test_supply_pads_report_their_joins_and_breakers_their_rails(report):
    cells = _cells(report)
    assert cells["gf180mcu_fd_io__dvdd"]["joins"] == ["DVDD", "VDD"]
    assert cells["gf180mcu_fd_io__dvdd"]["feeds"] == "DVDD"
    assert cells["gf180mcu_fd_io__dvss"]["joins"] == ["DVSS", "VSS"]
    assert cells["gf180mcu_fd_io__dvss"]["feeds"] == "DVSS"
    for name in ("brk5", "brk2"):
        assert cells[f"gf180mcu_fd_io__{name}"]["breaks"] == ["DVDD", "DVSS", "VDD"]
        assert cells[f"gf180mcu_fd_io__{name}"]["keeps"] == ["VSS"]


def test_esd_sub_cells_per_cell_as_in_section_5(report):
    cells = _cells(report)
    expected = {
        "in_c": ["comp018green_esd_cdm", "pmos_6p0_esd_40"],
        "in_s": ["comp018green_esd_cdm", "pmos_6p0_esd_40"],
        "bi_t": ["comp018green_esd_cdm", "pmos_6p0_esd_40"],
        "bi_24t": ["comp018green_esd_cdm", "pmos_6p0_esd"],
        "asig_5p0": ["comp018green_esd_hbm"],
        "dvdd": ["comp018green_esd_clamp_v5p0_DVDD", "comp018green_esd_rc_v5p0"],
        "dvss": ["comp018green_esd_clamp_v5p0_DVSS", "comp018green_esd_rc_v5p0"],
        "cor": [
            "ESD_CLAMP_COR",
            "comp018green_esd_clamp_v5p0_1",
            "comp018green_esd_clamp_v5p0_2",
            "comp018green_esd_rc_v5p0",
            "comp018green_esd_rc_v5p0_1",
        ],
    }
    for name, structures in expected.items():
        cell = cells[f"gf180mcu_fd_io__{name}"]
        assert cell["esd"] == {"structures": structures, "rating": None}, name
    for name in ("fill10", "fill5", "fill1", "fillnc", "brk5", "brk2"):
        assert cells[f"gf180mcu_fd_io__{name}"]["esd"] == {
            "structures": [],
            "rating": None,
        }, name


@pytest.mark.parametrize(
    "mutate, code, subjects",
    [
        (
            lambda d: d["cells"].append(
                {
                    "name": "gf180mcu_fd_io__nope",
                    "role": "filler",
                    "esd": {"structures": []},
                }
            ),
            "chip.cell_lef_missing",
            [{"kind": "cell", "name": "gf180mcu_fd_io__nope"}],
        ),
        (
            lambda d: d["cells"][3]["core_terminals"].append("DVDD"),
            "chip.core_terminal_not_signal",
            [
                {"kind": "cell", "name": "gf180mcu_fd_io__bi_24t"},
                {"kind": "pin", "name": "DVDD"},
            ],
        ),
        (
            lambda d: d["cells"][5].__setitem__(
                "bond_landing", {"layer": "Metal5", "min_side_um": 100}
            ),
            "chip.pad_access_ambiguous",
            [
                {"kind": "cell", "name": "gf180mcu_fd_io__dvdd"},
                {"kind": "pin", "name": "DVDD"},
            ],
        ),
        (
            lambda d: d["cells"][5].__setitem__("joins", ["DVDD", "DVSS"]),
            "chip.joins_not_in_stream",
            [{"kind": "cell", "name": "gf180mcu_fd_io__dvdd"}],
        ),
        (
            lambda d: d["cells"][5]["esd"]["structures"].append("comp018green_esd_hbm"),
            "chip.esd_structure_not_in_stream",
            [{"kind": "cell", "name": "gf180mcu_fd_io__dvdd"}],
        ),
        (
            lambda d: d["cells"][3]["pad_current"].__setitem__("value", 25),
            "chip.pad_current_liberty_mismatch",
            [
                {"kind": "cell", "name": "gf180mcu_fd_io__bi_24t"},
                {"kind": "pin", "name": "PAD"},
            ],
        ),
    ],
    ids=[
        "no_lef_macro",
        "core_terminal_not_signal",
        "landing_matches_none",
        "joins_not_in_stream",
        "esd_not_under_cell",
        "liberty_mismatch",
    ],
)
def test_a_contradicted_claim_fails_naming_the_cell(
    tmp_path, capsys, mutate, code, subjects
):
    shipped = Path(io_library.shipped_io_library_path("gf180mcu_fd_io"))
    data = json.loads(shipped.read_text())
    mutate(data)
    path = tmp_path / "edited.json"
    path.write_text(json.dumps(data))
    run = main(["chip", "check", str(path), "--format", "json"])
    out = capsys.readouterr()
    assert run == 3, out.err
    report = json.loads(out.out)
    assert report["status"] == "fail"
    hits = [f for f in report["findings"] if f["code"] == code]
    assert hits, (code, [f["code"] for f in report["findings"]])
    assert hits[0]["subjects"][: len(subjects)] == subjects
    assert subjects[0]["name"] in hits[0]["message"]


def test_cli_pass_on_the_shipped_name(capsys):
    assert main(["chip", "check", "gf180mcu_fd_io", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "pass"
    assert main(["chip", "check", "gf180mcu_fd_io"]) == 0
    assert "status: pass" in capsys.readouterr().out
