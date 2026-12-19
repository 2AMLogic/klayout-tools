"""Direct tests for the ``device_groups[]`` parsers split out of
``layout_plan.py`` into ``layout_plan_groups``: shape checks, device-reference
resolution and the reference pass (which takes the generator set as a
parameter instead of importing a table).

The sibling ``test_layout_plan_field_parsers.py`` covers the netlist/pdk/rows/
abutment parsers. Each case pins the exact message and exception class of a
malformed-document path, and the order checks run in (the first fault in a
multi-fault document is the one reported).
"""

from __future__ import annotations

import pytest

from klayout_tools.layout_plan import LayoutPlanError, LayoutPlanUsageError
from klayout_tools.layout_plan_groups import (
    parse_device_groups_shape,
    parse_device_reference,
    resolve_device_reference,
    validate_device_group_references,
)


def _usage(call, *args, message: str) -> None:
    with pytest.raises(LayoutPlanUsageError) as info:
        call(*args)
    assert str(info.value) == message


def _reference(call, *args, message: str) -> None:
    with pytest.raises(LayoutPlanError) as info:
        call(*args)
    # An application error, not the usage subclass (exit 1, not exit 2).
    assert not isinstance(info.value, LayoutPlanUsageError)
    assert str(info.value) == message


# --- device references ------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "w must be a non-empty string"),
        (
            5,
            'w must be a device-instance name string, or an object with a "name" '
            'and an optional "device_class"',
        ),
        (
            {"name": "1", "bogus": 1},
            "w has unknown field(s): bogus -- allowed: device_class, name",
        ),
        ({"name": ""}, "w.name is required and must be a non-empty string"),
        ({}, "w.name is required and must be a non-empty string"),
        (
            {"name": "1", "device_class": ""},
            "w.device_class must be a non-empty string when given",
        ),
    ],
)
def test_parse_device_reference_rejects_malformed(raw, message):
    _usage(parse_device_reference, raw, "w", message=message)


def test_parse_device_reference_forms():
    assert parse_device_reference("1", "w") == {"name": "1", "device_class": None}
    assert parse_device_reference({"name": "1", "device_class": "NFET"}, "w") == {
        "name": "1",
        "device_class": "NFET",
    }


# --- device_groups shape ----------------------------------------------------

_GROUP = {"id": "g", "generator": "mos_array"}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({}, "request.device_groups must be an array"),
        ([1], "request.device_groups[0] must be a JSON object"),
        (
            [{"generator": "mos_array"}],
            "request.device_groups[0].id is required and must be a non-empty string",
        ),
        (
            [_GROUP, _GROUP],
            "request.device_groups contains duplicate id 'g'",
        ),
        (
            [{"id": "g"}],
            "request.device_groups[0] (id 'g').generator is required",
        ),
        (
            [{**_GROUP, "devices": "1"}],
            "request.device_groups[0] (id 'g').devices must be an array",
        ),
        (
            [{**_GROUP, "devices": [""]}],
            "request.device_groups[0] (id 'g').devices[0] must be a non-empty string",
        ),
        (
            [{**_GROUP, "topology": "ring"}],
            "request.device_groups[0] (id 'g').topology must be one of array, "
            "common_centroid, interdigitated, single when given",
        ),
        (
            [{**_GROUP, "orientation": "sideways"}],
            "request.device_groups[0] (id 'g').orientation must be one of "
            "{allowed} when given",
        ),
        (
            [{**_GROUP, "encloses": ["x", ""]}],
            "request.device_groups[0] (id 'g').encloses must be an array of "
            "non-empty strings",
        ),
        (
            [{**_GROUP, "dummy": []}],
            "request.device_groups[0] (id 'g').dummy must be a JSON object",
        ),
        (
            [{**_GROUP, "params": "x"}],
            "request.device_groups[0] (id 'g').params must be a JSON object",
        ),
        (
            [{**_GROUP, "net": ""}],
            "request.device_groups[0] (id 'g').net must be a non-empty string "
            "when given",
        ),
        # Second entry names its own index.
        (
            [_GROUP, {"id": "h"}],
            "request.device_groups[1] (id 'h').generator is required",
        ),
        # Multi-fault: dummy is checked before params, both before net.
        (
            [{**_GROUP, "dummy": 1, "params": 2, "net": ""}],
            "request.device_groups[0] (id 'g').dummy must be a JSON object",
        ),
        (
            [{**_GROUP, "params": 2, "net": ""}],
            "request.device_groups[0] (id 'g').params must be a JSON object",
        ),
    ],
)
def test_parse_device_groups_shape_usage_errors(raw, message):
    from klayout_tools.gen_compose_base import ORIENTATIONS

    message = message.replace("{allowed}", ", ".join(sorted(ORIENTATIONS)))
    _usage(parse_device_groups_shape, raw, message=message)


def test_parse_device_groups_shape_fills_defaults_and_keeps_net():
    (group,) = parse_device_groups_shape([{**_GROUP, "devices": ["1"], "net": "vss"}])
    assert group == {
        "id": "g",
        "generator": "mos_array",
        "devices": [{"name": "1", "device_class": None}],
        "topology": None,
        "encloses": [],
        "dummy": None,
        "params": None,
        "orientation": "none",
        "net": "vss",
    }
    (plain,) = parse_device_groups_shape([_GROUP])
    assert "net" not in plain


# --- device_groups references ----------------------------------------------

_CLASSES = {"1": {"NFET"}, "2": {"NFET", "PFET"}}


def _resolve(name, device_class=None):
    return resolve_device_reference(
        {"name": name, "device_class": device_class}, _CLASSES, "w"
    )


def test_resolve_device_reference_binds_unique_and_qualified_names():
    assert _resolve("1") == {"name": "1", "device_class": "NFET"}
    assert _resolve("2", "PFET") == {"name": "2", "device_class": "PFET"}


@pytest.mark.parametrize(
    ("name", "device_class", "message"),
    [
        (
            "9",
            None,
            "w references netlist device '9', which does not resolve against "
            "the ingested netlist digest",
        ),
        (
            "1",
            "PFET",
            "w references netlist device '1' with device_class 'PFET', which "
            "does not resolve against the ingested netlist digest -- that "
            "name's device_class(es): NFET",
        ),
        (
            "2",
            None,
            "w references netlist device '2', which is ambiguous: a digest "
            "device name is per-class, and this netlist has 2 devices named "
            "'2' (NFET, PFET) -- qualify the reference as "
            '{"name": "2", "device_class": "NFET"}',
        ),
    ],
)
def test_resolve_device_reference_errors(name, device_class, message):
    _reference(_resolve, name, device_class, message=message)


def _validate(group, known=("mos_array", "res_array")):
    group = {
        "id": "g",
        "generator": "mos_array",
        "devices": [],
        "topology": None,
        "encloses": [],
        **group,
    }
    validate_device_group_references([group], {"g", "h"}, _CLASSES, known)
    return group


def test_validate_references_takes_the_generator_set_as_a_parameter():
    _reference(
        _validate,
        {"generator": "bogus"},
        message="request.device_groups (id 'g').generator 'bogus' is not a "
        "generator klt gen supports -- supported: mos_array, res_array",
    )
    # The same name is fine when the caller says it is known.
    assert _validate({"generator": "bogus"}, known={"bogus"})["generator"] == "bogus"


def test_validate_references_rewrites_devices_to_qualified_form():
    group = _validate({"devices": [{"name": "1", "device_class": None}]})
    assert group["devices"] == [{"name": "1", "device_class": "NFET"}]


@pytest.mark.parametrize(
    ("group", "message"),
    [
        (
            {"generator": "mos_array", "topology": "single"},
            "request.device_groups (id 'g').topology 'single' is not supported "
            "-- 'mos_array' supports: array, common_centroid",
        ),
        (
            {"generator": "res_array", "topology": "array"},
            "request.device_groups (id 'g').topology 'array' is not supported "
            "-- generator 'res_array' does not support any "
            "device_groups[].topology value yet",
        ),
        (
            {"encloses": ["g"]},
            "request.device_groups (id 'g').encloses cannot reference its own id",
        ),
        (
            {"encloses": ["zzz"]},
            "request.device_groups (id 'g').encloses references unknown "
            "device_groups id 'zzz'",
        ),
    ],
)
def test_validate_references_errors(group, message):
    _reference(_validate, group, message=message)


def test_validate_references_accepts_a_supported_topology_and_known_enclosure():
    _validate({"topology": "common_centroid", "encloses": ["h"]})
