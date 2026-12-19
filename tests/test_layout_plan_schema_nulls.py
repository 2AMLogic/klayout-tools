"""Published-schema coverage for the nulls the layout-plan validator echoes
(issue #8699): an omitted ``pdk`` is echoed as ``{"variant": null, "root":
null}`` and an undeclared ``device_groups[].topology`` as ``null``, so the
published ``klt.layout_plan.request/1`` schema must accept those nulls on
replay while still rejecting every other non-string value. Split out of
`test_layout_plan.py` to keep it under its file-size ceiling.
"""

from __future__ import annotations

import jsonschema
import pytest

from klayout_tools.layout_plan import (
    LayoutPlanUsageError,
    exit_code_for,
    validate_layout_plan,
)
from klayout_tools.netlist_digest import build_netlist_digest
from test_layout_plan import (
    _BANDGAP_CORE_PLAIN_ELEMENT,
    _load_schema,
    _valid_plan,
    _write,
)


@pytest.fixture
def bandgap_digest(tmp_path):
    path = _write(tmp_path, "bandgap_core.spice", _BANDGAP_CORE_PLAIN_ELEMENT)
    return build_netlist_digest(path, top="bandgap_core")


def test_replayed_null_echoes_conform_to_published_schema(bandgap_digest):
    # issue #8699: the normalized plan echoes an omitted pdk as
    # {"variant": null, "root": null} and an undeclared topology as null,
    # and the runtime parser already accepts those nulls -- so the published
    # schema must too, or an agent that validates its replayed request
    # against it is told the response is invalid input. Rows carry numeric
    # spacing_um/margin_um so this test stands independently of #8660's
    # rows[] widening.
    plan = _valid_plan()
    del plan["pdk"]
    for group in plan["device_groups"]:
        group.pop("topology", None)
    for row in plan["rows"]:
        row["margin_um"] = 0.5

    result = validate_layout_plan(plan, bandgap_digest)
    assert result["pdk"] == {"variant": None, "root": None}
    assert [g["topology"] for g in result["device_groups"]] == [None] * 3

    replay = {key: plan[key] for key in ("schema", "netlist")}
    for field in ("pdk", "device_groups", "rows", "abutment", "options"):
        replay[field] = result[field]

    assert not list(jsonschema.Draft202012Validator(_load_schema()).iter_errors(replay))
    replayed = validate_layout_plan(replay, bandgap_digest)
    assert replayed["pdk"] == result["pdk"]
    assert replayed["device_groups"] == result["device_groups"]


@pytest.mark.parametrize("member", ["variant", "root"])
def test_published_schema_rejects_empty_pdk_strings(member):
    # Widening variant/root to string|null keeps minLength: 1 -- it applies
    # to strings only, so null (unset) passes and "" still fails. This is a
    # schema-only constraint: the reference validator checks the type, not
    # the length, of these two members.
    plan = _valid_plan()
    plan["pdk"] = {member: ""}

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=plan, schema=_load_schema())


@pytest.mark.parametrize(
    "mutate",
    [
        # Widening to string|null must not let other non-string values
        # through either surface: the published schema and the reference
        # validator reject them alike (see
        # `test_published_schema_rejects_what_the_validator_calls_a_usage_error`
        # in `test_layout_plan.py`).
        pytest.param(
            lambda p: p.update(pdk={"variant": ["sky130A"]}),
            id="non-string-pdk-variant",
        ),
        pytest.param(
            lambda p: p.update(pdk={"variant": "sky130A", "root": 7}),
            id="non-string-pdk-root",
        ),
        pytest.param(
            lambda p: p["device_groups"][0].update(topology=5), id="non-string-topology"
        ),
    ],
)
def test_published_schema_still_rejects_non_string_values(bandgap_digest, mutate):
    plan = _valid_plan()
    mutate(plan)

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=plan, schema=_load_schema())
    with pytest.raises(LayoutPlanUsageError) as excinfo:
        validate_layout_plan(plan, bandgap_digest)
    assert exit_code_for(excinfo.value) == 2
