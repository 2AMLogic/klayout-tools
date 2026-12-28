"""A MOS model flavour with no drawable marker is named, not skipped (#9058).

``layout_plan_flavors._VOLTAGE_FLAVOR_FOR_MODEL_FLAVOUR`` maps sky130's
read-only ``hvt`` to no marker, and ``_voltage_markers`` folds that into the
same ``None`` as an ordinary model -- both are drawn unmarked. Only the
ordinary model is unmarked by design, so ``apply_mos_voltage_flavor`` warns
for a flavour that is a key of the table but maps to ``None``. These cases pin
that on the function itself; the end-to-end case (a real ``…_01v8_hvt``
netlist through ``klt layout-plan execute``) lives in
``test_layout_plan_mos_flavor_generators.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools.layout_plan_flavors import apply_mos_voltage_flavor

_PDK_SPEC = {"variant": "sky130A", "root": None}

_HVT_WARNING = (
    "device_groups (id 'g1'): the MOS model flavour 'hvt' has no marker the "
    "generator can draw; no params.voltage_flavor is derived from it"
)


def _digest_group(generator: str, *refs: tuple[str, str]) -> dict:
    return {
        "id": "g1",
        "generator": generator,
        "devices": [{"name": n, "device_class": c} for n, c in refs],
    }


def _by_key(flavours: list[str | None]) -> dict[tuple[str, str], dict]:
    """One PFET digest entry per flavour, keyed the way a plan references them."""
    return {
        (str(i), "PFET"): {"model_flavour": flavour}
        for i, flavour in enumerate(flavours, start=1)
    }


def test_apply_mos_voltage_flavor_warns_for_a_model_flavour_without_a_marker():
    # `hvt` is a key of the sky130 table that maps to no marker: it derives
    # nothing, exactly like an ordinary model, but unlike one it says so
    # (#9058). An unrecognised flavour stays silent -- it is no evidence.
    group = _digest_group("mos_array", ("1", "PFET"))
    params: dict = {}
    assert apply_mos_voltage_flavor(
        group, params, _PDK_SPEC, "sky130", _by_key(["hvt"])
    ) == [_HVT_WARNING]
    assert params == {}

    for flavour in (None, "hv"):
        params = {}
        assert (
            apply_mos_voltage_flavor(
                group, params, _PDK_SPEC, "sky130", _by_key([flavour])
            )
            == []
        )
        assert params == {}


@pytest.mark.parametrize(
    ("flavours", "expected", "expected_params"),
    [
        ([None, "hvt"], [_HVT_WARNING], {}),
        (
            ["hvt", "hvi"],
            [
                _HVT_WARNING,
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
                _HVT_WARNING,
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
    refs = [(str(i), "PFET") for i in range(1, len(flavours) + 1)]
    params: dict = {}
    group = _digest_group("mos_array", *refs)
    assert (
        apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", _by_key(flavours))
        == expected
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
    params = {"voltage_flavor": explicit}
    group = _digest_group("mos_array", ("1", "PFET"))
    assert (
        apply_mos_voltage_flavor(group, params, _PDK_SPEC, "sky130", _by_key(["hvt"]))
        == expected
    )
    assert params == {"voltage_flavor": explicit}
