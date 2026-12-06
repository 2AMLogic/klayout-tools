"""Tests for `layout-plan execute`'s `strap_splits` derivation (issue #5557).

Split out of `test_layout_plan_execute.py` (file-size ratchet). For a
`diff_pair` group resolving `splits > 1` whose width can fit the strap,
`strap_splits: true` is derived (with a warning), so the plan's connectivity
binds the generator's device-level `Q1_S`-style ports and every sub-instance
is connected; an explicit `params.strap_splits` override still wins and
divergence is reported.
"""

import pytest

from klayout_tools.layout_plan_execute import (
    LayoutPlanExecuteError,
    execute_layout_plan_document,
)


def _write(tmp_path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _pdk_spec(pdk_root) -> dict:
    return {"variant": "sky130A", "root": str(pdk_root)}


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _two_fet_request(tmp_path, pdk_root, params: dict, name="dp_plan") -> dict:
    """A two-device matched-pair plan (the layout a `diff_pair` group
    exists for): both legs' W is large enough to fit the strap tracks."""
    netlist = """
.subckt matched_pair D1 G1 S1 D2 G2 S2
M1 D1 G1 S1 VSS nfet L=0.28U W=20U
M2 D2 G2 S2 VSS nfet L=0.28U W=20U
.ends
"""
    netlist_path = _write(tmp_path, "matched_pair.spice", netlist)
    return {
        "netlist": {"path": netlist_path, "top": "matched_pair"},
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "dp",
                "devices": ["1", "2"],
                "generator": "diff_pair",
                "params": {"splits": 2, **params},
            }
        ],
        "rows": [{"order": ["dp"], "spacing_um": 0.0}],
        "options": {"output": str(tmp_path / f"{name}.gds")},
    }


def _plan_device_ports(response):
    return sorted(
        {
            pin["port"]
            for net in response["nets"]
            for pin in net.get("pins", [])
            if not pin["port"].startswith("TAP_")
        }
        | {pin["port"] for pin in response["pins"]}
    )


@pytest.mark.parametrize("splits", [2, 4])
def test_strap_splits_derived_for_splits_over_one(tmp_path, pdk_root, splits):
    """A two-device `diff_pair` plan at `splits=2` and at `splits=4`
    resolves `strap_splits: true` (with a warning) and its pins name the
    generator's device-level `Q1_S`-style ports only -- no change to the
    k-th-device <-> k-th-candidate binding rule itself (issue #5557)."""
    request = _two_fet_request(tmp_path, pdk_root, {"splits": splits})
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["strap_splits"] is True
    assert any(
        "dp" in warning and "strap_splits" in warning
        for warning in response["warnings"]
    )
    ports = _plan_device_ports(response)
    assert ports, "expected the plan to bind device ports"
    assert set(ports) == {"Q1_S", "Q1_D", "Q1_G", "Q2_S", "Q2_D", "Q2_G"}


def test_explicit_strap_splits_false_override_wins_and_warns(tmp_path, pdk_root):
    """An explicit `params.strap_splits: false` override beats the derived
    value and the divergence is reported in `warnings[]` like any other
    derived-param override; the plan falls back to the unstrapped
    sub-instance-level ports and the existing binding rule."""
    request = _two_fet_request(
        tmp_path, pdk_root, {"strap_splits": False}, "dp_unstrapped"
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["strap_splits"] is False
    assert any(
        "strap_splits" in warning and "diverges" in warning
        for warning in response["warnings"]
    )
    ports = _plan_device_ports(response)
    assert "Q1_1_S" in ports, f"expected unstrapped sub-instance ports, got {ports}"


def _narrow_pair_netlist(tmp_path, whole_w) -> dict:
    """A matched pair of whole-device width `whole_w`."""
    path = _write(
        tmp_path,
        "narrow_pair_shared.spice",
        ".subckt narrow_pair D1 G1 S1 D2 G2 S2\n"
        f"M1 D1 G1 S1 VSS nfet L=0.28U W={whole_w}\n"
        f"M2 D2 G2 S2 VSS nfet L=0.28U W={whole_w}\n"
        ".ends\n",
    )
    return {"path": path, "top": "narrow_pair"}


def _strap_declined_warnings(response):
    return [w for w in response["warnings"] if "strap_splits was NOT derived" in w]


_SIX_PORTS = ["Q1_S", "Q1_D", "Q1_G", "Q2_S", "Q2_D", "Q2_G"]


@pytest.mark.parametrize(("whole_w", "unit_w"), [("2U", 1.0), ("4U", 2.0)])
def test_moderate_width_plan_derives_strap(tmp_path, pdk_root, whole_w, unit_w):
    """Issue #8610: the reporter's unit widths (W=2U and W=4U over
    `splits=2`, i.e. 1.0 and 2.0 um units) were under the old 2.35 um floor
    and declined the strap; the S/D channel now supports them, so the plan
    derives `strap_splits` and binds the six device-level ports -- the
    same threshold the public generator applies."""
    request = _two_fet_request(tmp_path, pdk_root, {}, f"dp_moderate_{whole_w}")
    request["netlist"] = _narrow_pair_netlist(tmp_path, whole_w)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["w_um"] == unit_w
    assert group["resolved_params"]["strap_splits"] is True
    assert _strap_declined_warnings(response) == []
    assert set(_plan_device_ports(response)) == set(_SIX_PORTS)


@pytest.mark.parametrize(
    ("variant", "gate_contact", "reason"),
    [
        ("sky130A", False, "gate_contact"),
        ("gf180mcuD", True, "PDK family 'gf180mcu'"),
        ("ihp-sg13g2", True, "PDK family 'sg13g2'"),
    ],
)
def test_ineligible_plan_warns_and_explicit_strap_fails_validation(
    tmp_path, pdk_root, variant, gate_contact, reason
):
    (pdk_root / variant / "libs.tech").mkdir(parents=True, exist_ok=True)
    request = _two_fet_request(
        tmp_path, pdk_root, {"w_um": 1.0, "gate_contact": gate_contact}
    )
    request["pdk"]["variant"] = variant
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert "strap_splits" not in response["device_groups"][0]["resolved_params"]
    assert "Q1_1_S" in _plan_device_ports(response)
    (warning,) = _strap_declined_warnings(response)
    assert reason in warning
    assert "1 of the 2 sub-instances per device" in warning

    request["device_groups"][0]["params"]["strap_splits"] = True
    with pytest.raises(LayoutPlanExecuteError, match="strap_splits.*" + reason):
        execute_layout_plan_document(request, request_dir=str(tmp_path))


def test_local_gate_nets_leave_the_plan_unstrapped(tmp_path, pdk_root):
    request = _two_fet_request(tmp_path, pdk_root, {"w_um": 1.0})
    # Private, single-terminal gate nets do not derive gate contacts.
    path = tmp_path / "matched_pair.spice"
    path.write_text(
        path.read_text().replace(
            ".subckt matched_pair D1 G1 S1 D2 G2 S2", ".subckt matched_pair D1 S1 D2 S2"
        )
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    params = response["device_groups"][0]["resolved_params"]
    assert "gate_contact" not in params and "strap_splits" not in params
    (warning,) = _strap_declined_warnings(response)
    assert "gate_contact" in warning


def test_plan_uses_discovered_family_for_strap_eligibility(
    tmp_path, pdk_root, monkeypatch
):
    (pdk_root / "gf180mcuD" / "libs.tech").mkdir(parents=True)
    monkeypatch.setenv("PDK", "gf180mcuD")
    request = _two_fet_request(tmp_path, pdk_root, {"w_um": 1.0})
    del request["pdk"]["variant"]
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert "Q1_1_S" in _plan_device_ports(response)
    (warning,) = _strap_declined_warnings(response)
    assert "PDK family 'gf180mcu'" in warning


def test_shared_threshold_matches_the_generator():
    """The plan's automatic strapping and the generator's validation share
    one floor constant: exactly at it the strap is derived, just under it
    the strap is declined with a warning naming that floor."""
    from klayout_tools.gen_diff_pair_strap import STRAP_CHANNEL_MIN_W_UM
    from klayout_tools.gen_layer_tables import UNIT_MIN_W_UM
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    assert STRAP_CHANNEL_MIN_W_UM == UNIT_MIN_W_UM == 0.42
    group = {"id": "dp", "generator": "diff_pair"}
    resolved: dict = {"gate_contact": True}
    derived: dict = {}
    apply_strap_splits(resolved, derived, group, {"splits": 2, "w_um": 0.42}, "sky130")
    assert resolved["strap_splits"] is True and derived["strap_splits"] is True

    resolved, derived = {"gate_contact": True}, {}
    (warning,) = apply_strap_splits(
        resolved, derived, group, {"splits": 2, "w_um": 0.41}, "sky130"
    )
    assert "strap_splits" not in resolved and "strap_splits" not in derived
    assert "STRAP_CHANNEL_MIN_W_UM (0.42)" in warning


def test_narrow_width_plan_does_not_derive_strap_but_warns():
    """A plan whose resolved unit width cannot fit a legal strap landing
    derives nothing -- it never turns into a strap request the caller did
    not make -- but it must say so: the unstrapped binding leaves
    `splits - 1` sub-instances per device floating, which is #5557's own
    failure mode, so a silent decline would recreate it. Since issue #8610
    the floor is the unit's structural floor, so a whole plan at this width
    is refused by the generator anyway; the helper is exercised directly."""
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    resolved: dict = {"gate_contact": True}
    derived: dict = {"w_um": 0.6}
    group = {"id": "dp", "generator": "diff_pair"}
    (warning,) = apply_strap_splits(resolved, derived, group, {"splits": 2}, "sky130")

    assert "strap_splits" not in resolved and "strap_splits" not in derived
    # Netlist W=0.6U over splits=2 resolves a 0.3 um unit, under the floor.
    assert "'dp'" in warning
    assert "resolved unit w_um (0.3)" in warning
    assert "STRAP_CHANNEL_MIN_W_UM (0.42)" in warning
    assert "1 of the 2 sub-instances per device" in warning


def test_narrow_width_warning_counts_unbound_sub_instances():
    """The warning's consequence tracks the resolved `splits`: at
    `splits=4` and a W=1.2U device (unit 0.3 um) three of the four
    sub-instances per device stay unbound."""
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    resolved: dict = {"gate_contact": True}
    derived: dict = {"w_um": 1.2}
    group = {"id": "dp", "generator": "diff_pair"}
    (warning,) = apply_strap_splits(resolved, derived, group, {"splits": 4}, "sky130")

    assert "strap_splits" not in resolved and "strap_splits" not in derived
    assert "resolved unit w_um (0.3)" in warning
    assert "3 of the 4 sub-instances per device" in warning


def test_explicit_strap_splits_false_at_narrow_width_is_silent():
    """An explicit `params.strap_splits: false` is the caller's deliberate
    opt-out, so a narrow plan that also declines the strap on width draws no
    extra "not derived" warning -- only a *silent* decline is the defect."""
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    resolved: dict = {"gate_contact": True}
    derived: dict = {"w_um": 0.6}
    group = {"id": "dp", "generator": "diff_pair"}
    overrides = {"splits": 2, "strap_splits": False}
    assert apply_strap_splits(resolved, derived, group, overrides, "sky130") == []
    assert "strap_splits" not in derived


def test_unresolved_width_derives_the_strap_at_the_default():
    """No netlist-derived `w_um` and no override: the PCell default
    (0.42 um) applies, which is exactly the strap's floor since issue
    #8610, so the strap is derived rather than declined."""
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    resolved: dict = {"gate_contact": True}
    derived: dict = {}
    group = {"id": "dp", "generator": "diff_pair"}
    warnings = apply_strap_splits(resolved, derived, group, {"splits": 3}, "sky130")

    assert resolved["strap_splits"] is True and derived["strap_splits"] is True
    assert not any("NOT derived" in w for w in warnings)


@pytest.mark.parametrize("bad_w_um", [0, -1.0, "wide", None])
def test_invalid_explicit_w_um_is_left_to_the_generator(bad_w_um):
    """A non-numeric/non-positive explicit `w_um` is the generator
    validator's to reject, not a width-floor decline: no derivation and no
    strap warning from this helper."""
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    resolved: dict = {"gate_contact": True}
    derived: dict = {}
    group = {"id": "dp", "generator": "diff_pair"}
    warnings = apply_strap_splits(
        resolved, derived, group, {"splits": 2, "w_um": bad_w_um}, "sky130"
    )

    assert warnings == []
    assert "strap_splits" not in resolved


def test_explicit_strap_splits_true_passes_through(tmp_path, pdk_root):
    """An explicit `params.strap_splits: true` (matching the derived value)
    is accepted with no divergence warning."""
    request = _two_fet_request(
        tmp_path, pdk_root, {"strap_splits": True}, "dp_explicit"
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["strap_splits"] is True
    assert not any(
        "strap_splits" in warning and "diverges" in warning
        for warning in response["warnings"]
    )


def test_explicit_unit_w_um_override_fits_strap_check(tmp_path, pdk_root):
    """An explicit `params.w_um` override is the *per-unit* PCell param
    (`apply_diff_pair_unit_w_um` deliberately leaves it alone), so the strap
    width check uses it as-is instead of dividing it by `splits` again -- a
    per-unit width that fits (3.0 um >= 2.35 um at splits=2) derives the
    strap. Dividing the override too (3.0/2 < 2.35) silently skipped it,
    leaving every sub-instance but one per device floating."""
    request = _two_fet_request(tmp_path, pdk_root, {"w_um": 3.0}, "dp_explicit_w_um")
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["w_um"] == 3.0
    assert group["resolved_params"]["strap_splits"] is True
    ports = _plan_device_ports(response)
    assert set(ports) == {"Q1_S", "Q1_D", "Q1_G", "Q2_S", "Q2_D", "Q2_G"}


def test_explicit_unit_w_um_override_below_floor_does_not_derive(tmp_path, pdk_root):
    """Symmetric negative: an explicit per-unit `w_um` below the strap
    floor derives nothing -- the override is *not* divided by `splits`, so
    the floor comparison is apples-to-apples on both sides -- and the
    decline is warned about, naming the override's own value. The plan is
    only resolved here (the generator would reject the width itself), so
    this exercises the helper the executor calls."""
    from klayout_tools.layout_plan_diff_pair import apply_strap_splits

    resolved: dict = {"gate_contact": True}
    derived: dict = {"w_um": 20.0}
    group = {"id": "dp", "generator": "diff_pair"}
    (warning,) = apply_strap_splits(
        resolved, derived, group, {"splits": 2, "w_um": 0.4}, "sky130"
    )

    assert "strap_splits" not in resolved
    assert "resolved unit w_um (0.4)" in warning


def test_explicit_unit_w_um_override_at_moderate_width_derives(tmp_path, pdk_root):
    """An explicit per-unit `w_um` of 2.0 um was declined under the old
    2.35 um floor; since issue #8610 it derives the strap, used as-is
    (not divided by `splits`)."""
    request = _two_fet_request(
        tmp_path, pdk_root, {"w_um": 2.0}, "dp_explicit_w_um_moderate"
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    group = response["device_groups"][0]
    assert group["resolved_params"]["w_um"] == 2.0
    assert group["resolved_params"]["strap_splits"] is True
    assert _strap_declined_warnings(response) == []
