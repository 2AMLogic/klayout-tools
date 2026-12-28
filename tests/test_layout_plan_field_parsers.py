"""Direct tests for the request-field parsers (``netlist``, ``pdk``,
``options``, ``rows``, ``abutment``) that were split out of ``layout_plan.py``
into ``layout_plan_fields``, plus the document-level entry points that call
them. The ``device_groups[]`` parsers are covered by the sibling
``test_layout_plan_group_parsers.py``.

The end-to-end behaviour is covered by ``test_layout_plan.py``; these pin the
parts a whole-document test rarely reaches: the exact message and exception
class of each malformed-document path, and the order checks run in (the first
fault in a multi-fault document is the one reported).
"""

from __future__ import annotations

import pytest

from klayout_tools.layout_plan import (
    LayoutPlanError,
    LayoutPlanUsageError,
    validate_layout_plan,
    validate_layout_plan_document,
)
from klayout_tools.layout_plan_fields import (
    parse_abutment,
    parse_netlist,
    parse_options,
    parse_pdk,
    parse_rows,
)

GROUP_IDS = {"a", "b"}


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


# --- netlist / pdk / options ------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ([], "request.netlist must be a JSON object"),
        (
            {"path": "a.sp", "bogus": 1},
            "request.netlist has unknown field(s): bogus -- "
            "allowed: deck, device_map, form, path, top",
        ),
        (
            {},
            "request.netlist.path is required and must be a non-empty string",
        ),
        (
            {"path": "a.sp", "top": ""},
            "request.netlist.top must be a non-empty string when given",
        ),
        (
            {"path": "a.sp", "form": "x"},
            "request.netlist.form must be one of 'plain-element', 'subckt-call'",
        ),
        (
            {"path": "a.sp", "deck": 1},
            "request.netlist.deck must be a non-empty string when given",
        ),
        (
            {"path": "a.sp", "device_map": []},
            "request.netlist.device_map must be a JSON object",
        ),
    ],
)
def test_parse_netlist_rejects_malformed(raw, message):
    _usage(parse_netlist, raw, message=message)


def test_parse_netlist_fills_defaults():
    assert parse_netlist({"path": "a.sp"}) == {
        "path": "a.sp",
        "top": None,
        "form": "plain-element",
        "deck": None,
        "device_map": None,
    }


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ([], "request.pdk must be a JSON object"),
        (
            {"name": "x"},
            "request.pdk has unknown field(s): name -- allowed: root, variant",
        ),
        ({"variant": 1}, "request.pdk.variant must be a string when given"),
        ({"root": 1}, "request.pdk.root must be a string when given"),
    ],
)
def test_parse_pdk_rejects_malformed(raw, message):
    _usage(parse_pdk, raw, message=message)


def test_parse_pdk_defaults_and_echo():
    assert parse_pdk(None) == {"variant": None, "root": None}
    assert parse_pdk({"variant": "sky130A"}) == {"variant": "sky130A", "root": None}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ([], "request.options must be a JSON object"),
        (
            {"cell_name": ""},
            "request.options.cell_name must be a non-empty string when given",
        ),
        (
            {"output": 3},
            "request.options.output must be a non-empty string when given",
        ),
    ],
)
def test_parse_options_rejects_malformed(raw, message):
    _usage(parse_options, raw, message=message)


# --- rows -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("x", "request.rows must be an array"),
        ([1], "request.rows[0] must be a JSON object"),
        ([{}], "request.rows[0].order must be a non-empty array of strings"),
        (
            [{"order": ["a", ""]}],
            "request.rows[0].order must be a non-empty array of strings",
        ),
        (
            [{"order": ["a"], "spacing_um": "1"}],
            "request.rows[0].spacing_um must be a number",
        ),
        (
            [{"order": ["a"], "spacing_um": True}],
            "request.rows[0].spacing_um must be a number",
        ),
        (
            [{"order": ["a"], "spacing_um": -1}],
            "request.rows[0].spacing_um must be >= 0",
        ),
        (
            [{"order": ["a"], "align": "middle"}],
            "request.rows[0].align must be one of bottom, center, top",
        ),
        (
            [{"order": ["a"], "margin_um": "1"}],
            "request.rows[0].margin_um must be a number",
        ),
        (
            [{"order": ["a"], "margin_um": -0.5}],
            "request.rows[0].margin_um must be >= 0",
        ),
        # The second row names the index, not the first.
        (
            [{"order": ["a"]}, {"order": "a"}],
            "request.rows[1].order must be a non-empty array of strings",
        ),
        # Multi-fault rows report the first fault in check order:
        # order, spacing_um, align, margin_um.
        (
            [{"order": ["a"], "spacing_um": -1, "align": "middle"}],
            "request.rows[0].spacing_um must be >= 0",
        ),
        (
            [{"order": ["a"], "align": "middle", "margin_um": -1}],
            "request.rows[0].align must be one of bottom, center, top",
        ),
    ],
)
def test_parse_rows_usage_errors(raw, message):
    _usage(parse_rows, raw, GROUP_IDS, message=message)


def test_parse_rows_unknown_group_is_an_application_error():
    _reference(
        parse_rows,
        [{"order": ["a", "nope"]}],
        GROUP_IDS,
        message="request.rows[0].order references unknown device_groups id 'nope'",
    )


def test_parse_rows_shape_error_wins_over_reference_error():
    # A malformed margin is reported before the unknown group is looked at.
    _usage(
        parse_rows,
        [{"order": ["nope"], "margin_um": -1}],
        GROUP_IDS,
        message="request.rows[0].margin_um must be >= 0",
    )


def test_parse_rows_normalises_numbers_and_defaults():
    assert parse_rows(None, GROUP_IDS) == []
    assert parse_rows(
        [{"order": ["a", "b"], "spacing_um": 2, "margin_um": 0}], GROUP_IDS
    ) == [{"order": ["a", "b"], "spacing_um": 2.0, "align": "bottom", "margin_um": 0.0}]
    # An absent *and* an explicit-null margin both mean "derive it later", and
    # spacing_um behaves the same way (#8613, #8660): omission and null are
    # interchangeable, so a normalized row echoed with `spacing_um: null`
    # parses again when it is resubmitted as a request.
    for row in (
        {"order": ["a"]},
        {"order": ["a"], "spacing_um": None},
        {"order": ["a"], "margin_um": None},
        {"order": ["a"], "spacing_um": None, "margin_um": None},
    ):
        (parsed,) = parse_rows([row], GROUP_IDS)
        assert parsed["margin_um"] is None
        assert parsed["spacing_um"] is None
    # An explicit number -- 0.0 (a flush row) or positive -- is never "derive".
    (parsed,) = parse_rows([{"order": ["a"], "spacing_um": 0}], GROUP_IDS)
    assert parsed["spacing_um"] == 0.0  # explicit flush row, not "derive"
    (parsed,) = parse_rows([{"order": ["a"], "spacing_um": 1.5}], GROUP_IDS)
    assert parsed["spacing_um"] == 1.5


# --- abutment ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({}, "request.abutment must be an array"),
        ([1], "request.abutment[0] must be a JSON object"),
        (
            [{"a": "a"}],
            "request.abutment[0] must have non-empty string 'a'/'b' fields",
        ),
        (
            [{"a": "", "b": "b"}],
            "request.abutment[0] must have non-empty string 'a'/'b' fields",
        ),
        (
            [{"a": "a", "b": "b", "edge": "middle"}],
            "request.abutment[0].edge must be one of bottom, left, right, top",
        ),
        (
            [{"a": "a", "b": "b", "edge": "top", "gap_um": "1"}],
            "request.abutment[0].gap_um must be a number",
        ),
        (
            [{"a": "a", "b": "b", "edge": "top", "gap_um": -2}],
            "request.abutment[0].gap_um must be >= 0",
        ),
    ],
)
def test_parse_abutment_usage_errors(raw, message):
    _usage(parse_abutment, raw, GROUP_IDS, message=message)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (
            {"a": "nope", "b": "b", "edge": "top"},
            "request.abutment[0].a references unknown device_groups id 'nope'",
        ),
        (
            {"a": "a", "b": "nope", "edge": "top"},
            "request.abutment[0].b references unknown device_groups id 'nope'",
        ),
        (
            {"a": "a", "b": "a", "edge": "top"},
            "request.abutment[0] references the same device_groups id ('a') "
            "for both 'a' and 'b' -- a group cannot abut itself",
        ),
    ],
)
def test_parse_abutment_reference_errors(entry, message):
    _reference(parse_abutment, [entry], GROUP_IDS, message=message)


def test_parse_abutment_defaults_and_echo():
    assert parse_abutment(None, GROUP_IDS) == []
    assert parse_abutment(
        [{"a": "a", "b": "b", "edge": "left", "gap_um": 1}], GROUP_IDS
    ) == [{"a": "a", "b": "b", "edge": "left", "gap_um": 1.0}]
    (entry,) = parse_abutment([{"a": "a", "b": "b", "edge": "top"}], GROUP_IDS)
    assert entry["gap_um"] == 0.0


# --- document-level entry points -------------------------------------------


def test_validate_document_requires_an_object_with_a_netlist():
    _usage(validate_layout_plan_document, [], message="request must be a JSON object")
    _usage(
        validate_layout_plan_document,
        {},
        message="request is missing required field: netlist",
    )


def test_validate_layout_plan_tolerates_a_malformed_digest_device_list():
    request = {"netlist": {"path": "a.sp"}, "device_groups": []}
    # A non-list ``devices`` and non-dict entries are ignored, not crashed on.
    for digest in ({"devices": "x"}, {"devices": [1, {"name": "1"}]}):
        response = validate_layout_plan(request, digest)
        assert response["valid"] is True
        assert response["unmapped_devices"] == []
