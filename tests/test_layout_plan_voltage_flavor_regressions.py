"""Regressions for the ``voltage_flavor`` derivation of #8614 (PR #8647 review).

* The derived marker comes from the same device's model, never from another
  device that merely shares its bare name and a class-name prefix.
* A non-string ``params.voltage_flavor`` keeps the generator's structured
  validation error through ``klt layout-plan execute --format json``, rather
  than a traceback from the alias lookup.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.layout_plan_execute import (
    execute_layout_plan_document,
    exit_code_for,
)

_HVI = (75, 20)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _cell_layer_area_um2(gds_path: str, cell_name: str, layer: tuple[int, int]):
    """Merged area (um^2) of ``layer`` under the cell named ``cell_name``."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(gds_path)
    cell = layout.cell(cell_name)
    assert cell is not None, (
        f"{cell_name} not in {[c.name for c in layout.each_cell()]}"
    )
    index = layout.find_layer(*layer)
    if index is None or index < 0:
        return 0.0
    region = kdb.Region(cell.begin_shapes_rec(index))
    region.merge()
    return region.area() * layout.dbu * layout.dbu


def test_execute_keeps_an_ordinary_model_unmarked_beside_a_same_named_hvi_class(
    tmp_path, pdk_root
):
    # `my_hv_wrapper` maps to a class literally named `nfet__hvi`, and both
    # devices are named `1`: the ordinary 1.8 V NFET must not be drawn with the
    # 75/20 hvi marker the wrapper's class name looks like.
    (tmp_path / "pair.spice").write_text(
        ".subckt pair D G S D2 G2 S2\n"
        "XM1 D G S S sky130_fd_pr__nfet_01v8 L=0.5 W=1\n"
        "X1 D2 G2 S2 S2 my_hv_wrapper L=0.5 W=1\n"
        ".ends\n"
    )
    request = {
        "netlist": {
            "path": "pair.spice",
            "top": "pair",
            "form": "subckt-call",
            "deck": "sky130",
            "device_map": {"my_hv_wrapper": "nfet__hvi"},
        },
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {
                "id": "ord",
                "devices": [{"name": "1", "device_class": "NFET"}],
                "generator": "mos_array",
                "params": {},
            },
            {
                "id": "hv",
                "devices": [{"name": "1", "device_class": "NFET__HVI"}],
                "generator": "mos_array",
                "params": {"voltage_flavor": "hvi"},
            },
        ],
        "rows": [{"order": ["ord", "hv"], "spacing_um": 2.0}],
        "options": {"output": str(tmp_path / "pair.gds")},
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    ordinary, wrapper = response["device_groups"]
    assert "voltage_flavor" not in ordinary["resolved_params"]
    assert not [
        w for w in response["warnings"] if "(id 'ord')" in w and "voltage_flavor" in w
    ]
    assert _cell_layer_area_um2(response["gds_path"], "ord__ord_0", _HVI) == 0.0
    # The explicit marker on the wrapper group is still drawn, so the zero
    # above is not an absent layer.
    assert wrapper["resolved_params"]["voltage_flavor"] == "hvi"
    assert _cell_layer_area_um2(response["gds_path"], "hv__hv_0", _HVI) > 0.0


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
@pytest.mark.parametrize("override", [[], {}], ids=["list", "dict"])
def test_cli_reports_a_non_string_voltage_flavor_as_a_structured_error(
    tmp_path, pdk_root, capsys, generator, override
):
    # A 5 V device, so the derivation compares the override with a derived hvi.
    (tmp_path / "fet.spice").write_text(
        ".subckt fets D1 G VSS\n"
        "XM1 D1 G VSS VSS sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1 nf=1 mult=1 m=1\n"
        ".ends\n"
    )
    request = {
        "netlist": {
            "path": "fet.spice",
            "top": "fets",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {
                "id": "g1",
                "devices": ["1"],
                "generator": generator,
                "params": {"voltage_flavor": override},
            }
        ],
        "rows": [{"order": ["g1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "out.gds")},
    }
    path = tmp_path / "req.json"
    path.write_text(json.dumps(request))

    code = main(["layout-plan", "execute", str(path), "--format", "json"])

    assert code == 1
    # The JSON error envelope goes to stderr (docs/json-contract.md).
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "layout-plan"
    assert f"generator '{generator}'" in error["message"]
    assert "params.voltage_flavor must be a string" in error["message"]
