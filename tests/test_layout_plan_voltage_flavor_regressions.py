"""Regressions for the ``voltage_flavor`` derivation of #8614.

* The mixed sky130 block routes and passes flavour-aware LVS with either
  explicit or netlist-derived high-voltage markers.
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
from klayout_tools.lvs import run_lvs
from test_layout_plan_mixed_sky130_block import _NETLIST
from test_layout_plan_mixed_sky130_block import _request as mixed_block_request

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


@pytest.mark.parametrize("mapped_class", ["NFET__HVI", "NFET__CUSTOM"])
def test_execute_keeps_an_ordinary_model_unmarked_beside_a_same_named_mapped_class(
    tmp_path, pdk_root, mapped_class
):
    # Both devices are named `1`. The ordinary 1.8 V NFET must stay unmarked.
    # A qualified wrapper either agrees with the override or has unknown voltage.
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
            "device_map": {"my_hv_wrapper": mapped_class.lower()},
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
                "devices": [{"name": "1", "device_class": mapped_class}],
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
    assert not [
        w for w in response["warnings"] if "(id 'hv')" in w and "voltage_flavor" in w
    ]


@pytest.mark.parametrize("mapped_class", ["nfet__hvi", "nfet__custom", "custom"])
def test_diff_pair_derives_hvi_in_either_order_with_a_mapped_wrapper(
    tmp_path, pdk_root, mapped_class
):
    (tmp_path / "fets.spice").write_text(
        ".subckt fets D1 D2 G1 G2 VSS\n"
        "XM1 D1 G1 VSS VSS my_nfet_5v L=0.5 W=1 nf=1 mult=1 m=1\n"
        "XM2 D2 G2 VSS VSS sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1 nf=1 mult=1 m=1\n"
        ".ends\n"
    )
    areas = []
    for devices in (["1", "2"], ["2", "1"]):
        request = {
            "netlist": {
                "path": "fets.spice",
                "top": "fets",
                "form": "subckt-call",
                "deck": "sky130",
                "device_map": {"my_nfet_5v": mapped_class},
            },
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "device_groups": [
                {
                    "id": "pair",
                    "devices": devices,
                    "generator": "diff_pair",
                    "params": {"flavor": "nfet"},
                }
            ],
            "rows": [{"order": ["pair"], "spacing_um": 0.0}],
            "options": {"output": str(tmp_path / f"pair-{devices[0]}.gds")},
        }
        response = execute_layout_plan_document(request, request_dir=str(tmp_path))
        assert exit_code_for(response) == 0, response
        assert response["unrouted_nets"] == response["unmapped_netlist_nets"] == []
        assert (
            response["device_groups"][0]["resolved_params"]["voltage_flavor"] == "hvi"
        )
        assert [w for w in response["warnings"] if "voltage_flavor" in w] == [
            "device_groups (id 'pair'): derived params.voltage_flavor='hvi' "
            "from the declared MOS model flavour"
        ]
        areas.append(_cell_layer_area_um2(response["gds_path"], "pair__pair_0", _HVI))

    assert areas[0] > 0
    assert areas[1] == pytest.approx(areas[0])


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


_MOS_IDS = ("p1", "n2", "p3", "n4")


def _without_voltage_flavor(request: dict) -> dict:
    """The mixed request with every group's hand-written ``voltage_flavor``
    deleted -- the netlist's `*_g5v0d10v5` models are the only 5 V evidence."""
    for group in request["device_groups"]:
        group.get("params", {}).pop("voltage_flavor", None)
    return request


def _flavour_aware_lvs(gds: str) -> dict:
    return run_lvs(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "sky130", "top": "glitch_filter_0"},
                "reference": {
                    "netlist": str(_NETLIST),
                    "top": "glitch_filter",
                    "form": "subckt-call",
                    "deck": "sky130",
                },
                "options": {"compare_mos_flavour": True},
            }
        )
    )


def test_mixed_block_derives_hvi_when_voltage_flavor_is_omitted(tmp_path, pdk_root):
    """#8614: with the four hand-written `voltage_flavor: hvi` values gone, the
    plan reads each `*_g5v0d10v5` model off the netlist, draws the same hvi
    marker, and a flavour-aware LVS of the written GDS matches 6/6 -- where it
    reported 18 errors before the derivation existed."""
    explicit = mixed_block_request(tmp_path, pdk_root)
    explicit["options"]["output"] = str(tmp_path / "explicit.gds")
    explicit_response = execute_layout_plan_document(
        explicit, request_dir=str(tmp_path)
    )
    assert exit_code_for(explicit_response) == 0
    explicit_area = _cell_layer_area_um2(
        explicit_response["gds_path"], explicit["options"]["cell_name"], _HVI
    )
    assert explicit_area > 0.0

    request = _without_voltage_flavor(mixed_block_request(tmp_path, pdk_root))
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert response["unrouted_nets"] == []
    assert response["unmapped_netlist_nets"] == []

    resolved = {g["id"]: g["resolved_params"] for g in response["device_groups"]}
    for gid in _MOS_IDS:
        assert resolved[gid]["voltage_flavor"] == "hvi", gid
    # No other group gains a voltage marker (resistor, capacitor, rings).
    assert {gid for gid, p in resolved.items() if "voltage_flavor" in p} == set(
        _MOS_IDS
    )
    assert [w for w in response["warnings"] if "voltage_flavor" in w] == [
        f"device_groups (id '{gid}'): derived params.voltage_flavor='hvi' "
        "from the declared MOS model flavour"
        for gid in _MOS_IDS
    ]

    # Layer 75/20 is populated and identical to the hand-marked layout's.
    assert _cell_layer_area_um2(
        response["gds_path"], request["options"]["cell_name"], _HVI
    ) == pytest.approx(explicit_area)

    report = _flavour_aware_lvs(response["gds_path"])
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    counts = report["counts"]["devices"]
    assert (counts["layout"], counts["reference"], counts["matched"]) == (6, 6, 6)


def test_mixed_block_with_explicit_voltage_flavor_adds_no_voltage_warning(
    tmp_path, pdk_root
):
    # Restoring the explicit values (what the fixture ships) is the same
    # layout, and an explicit value that agrees with the model is silent.
    request = mixed_block_request(tmp_path, pdk_root)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert [w for w in response["warnings"] if "voltage_flavor" in w] == []
    report = _flavour_aware_lvs(response["gds_path"])
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
