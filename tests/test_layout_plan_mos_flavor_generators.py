"""Which generators `klt layout-plan execute` derives a MOS `flavor` for (#6912).

`layout_plan_ports.apply_mos_flavor` reads a MOS group's `flavor` from its
declared `device_class` (PFET -> pfet, NFET -> nfet) and injects it into the
group's `params`. `gen._resolve_params` rejects any param a generator does not
declare, so the derivation may only list generators whose PCell declares
`flavor` -- `esd_device` does not (it is always an NMOS-style device), and
listing it aborted every netlist-backed `esd_device` group with
`unknown params: flavor`, because a bare `devices[]` reference is bound
class-qualified (`NFET`) and so reaches the derivation without anyone
declaring a class by hand.

One case per generator in the derivation's tuple, plus the generator it must
not touch, so a generator can neither be added without declaring `flavor` nor
quietly start receiving one it cannot accept.
"""

from __future__ import annotations

import os

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen import list_generators
from klayout_tools.layout_plan_execute import (
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.layout_plan_ports import _MOS_FLAVOR_GENERATORS, apply_mos_flavor

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _declared_params(generator: str) -> set[str]:
    by_name = {g["name"]: g for g in list_generators()["generators"]}
    return {p["name"] for p in by_name[generator]["params"]}


def _request(tmp_path, pdk_root, generator: str, model: str, params: dict) -> dict:
    """One netlist-backed group, referenced by its bare name -- the digest
    binding returns it class-qualified (`NFET`/`PFET`), exactly as in a real
    plan that never declares a class by hand."""
    netlist = tmp_path / "one_fet.spice"
    netlist.write_text(
        f".subckt one_fet D G VSS\nM1 D G VSS VSS {model} L=0.28U W=1U\n.ends\n"
    )
    return {
        "netlist": {"path": str(netlist), "top": "one_fet"},
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {"id": "g1", "devices": ["1"], "generator": generator, "params": params}
        ],
        "rows": [{"order": ["g1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / f"{generator}_0.gds")},
    }


def _group(generator: str, device_class: str) -> dict:
    return {
        "id": "g1",
        "generator": generator,
        "devices": [{"name": "1", "device_class": device_class}],
    }


@pytest.mark.parametrize("generator", _MOS_FLAVOR_GENERATORS)
def test_every_flavor_derived_generator_declares_a_flavor_param(generator):
    # The invariant the derivation rests on, measured from the generators' own
    # PCell declarations (`klt gen --list`) rather than a hand-kept list.
    assert "flavor" in _declared_params(generator)


def test_esd_device_declares_no_flavor_param_so_none_may_be_derived():
    assert "flavor" not in _declared_params("esd_device")
    assert "esd_device" not in _MOS_FLAVOR_GENERATORS


@pytest.mark.parametrize("device_class", ["NFET", "PFET"])
def test_apply_mos_flavor_leaves_an_esd_device_group_alone(device_class):
    params: dict = {}
    assert apply_mos_flavor(_group("esd_device", device_class), params) == []
    assert params == {}


@pytest.mark.parametrize(
    ("generator", "model", "flavor"),
    [
        ("mos_array", "nfet", "nfet"),
        ("mos_array", "pfet", "pfet"),
        ("diff_pair", "nfet", "nfet"),
        ("diff_pair", "pfet", "pfet"),
    ],
)
def test_execute_derives_flavor_for_each_flavor_declaring_generator(
    tmp_path, pdk_root, generator, model, flavor
):
    request = _request(tmp_path, pdk_root, generator, model, {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert os.path.isfile(response["gds_path"])
    assert response["device_groups"][0]["resolved_params"]["flavor"] == flavor
    assert [w for w in response["warnings"] if "params.flavor" in w] == [
        f"device_groups (id 'g1'): derived params.flavor='{flavor}' "
        "from the declared MOS class"
    ]


def test_execute_runs_a_netlist_backed_esd_device_group(tmp_path, pdk_root):
    # The regression: pre-fix this aborted the whole run with
    # `generator 'esd_device': unknown params: flavor`.
    request = _request(tmp_path, pdk_root, "esd_device", "nfet", {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert os.path.isfile(response["gds_path"])
    assert "flavor" not in response["device_groups"][0]["resolved_params"]
    assert not [w for w in response["warnings"] if "params.flavor" in w]


# --- voltage_flavor derivation (#8614) --------------------------------------
#
# `flavor` (polarity) is derived from the declared class above; the *voltage*
# marker (`hvi` / `lvt` / `nvt` on sky130) lives in the netlist's subcircuit
# model name, which the digest carries as `model_flavour` (a subckt-call read
# with `mos_flavour_classes`). These cases pin the derivation per model, its
# independence from polarity, and the warning surface.

_HVI = (75, 20)
_LVTN = (125, 44)

_NFET_5V = "sky130_fd_pr__nfet_g5v0d10v5"
_PFET_5V = "sky130_fd_pr__pfet_g5v0d10v5"
_NFET_LVT = "sky130_fd_pr__nfet_01v8_lvt"
_PFET_LVT = "sky130_fd_pr__pfet_01v8_lvt"
_NFET_NVT = "sky130_fd_pr__nfet_05v0_nvt"
_NFET_18 = "sky130_fd_pr__nfet_01v8"
_PFET_18 = "sky130_fd_pr__pfet_01v8"
_PFET_HVT = "sky130_fd_pr__pfet_01v8_hvt"

_HVTP = (78, 44)

#: What a group carrying a model flavour with no drawable marker is told
#: (#9058): unlike an ordinary model, its silence is disclosed.
_UNDRAWABLE_HVT_WARNING = (
    "device_groups (id 'g1'): the MOS model flavour 'hvt' has no marker the "
    "generator can draw; no params.voltage_flavor is derived from it"
)


def _layer_area_um2(gds_path: str, layer: tuple[int, int]) -> float:
    """Merged area (um^2) of ``layer`` across the whole hierarchy."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(gds_path)
    index = layout.find_layer(*layer)
    if index is None or index < 0:
        return 0.0
    region = kdb.Region(layout.top_cells()[0].begin_shapes_rec(index))
    region.merge()
    return region.area() * layout.dbu * layout.dbu


def _subckt_request(
    tmp_path, pdk_root, generator: str, models: list[str], params: dict
) -> dict:
    """One group over ``len(models)`` devices, each an ``X`` call of a sky130
    model (the simulation form real schematic flows emit), referenced by bare
    name so the digest binds them class-qualified."""
    cards = "".join(
        f"XM{i} D{i} G VSS VSS {model} L=0.5 W=1 nf=1 mult=1 m=1\n"
        for i, model in enumerate(models, start=1)
    )
    ports = " ".join(f"D{i}" for i in range(1, len(models) + 1))
    netlist = tmp_path / "fets.spice"
    netlist.write_text(f".subckt fets {ports} G VSS\n{cards}.ends\n")
    return {
        "netlist": {
            "path": str(netlist),
            "top": "fets",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {
                "id": "g1",
                "devices": [str(i) for i in range(1, len(models) + 1)],
                "generator": generator,
                "params": params,
            }
        ],
        "rows": [{"order": ["g1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / f"{generator}_0.gds")},
    }


def _voltage_warnings(response: dict) -> list[str]:
    return [w for w in response["warnings"] if "voltage_flavor" in w]


@pytest.mark.parametrize(
    ("generator", "model", "expected", "marker"),
    [
        ("mos_array", _NFET_5V, "hvi", _HVI),
        ("mos_array", _PFET_5V, "hvi", _HVI),
        ("mos_array", _NFET_LVT, "lvt", _LVTN),
        ("mos_array", _PFET_LVT, "lvt", _LVTN),
        ("mos_array", _NFET_NVT, "nvt", _HVI),
        ("diff_pair", _NFET_5V, "hvi", _HVI),
        ("diff_pair", _NFET_LVT, "lvt", _LVTN),
    ],
)
def test_execute_derives_voltage_flavor_from_the_sky130_model(
    tmp_path, pdk_root, generator, model, expected, marker
):
    request = _subckt_request(tmp_path, pdk_root, generator, [model], {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert response["device_groups"][0]["resolved_params"]["voltage_flavor"] == expected
    assert _voltage_warnings(response) == [
        f"device_groups (id 'g1'): derived params.voltage_flavor='{expected}' "
        "from the declared MOS model flavour"
    ]
    # The derived marker is really drawn, not just recorded.
    assert _layer_area_um2(response["gds_path"], marker) > 0.0


def test_execute_leaves_an_ordinary_1v8_model_unmarked(tmp_path, pdk_root):
    request = _subckt_request(tmp_path, pdk_root, "mos_array", [_NFET_18], {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert "voltage_flavor" not in response["device_groups"][0]["resolved_params"]
    assert _voltage_warnings(response) == []
    assert _layer_area_um2(response["gds_path"], _HVI) == 0.0


def test_execute_leaves_an_ordinary_pfet_1v8_model_unmarked(tmp_path, pdk_root):
    # The polarity of the undrawable `hvt` case without its qualifier: the
    # ordinary model is unmarked by design, so it stays the silent case.
    request = _subckt_request(tmp_path, pdk_root, "mos_array", [_PFET_18], {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert "voltage_flavor" not in response["device_groups"][0]["resolved_params"]
    assert _voltage_warnings(response) == []
    assert _layer_area_um2(response["gds_path"], _HVI) == 0.0


def test_execute_derives_voltage_flavor_when_polarity_is_explicit(tmp_path, pdk_root):
    # Voltage is resolved independently of polarity: an explicit `flavor`
    # short-circuits the polarity derivation but must not skip the voltage one.
    request = _subckt_request(
        tmp_path, pdk_root, "mos_array", [_PFET_5V], {"flavor": "pfet"}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    resolved = response["device_groups"][0]["resolved_params"]
    assert (resolved["flavor"], resolved["voltage_flavor"]) == ("pfet", "hvi")
    assert not [w for w in response["warnings"] if "params.flavor" in w]
    assert len(_voltage_warnings(response)) == 1


def test_execute_honours_an_explicit_voltage_flavor_that_matches(tmp_path, pdk_root):
    request = _subckt_request(
        tmp_path, pdk_root, "mos_array", [_NFET_5V], {"voltage_flavor": "hvi"}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert response["device_groups"][0]["resolved_params"]["voltage_flavor"] == "hvi"
    assert _voltage_warnings(response) == []


def test_execute_treats_native_as_the_nvt_marker(tmp_path, pdk_root):
    # `native` and `nvt` draw the identical marker pair; an explicit `native`
    # on a native-Vt model is not a conflict.
    request = _subckt_request(
        tmp_path, pdk_root, "mos_array", [_NFET_NVT], {"voltage_flavor": "native"}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert response["device_groups"][0]["resolved_params"]["voltage_flavor"] == "native"
    assert _voltage_warnings(response) == []


@pytest.mark.parametrize(
    ("model", "explicit", "derived"),
    [
        (_NFET_5V, "lvt", "'hvi'"),
        (_NFET_LVT, "hvi", "'lvt'"),
        (_NFET_18, "hvi", "None"),
        (_NFET_5V, "", "'hvi'"),
    ],
)
def test_execute_warns_when_an_explicit_voltage_flavor_conflicts_with_the_model(
    tmp_path, pdk_root, model, explicit, derived
):
    request = _subckt_request(
        tmp_path, pdk_root, "mos_array", [model], {"voltage_flavor": explicit}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    # The explicit value still wins -- it is the caller's declared intent.
    assert response["device_groups"][0]["resolved_params"]["voltage_flavor"] == explicit
    assert _voltage_warnings(response) == [
        f"device_groups (id 'g1').params.voltage_flavor override ({explicit!r}) "
        f"diverges from the netlist-derived value ({derived})"
    ]


def test_execute_warns_when_one_group_mixes_voltage_models(tmp_path, pdk_root):
    request = _subckt_request(
        tmp_path, pdk_root, "mos_array", [_NFET_5V, _NFET_LVT], {}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    # Generation completed. (A bare two-unit group leaves its shared source net
    # unroutable -- exit 3, unrelated to the derivation -- so routing is not
    # what this case asserts.)
    assert os.path.isfile(response["gds_path"])
    assert response["device_groups"][0]["resolved_params"]["voltage_flavor"] == "hvi"
    assert _voltage_warnings(response) == [
        "device_groups (id 'g1'): derived params.voltage_flavor='hvi' "
        "from the declared MOS model flavour",
        "device_groups (id 'g1'): devices disagree on params.voltage_flavor "
        "(hvi, lvt). Using 'hvi'",
    ]


def test_execute_warns_when_a_marked_model_shares_a_group_with_an_ordinary_one(
    tmp_path, pdk_root
):
    request = _subckt_request(tmp_path, pdk_root, "mos_array", [_NFET_18, _NFET_5V], {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert os.path.isfile(response["gds_path"])  # routing: see the case above
    assert "voltage_flavor" not in response["device_groups"][0]["resolved_params"]
    assert _voltage_warnings(response) == [
        "device_groups (id 'g1'): devices disagree on params.voltage_flavor "
        "(none, hvi). Using none"
    ]


def test_execute_keeps_an_explicit_voltage_flavor_on_a_mixed_group(tmp_path, pdk_root):
    request = _subckt_request(
        tmp_path,
        pdk_root,
        "mos_array",
        [_NFET_5V, _NFET_LVT],
        {"voltage_flavor": "lvt"},
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert os.path.isfile(response["gds_path"])
    assert response["device_groups"][0]["resolved_params"]["voltage_flavor"] == "lvt"
    assert _voltage_warnings(response) == [
        "device_groups (id 'g1'): devices disagree on params.voltage_flavor "
        "(hvi, lvt). The explicit value ('lvt') is kept"
    ]


def test_execute_derives_nothing_from_a_plain_element_netlist(tmp_path, pdk_root):
    # A digest with no flavour metadata (the plain-element form) keeps every
    # existing default: no `voltage_flavor`, no marker, no diagnostic.
    request = _request(tmp_path, pdk_root, "mos_array", "nfet", {})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert "voltage_flavor" not in response["device_groups"][0]["resolved_params"]
    assert _voltage_warnings(response) == []


def test_execute_warns_when_a_model_flavour_has_no_marker_to_draw(tmp_path, pdk_root):
    # sky130's read-only HVT model has no generator marker (out of scope of
    # #8614): it stays on the unmarked default, and -- since #9058 -- a warning
    # says so instead of leaving a layout that silently disagrees with the
    # netlist's device flavour.
    request = _subckt_request(
        tmp_path, pdk_root, "mos_array", [_PFET_HVT], {"flavor": "pfet"}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0, response
    assert os.path.isfile(response["gds_path"])
    assert "voltage_flavor" not in response["device_groups"][0]["resolved_params"]
    assert _voltage_warnings(response) == [_UNDRAWABLE_HVT_WARNING]
    # Nothing is drawn for it: neither the hvt implant nor any other marker.
    assert _layer_area_um2(response["gds_path"], _HVTP) == 0.0
    assert _layer_area_um2(response["gds_path"], _HVI) == 0.0


def _digest_group(generator: str, *refs: tuple[str, str]) -> dict:
    return {
        "id": "g1",
        "generator": generator,
        "devices": [{"name": n, "device_class": c} for n, c in refs],
    }


_PDK_SPEC = {"variant": "sky130A", "root": None}


@pytest.mark.parametrize("generator", ["res_array", "cap_array", "esd_device"])
def test_apply_mos_voltage_flavor_leaves_other_generators_alone(generator):
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    params: dict = {}
    by_key = {("1", "NFET"): {"model_flavour": "hvi"}}
    group = _digest_group(generator, ("1", "NFET"))
    assert apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key) == []
    assert params == {}


def test_apply_mos_voltage_flavor_without_metadata_derives_nothing():
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    params: dict = {}
    group = _digest_group("mos_array", ("1", "NFET"))
    by_key = {("1", "NFET"): {"name": "1", "device_class": "NFET", "params": {}}}
    assert apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key) == []
    assert apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", {}) == []
    assert params == {}


def test_apply_mos_voltage_flavor_looks_devices_up_by_name_and_class():
    # The mixed fixture's `1` names a PFET, a resistor and a capacitor at once:
    # only the (name, class) key picks the transistor's model flavour.
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    by_key = {
        ("1", "PFET"): {"model_flavour": "hvi"},
        ("1", "RES_XHIGH_PO"): {"model_flavour": None},
        ("1", "SKY130_FD_PR__MODEL__CAP_MIM"): {"model_flavour": None},
    }
    params: dict = {}
    group = _digest_group("mos_array", ("1", "PFET"))
    apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key)
    assert params == {"voltage_flavor": "hvi"}

    params = {}
    group = _digest_group("mos_array", ("1", "RES_XHIGH_PO"))
    apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key)
    assert params == {}


def test_apply_mos_voltage_flavor_warns_for_a_model_flavour_without_a_marker():
    # `hvt` is a key of the sky130 table that maps to no marker: it derives
    # nothing, exactly like an ordinary model, but unlike one it says so
    # (#9058). An unrecognised flavour stays silent -- it is no evidence.
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    group = _digest_group("mos_array", ("1", "PFET"))
    params: dict = {}
    by_key = {("1", "PFET"): {"model_flavour": "hvt"}}
    assert apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key) == [
        _UNDRAWABLE_HVT_WARNING
    ]
    assert params == {}

    params = {}
    for flavour in (None, "hv"):
        by_key = {("1", "PFET"): {"model_flavour": flavour}}
        assert (
            apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key) == []
        )
    assert params == {}


@pytest.mark.parametrize(
    ("flavours", "expected", "expected_params"),
    [
        ([None, "hvt"], [_UNDRAWABLE_HVT_WARNING], {}),
        (
            ["hvt", "hvi"],
            [
                _UNDRAWABLE_HVT_WARNING,
                "device_groups (id 'g1'): devices disagree on params.voltage_flavor "
                "(none, hvi). Using none",
            ],
            {},
        ),
        (
            ["hvi", "hvt"],
            [
                "device_groups (id 'g1'): derived params.voltage_flavor='hvi' "
                "from the declared MOS model flavour",
                _UNDRAWABLE_HVT_WARNING,
                "device_groups (id 'g1'): devices disagree on params.voltage_flavor "
                "(hvi, none). Using 'hvi'",
            ],
            {"voltage_flavor": "hvi"},
        ),
    ],
)
def test_apply_mos_voltage_flavor_names_an_undrawable_flavour_in_a_mixed_group(
    flavours, expected, expected_params
):
    # Whichever marker the group settles on, the flavour it could not draw is
    # named: it is the `none` the disagreement warning lists.
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    refs = [(str(i), "PFET") for i in range(1, len(flavours) + 1)]
    by_key = {
        ref: {"model_flavour": flavour}
        for ref, flavour in zip(refs, flavours, strict=True)
    }
    params: dict = {}
    group = _digest_group("mos_array", *refs)
    assert (
        apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key) == expected
    )
    assert params == expected_params


@pytest.mark.parametrize(
    ("explicit", "expected"),
    [
        (
            "hvi",
            [
                "device_groups (id 'g1').params.voltage_flavor override ('hvi') "
                "diverges from the netlist-derived value (None)"
            ],
        ),
        ("", []),
    ],
)
def test_apply_mos_voltage_flavor_keeps_an_explicit_value_over_an_undrawable_model(
    explicit, expected
):
    # An explicit value keeps the behaviour it had before #9058: never
    # rewritten, and compared against the unmarked device the flavour resolves
    # to. The undrawable-flavour warning is not added on top.
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    params = {"voltage_flavor": explicit}
    by_key = {("1", "PFET"): {"model_flavour": "hvt"}}
    group = _digest_group("mos_array", ("1", "PFET"))
    assert (
        apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", by_key) == expected
    )
    assert params == {"voltage_flavor": explicit}


def test_apply_mos_voltage_flavor_is_sky130_only():
    # Other PDK families name their markers differently (`hv`,
    # `medium_voltage`); adding them is a separate change.
    from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

    params: dict = {}
    group = _digest_group("mos_array", ("1", "NFET"))
    by_key = {("1", "NFET"): {"model_flavour": "hv"}}
    for family in ("gf180mcu", "sg13g2", "sg13cmos5l"):
        assert apply_mos_voltage_flavor(group, params, _PDK_SPEC, family, by_key) == []
    assert params == {}


def test_every_derived_voltage_flavor_is_a_marker_the_generators_draw():
    # The model-flavour -> voltage_flavor table may only name markers the
    # generators actually resolve to a layer, so it cannot drift from them.
    from klayout_tools.gen_layer_params import _PDK_VOLTAGE_FLAVOR_LAYERS
    from klayout_tools.layout_plan_flavors import _VOLTAGE_FLAVOR_FOR_MODEL_FLAVOUR

    for family, table in _VOLTAGE_FLAVOR_FOR_MODEL_FLAVOUR.items():
        for voltage_flavor in table.values():
            if voltage_flavor is not None:
                assert voltage_flavor in _PDK_VOLTAGE_FLAVOR_LAYERS[family]


def test_native_and_nvt_draw_the_same_markers():
    # The `native` -> `nvt` alias the conflict check relies on.
    from klayout_tools.gen_layer_params import (
        _PDK_VOLTAGE_FLAVOR_EXTRA_LAYERS,
        _PDK_VOLTAGE_FLAVOR_LAYERS,
    )
    from klayout_tools.layout_plan_flavors import _VOLTAGE_FLAVOR_ALIASES

    for alias, canonical in _VOLTAGE_FLAVOR_ALIASES.items():
        for table in (_PDK_VOLTAGE_FLAVOR_LAYERS, _PDK_VOLTAGE_FLAVOR_EXTRA_LAYERS):
            assert table["sky130"][alias] == table["sky130"][canonical]
