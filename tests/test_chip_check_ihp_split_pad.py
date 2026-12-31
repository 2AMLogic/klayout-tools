"""``klt chip check`` on the pinned IHP I/O libraries with a companion bond pad
(issue #12385): the ``examples/chip/split_pad`` inputs, and the outer-edge
selection on every ``IOPad*`` macro of ``sg13g2_io`` and ``sg13cmos5l_io``.

Skipped when the family's install does not resolve. The same rules on a
fabricated library are ``tests/test_io_library_split_pad.py``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools.chip_check import check_io_library
from klayout_tools.io_library_views import resolve_views
from klayout_tools.lef_header import parse_lef_header
from klayout_tools.pdk import PdkNotFoundError, find_pdk

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "chip" / "split_pad"
TOP_METAL = {"sg13g2": ("TopMetal2", "134/0"), "sg13cmos5l": ("TopMetal1", "126/0")}
EDGE_ACCESS_UM = [5.0, 0.0, 75.0, 3.0]
#: The supply macros and the rail pin that is their bond terminal. Their rail
#: has no rectangle on the core-facing edge, which a ``feeds`` claim needs.
SUPPLY = {"IOVdd": "iovdd", "IOVss": "iovss", "Vdd": "vdd", "Vss": "vss"}


def _installed(family: str) -> bool:
    try:
        info = find_pdk(variant=f"ihp-{family}")
    except PdkNotFoundError:
        return False
    libs_ref = info["assets"].get("libs_ref")
    return bool(libs_ref) and (Path(libs_ref) / f"{family}_io" / "lef").is_dir()


@pytest.fixture(params=sorted(TOP_METAL))
def family(request) -> str:
    if not _installed(request.param):
        pytest.skip(f"needs an ihp-{request.param} install with its I/O library")
    return request.param


@pytest.fixture()
def example(tmp_path, family) -> tuple[Path, dict]:
    """The example's description beside a freshly drawn companion."""
    name = f"io_library.{family}.json"
    shutil.copy(EXAMPLE / name, tmp_path / name)
    subprocess.run(
        [
            sys.executable,
            str(EXAMPLE / "make_companion.py"),
            "--top-metal",
            TOP_METAL[family][1],
            str(tmp_path / f"bondpad_{family}.gds"),
        ],
        check=True,
        timeout=300,
    )
    return tmp_path / name, json.loads((tmp_path / name).read_text())


def test_the_example_check_passes(example, family):
    path, _ = example
    report = check_io_library(str(path))
    assert report["findings"] == [] and report["status"] == "pass"
    (cell,) = report["stage_result"]["io_library"]["cells"]
    assert cell["edge_access_um"] == EDGE_ACCESS_UM
    assert cell["bond_layer"] == TOP_METAL[family][0]
    assert cell["bond_center_um"] == [40.0, -35.0]
    assert cell["bond_companion"]["opening_um"] == [7.1, -67.9, 72.9, -2.1]


def test_the_required_opening_size_is_enforced_on_the_real_macro(example, family):
    path, description = example
    description["bond_landing"]["companion"]["min_opening_um"] = 70
    path.write_text(json.dumps(description))
    report = check_io_library(str(path))
    assert report["status"] == "fail"
    (found,) = report["findings"]
    assert found["code"] == "chip.bond_opening_undersized"
    assert "65.8 x 65.8 um" in found["message"]
    assert found["subjects"][0]["name"] == f"{family}_IOPadInOut30mA"


def test_the_outer_edge_selects_one_access_on_every_pad_macro(example, family):
    path, description = example
    views = resolve_views(description, base_dir=str(path.parent))
    pads = [
        macro["name"]
        for lef in views.lef_paths
        for macro in parse_lef_header(Path(lef).read_text())["macros"]
        if macro["name"].startswith(f"{family}_IOPad")
    ]
    assert len(pads) == 15
    cells = []
    for name in pads:
        rail = SUPPLY.get(name.removeprefix(f"{family}_IOPad"))
        if rail is None:
            cells.append({"name": name, "role": "signal_bidir", "pad_terminal": "pad"})
            continue
        role = "power" if rail.endswith("vdd") else "ground"
        cells.append({"name": name, "role": role, "pad_terminal": rail, "feeds": rail})
    description["cells"] = cells
    path.write_text(json.dumps(description))

    report = check_io_library(str(path))
    for cell in report["stage_result"]["io_library"]["cells"]:
        assert cell["edge_access_um"] == EDGE_ACCESS_UM, cell["name"]
        assert cell["bond_center_um"] == [40.0, -35.0], cell["name"]
    # The only findings left are the supply macros' lateral rail access.
    assert {f["code"] for f in report["findings"]} == {"chip.pad_access_ambiguous"}
    assert [f["subjects"][0]["name"] for f in report["findings"]] == [
        name for name in pads if name.removeprefix(f"{family}_IOPad") in SUPPLY
    ]
    assert all("core-facing edge" in f["message"] for f in report["findings"])
