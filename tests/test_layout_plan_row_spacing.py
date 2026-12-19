"""Validation of ``rows[].spacing_um`` in `klayout_tools.layout_plan` (#8613):
an explicit value must be a non-negative number, and an omitted one is echoed
as ``None`` ("derive it from the neighbours' declared ``drc_hints``"), distinct
from an explicit ``0.0``. An explicit JSON ``null`` is the same request as
omission (#8660), so a normalized response's ``rows[]`` echo parses again when
it is resubmitted as a request. Split out of `test_layout_plan.py` to keep it
under its file-size ceiling.
"""

from __future__ import annotations

import json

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


def test_negative_row_spacing_um_is_usage_error(bandgap_digest):
    # issue #8613: an explicit rows[].spacing_um, like margin_um/gap_um, must
    # be >= 0.
    plan = _valid_plan()
    plan["rows"][0]["spacing_um"] = -0.5

    with pytest.raises(LayoutPlanUsageError) as excinfo:
        validate_layout_plan(plan, bandgap_digest)
    assert exit_code_for(excinfo.value) == 2


def test_non_numeric_row_spacing_um_is_usage_error(bandgap_digest):
    plan = _valid_plan()
    plan["rows"][0]["spacing_um"] = "1.0"

    with pytest.raises(LayoutPlanUsageError) as excinfo:
        validate_layout_plan(plan, bandgap_digest)
    assert exit_code_for(excinfo.value) == 2


def test_row_spacing_um_omitted_echoes_none_and_explicit_zero_echoed(
    bandgap_digest,
):
    # issue #8613: an omitted rows[].spacing_um is "derive it from the
    # neighbours' declared drc_hints" (None), which is distinct from an
    # explicit 0.0 (a deliberate flush row) -- same split as margin_um.
    plan = _valid_plan()
    del plan["rows"][0]["spacing_um"]
    plan["rows"][1]["spacing_um"] = 0.0

    result = validate_layout_plan(plan, bandgap_digest)
    assert result["rows"][0]["spacing_um"] is None  # omitted -- Phase C derives it
    assert result["rows"][1]["spacing_um"] == 0.0


# -- An explicit null is the same request as omission (issue #8660) ---------


def test_row_null_spacing_um_echoes_none_like_omission(bandgap_digest):
    # issue #8660: an explicit JSON null is the same request as omitting the
    # key -- both mean "derive it at execute time" and both echo null -- so a
    # normalized response's rows[] can be resubmitted as a request unchanged
    # (the margin_um default has always worked this way).
    plan = _valid_plan()
    plan["rows"][0]["spacing_um"] = None
    del plan["rows"][1]["spacing_um"]

    result = validate_layout_plan(plan, bandgap_digest)
    assert result["rows"][0]["spacing_um"] is None
    assert result["rows"][1]["spacing_um"] is None


def test_normalized_rows_round_trip_as_a_request(bandgap_digest):
    # issue #8660: copy the response's own rows[] echo back into the request.
    # It must satisfy both the published schema and the runtime parser, and
    # normalize to the identical rows.
    plan = _valid_plan()
    for row in plan["rows"]:
        del row["spacing_um"]

    first = validate_layout_plan(plan, bandgap_digest)
    expected = [
        {"order": [gid], "spacing_um": None, "align": "bottom", "margin_um": None}
        for gid in ("diffpair", "rref_string")
    ]
    assert first["rows"] == expected

    replayed = json.loads(json.dumps({**plan, "rows": first["rows"]}))
    jsonschema.validate(instance=replayed, schema=_load_schema())
    second = validate_layout_plan(replayed, bandgap_digest)
    assert second["rows"] == first["rows"]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda row: None, id="both-null"),
        pytest.param(lambda row: row.update(spacing_um=0.0), id="zero-spacing"),
        pytest.param(lambda row: row.update(spacing_um=1.25), id="numeric-spacing"),
        pytest.param(lambda row: row.update(margin_um=0.0), id="zero-margin"),
        pytest.param(lambda row: row.update(margin_um=0.75), id="numeric-margin"),
        pytest.param(
            lambda row: row.update(spacing_um=0.0, margin_um=0.75), id="both-numeric"
        ),
    ],
)
def test_replayed_rows_conform_to_published_schema(bandgap_digest, mutate):
    # issue #8660: the published schema accepts number or null for both
    # spacing_um and margin_um, independently on the same row, and the
    # runtime parser agrees on the normalized result.
    plan = _valid_plan()
    for row in plan["rows"]:
        del row["spacing_um"]
    result = validate_layout_plan(plan, bandgap_digest)
    for row in result["rows"]:
        mutate(row)

    replayed = {**plan, "rows": result["rows"]}
    jsonschema.validate(instance=replayed, schema=_load_schema())
    assert validate_layout_plan(replayed, bandgap_digest)["rows"] == result["rows"]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda row: row.update(spacing_um=-0.5), id="negative-spacing"),
        pytest.param(lambda row: row.update(spacing_um="1.0"), id="string-spacing"),
        pytest.param(lambda row: row.update(spacing_um=True), id="bool-spacing"),
        pytest.param(lambda row: row.update(margin_um=-0.5), id="negative-margin"),
        pytest.param(lambda row: row.update(margin_um="1.0"), id="string-margin"),
        pytest.param(lambda row: row.update(margin_um=True), id="bool-margin"),
    ],
)
def test_row_spacing_and_margin_still_reject_bad_numbers(bandgap_digest, mutate):
    # Making the two fields nullable keeps `minimum: 0` (it applies to numbers
    # only) and admits no other JSON type, so the published schema and the
    # runtime parser still agree that anything but a non-negative number or
    # null is a usage error (exit 2).
    plan = _valid_plan()
    mutate(plan["rows"][0])

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=plan, schema=_load_schema())
    with pytest.raises(LayoutPlanUsageError) as excinfo:
        validate_layout_plan(plan, bandgap_digest)
    assert exit_code_for(excinfo.value) == 2
