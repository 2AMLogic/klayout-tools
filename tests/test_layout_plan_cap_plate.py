"""Tests for the ``cap_array`` plate derived from the netlist capacitor's
``A``/``P`` (issue #8615). Split out of `test_layout_plan_execute.py` to keep it
under its file-size ceiling.

Like its siblings, PDK resolution runs against a fabricated open_pdks-layout
install under `tmp_path` -- CI never downloads a real PDK.
"""

from __future__ import annotations

import pytest

from klayout_tools import pdk
from klayout_tools.extract import run_extract
from klayout_tools.layout_plan_execute import (
    _resolve_group_params,
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.layout_plan_ports import cap_array_draws_bank, cap_plate_from_digest
from test_layout_plan_execute import _make_install, _pdk_spec, _write


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


#: The issue's own capacitor (``tests/data/glitch_filter_mixed_sky130.spice``):
#: ``netlist_normalize`` carries its ``W``/``L`` onto ``A=81``, ``P=36`` and
#: the digest keeps only that pair.
_MIM_CAP_W9_L9 = "XC1 RC GND sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1"
_MIM_CAP_CLASS = "SKY130_FD_PR__MODEL__CAP_MIM"


def _one_cap_request(
    tmp_path,
    pdk_root,
    cap_card: str,
    params: dict | None = None,
    *,
    device_class: str = _MIM_CAP_CLASS,
    subckt_call: bool = True,
) -> dict:
    netlist_path = _write(
        tmp_path, "one_cap.spice", f".subckt one_cap RC GND\n{cap_card}\n.ends\n"
    )
    group: dict = {
        "id": "c1",
        "devices": [{"name": "1", "device_class": device_class}],
        "generator": "cap_array",
    }
    if params:
        group["params"] = params
    netlist: dict = {"path": netlist_path, "top": "one_cap"}
    if subckt_call:
        netlist.update({"form": "subckt-call", "deck": "sky130"})
    return {
        "netlist": netlist,
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [group],
        "rows": [{"order": ["c1"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / "one_cap_0.gds")},
    }


def _cap_plate_warnings(response) -> list[str]:
    return [w for w in response["warnings"] if "plate" in w]


_BANK_WARNING = (
    "device_groups (id 'c1'): plate size not derived from the netlist -- "
    "cap_array with connect='parallel' or stack > 1 draws its declared "
    "device(s) as one shared-plate bank whose A/P describe the whole bank, "
    "not a unit plate; set params.plate_w_um/plate_h_um explicitly (the "
    "generator default applies otherwise)"
)


def test_cap_array_plate_is_derived_from_the_netlist_capacitor(tmp_path, pdk_root):
    # Pre-fix, `resolved_params` was `{"num": 1}` and the generator's 5 x 5
    # default was drawn for an 81 um^2 netlist device -- silently.
    request = _one_cap_request(tmp_path, pdk_root, _MIM_CAP_W9_L9, {"num": 1})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert resolved["plate_w_um"] == pytest.approx(9.0)
    assert resolved["plate_h_um"] == pytest.approx(9.0)
    assert _cap_plate_warnings(response) == []
    extracted = run_extract(request["options"]["output"], "sky130")
    cap = [
        d for d in extracted["devices"] if d["class"] == "sky130_fd_pr__model__cap_mim"
    ]
    assert len(cap) == 1
    assert cap[0]["params"]["area_um2"] == pytest.approx(81.0)
    assert cap[0]["params"]["perimeter_um"] == pytest.approx(36.0)


def test_cap_array_non_square_plate_takes_the_larger_root_as_width(tmp_path, pdk_root):
    # `W=4 L=10` digests as A=40, P=28, which carries no orientation; the
    # documented convention puts the larger root on `plate_w_um`.
    request = _one_cap_request(
        tmp_path,
        pdk_root,
        "XC1 RC GND sky130_fd_pr__cap_mim_m3_1 W=4 L=10 MF=1 m=1",
        {"num": 1},
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert resolved["plate_w_um"] == pytest.approx(10.0)
    assert resolved["plate_h_um"] == pytest.approx(4.0)
    assert _cap_plate_warnings(response) == []


def test_cap_array_plate_override_wins_and_warns_on_divergence(tmp_path, pdk_root):
    request = _one_cap_request(
        tmp_path,
        pdk_root,
        _MIM_CAP_W9_L9,
        {"num": 1, "plate_w_um": 5.0, "plate_h_um": 5.0},
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert resolved["plate_w_um"] == pytest.approx(5.0)
    assert resolved["plate_h_um"] == pytest.approx(5.0)
    assert _cap_plate_warnings(response) == [
        "device_groups (id 'c1').params.plate_w_um override (5.0) diverges from "
        "the netlist-derived value (9.0)",
        "device_groups (id 'c1').params.plate_h_um override (5.0) diverges from "
        "the netlist-derived value (9.0)",
    ], response["warnings"]


def test_cap_array_unsized_netlist_capacitor_keeps_the_default_and_warns(
    tmp_path, pdk_root
):
    # A bare `C1 n1 n2 <farads>` card digests as A=0, P=0 (KLayout's "unset"
    # zero): nothing to solve, so the generator default stays -- never a
    # zero-sized plate -- and the omission is named instead of silent.
    request = _one_cap_request(
        tmp_path,
        pdk_root,
        "C1 RC GND 1p",
        {"num": 1},
        device_class="CAP",
        subckt_call=False,
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert "plate_w_um" not in resolved and "plate_h_um" not in resolved
    assert _cap_plate_warnings(response) == [
        "device_groups (id 'c1'): plate size not derived for cap_array device '1' "
        "-- the netlist capacitor reports A=0.0, P=0.0, which carries no plate "
        "geometry; the generator default (or a params override) applies"
    ], response["warnings"]


def test_cap_array_parallel_bank_gets_no_derived_plate_and_warns(tmp_path, pdk_root):
    # connect='parallel' draws ONE two-terminal bank of num x C_unit, so the
    # netlist A/P describe the bank, not a unit plate: nothing is derived.
    request = _one_cap_request(
        tmp_path, pdk_root, _MIM_CAP_W9_L9, {"num": 2, "connect": "parallel"}
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    resolved = response["device_groups"][0]["resolved_params"]
    assert "plate_w_um" not in resolved and "plate_h_um" not in resolved
    assert _cap_plate_warnings(response) == [_BANK_WARNING], response["warnings"]


def _mim_digest_devices(
    area: float = 81.0, perimeter: float = 36.0, name: str = "1"
) -> dict:
    return {
        (name, _MIM_CAP_CLASS): {
            "terminals": {"A": "RC", "B": "GND"},
            "params": {"C": 0.0, "A": area, "P": perimeter},
        }
    }


def _cap_group(devices=None) -> dict:
    return {
        "id": "c1",
        "generator": "cap_array",
        "devices": devices
        if devices is not None
        else [{"name": "1", "device_class": _MIM_CAP_CLASS}],
    }


def test_resolve_group_params_stack_bank_skips_the_plate_and_warns():
    # stack=2 needs a real second-level PDK family to generate, so the skip
    # itself is checked on the resolver.
    resolved, warnings = _resolve_group_params(
        _cap_group(), _mim_digest_devices(), {"num": 1, "stack": 2}
    )
    assert resolved == {"num": 1, "stack": 2}
    assert warnings == [_BANK_WARNING]


def test_resolve_group_params_bank_with_no_declared_device_is_silent():
    # Nothing is netlist-derived for a device-less group anyway, so the bank
    # notice would only be noise.
    resolved, warnings = _resolve_group_params(
        _cap_group([]), _mim_digest_devices(), {"connect": "parallel"}
    )
    assert resolved == {"connect": "parallel"}
    assert warnings == []


#: Both bank forms -- ``connect='parallel'`` and ``stack > 1`` -- draw the
#: same shared-plate bank, so the warning gate must treat them alike. The
#: dimensions are distinct from each other and from the digest's 9 x 9, so a
#: leaked unit-plate solve (which a bank must skip) would show in `resolved`.
_BANK_OVERRIDE_CASES = [
    pytest.param(
        {"num": 2, "connect": "parallel"},
        {"plate_w_um": 3.0, "plate_h_um": 4.0},
        [],
        id="parallel-both-plate-keys",
    ),
    pytest.param(
        {"num": 1, "stack": 2},
        {"plate_w_um": 3.0, "plate_h_um": 4.0},
        [],
        id="stack-both-plate-keys",
    ),
    pytest.param(
        {"num": 2, "connect": "parallel"},
        {"plate_w_um": 3.0},
        [_BANK_WARNING],
        id="parallel-width-only",
    ),
    pytest.param(
        {"num": 2, "connect": "parallel"},
        {"plate_h_um": 4.0},
        [_BANK_WARNING],
        id="parallel-height-only",
    ),
    pytest.param(
        {"num": 1, "stack": 2},
        {"plate_w_um": 3.0},
        [_BANK_WARNING],
        id="stack-width-only",
    ),
    pytest.param(
        {"num": 1, "stack": 2},
        {"plate_h_um": 4.0},
        [_BANK_WARNING],
        id="stack-height-only",
    ),
]


@pytest.mark.parametrize(
    ("bank_params", "plate_params", "expected_warnings"), _BANK_OVERRIDE_CASES
)
def test_resolve_group_params_bank_warns_only_while_a_plate_key_is_missing(
    bank_params, plate_params, expected_warnings
):
    # Both plate keys set (issue #8642): the caller has already done what the
    # warning asks, and its "the generator default applies otherwise" would be
    # false -- nothing left to warn about. One key set: the other still falls
    # to the generator default, so the advice stays accurate. Key presence is
    # what matters; the resolver never fills a missing key.
    resolved, warnings = _resolve_group_params(
        _cap_group(), _mim_digest_devices(), {**bank_params, **plate_params}
    )
    assert resolved == {**bank_params, **plate_params}
    assert warnings == expected_warnings


def test_resolve_group_params_cap_devices_disagreeing_on_the_plate():
    # Two capacitors of different sizes in one matched group: the first
    # device's plate wins and the existing disagreement warning fires.
    digest_devices = {
        **_mim_digest_devices(81.0, 36.0, "1"),
        **_mim_digest_devices(25.0, 20.0, "2"),
    }
    group = _cap_group(
        [
            {"name": "1", "device_class": _MIM_CAP_CLASS},
            {"name": "2", "device_class": _MIM_CAP_CLASS},
        ]
    )
    resolved, warnings = _resolve_group_params(group, digest_devices, {"num": 2})
    assert resolved == {"plate_w_um": 9.0, "plate_h_um": 9.0, "num": 2}
    assert warnings == [
        "device_groups (id 'c1'): devices disagree on netlist-derived 'plate_w_um' "
        "(device '2' reports 5.0, an earlier device in this group already resolved "
        "9.0) -- using 9.0",
        "device_groups (id 'c1'): devices disagree on netlist-derived 'plate_h_um' "
        "(device '2' reports 5.0, an earlier device in this group already resolved "
        "9.0) -- using 9.0",
    ]


@pytest.mark.parametrize(
    ("device_params", "expected"),
    [
        ({"A": 81.0, "P": 36.0}, {"plate_w_um": 9.0, "plate_h_um": 9.0}),
        ({"A": 40.0, "P": 28.0}, {"plate_w_um": 10.0, "plate_h_um": 4.0}),
        # A discriminant a hair negative from float rounding is clamped to
        # the square rather than rejected...
        ({"A": 81.0 * (1 + 1e-12), "P": 36.0}, {"plate_w_um": 9.0, "plate_h_um": 9.0}),
    ],
)
def test_cap_plate_from_digest_solves_the_rectangle(device_params, expected):
    params, reason = cap_plate_from_digest(device_params)
    assert reason is None
    assert params == pytest.approx(expected)


@pytest.mark.parametrize(
    "device_params",
    [
        {"C": 1e-12, "A": 0.0, "P": 0.0},  # a bare `C1 n1 n2 <farads>` card
        {"A": 81.0, "P": 0.0},  # P unset
        {"A": 0.0, "P": 36.0},  # A unset
        {},  # a class whose digest exposes neither
        {"A": "81", "P": "36"},  # non-numeric
        {"A": 100.0, "P": 10.0},  # no rectangle: A above the square's (P/4)**2
        {"A": 81.0 * (1 + 1e-6), "P": 36.0},  # ...but a real one is rejected
    ],
)
def test_cap_plate_from_digest_names_why_no_plate_is_derived(device_params):
    params, reason = cap_plate_from_digest(device_params)
    assert params == {}
    assert reason is not None
    assert f"A={device_params.get('A')!r}, P={device_params.get('P')!r}" in reason


@pytest.mark.parametrize(
    ("params", "draws_bank"),
    [
        ({}, False),
        ({"connect": "independent", "stack": 1}, False),
        ({"connect": "parallel"}, True),
        ({"stack": 2}, True),
        ({"connect": "parallel", "stack": 2}, True),
    ],
)
def test_cap_array_draws_bank(params, draws_bank):
    assert cap_array_draws_bank(params) is draws_bank
