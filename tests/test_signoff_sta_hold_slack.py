"""Opt-in ``require_measured_hold_slack`` on `sta` evidence (issue #9742).

Kept out of ``test_signoff.py`` (file-size ratchet); reuses its fixtures.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_sta_geometry import (
    STA_BOOL_OPTIONS,
    sta_failure_detail,
    sta_hold_slack_refusal,
    sta_hold_slack_shortfalls,
)
from test_signoff import (
    FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
    STA_MULTI_CORNER_CLEAN_ENVELOPE,
    STA_MULTI_CORNER_SETUP_VIOLATION_ENVELOPE,
    STA_SINGLE_CORNER_CLEAN_ENVELOPE,
    STA_UNCONSTRAINED_ENVELOPE,
    _grade_sta_item_5,
    _manifest,
    _write,
)

_OPTION = "require_measured_hold_slack"
_MULTI = STA_MULTI_CORNER_CLEAN_ENVELOPE
_FLAT = STA_SINGLE_CORNER_CLEAN_ENVELOPE
_WORST_SETUP, _OTHER = (corner["corner"] for corner in _MULTI["corners"])
_SHAPES = pytest.mark.parametrize("shape", ["multi", "flat"])

#: Sentinel for "the corner carries no ``worst_hold_slack_ns`` key at all".
_MISSING = object()


def _with_hold(scope: dict, hold) -> dict:
    """``scope`` with its ``worst_hold_slack_ns`` set to ``hold``; ``_MISSING``
    deletes the key."""
    entry = dict(scope)
    if hold is _MISSING:
        del entry["worst_hold_slack_ns"]
    else:
        entry["worst_hold_slack_ns"] = hold
    return entry


def _envelope(shape: str, *holds) -> dict:
    """The clean `sta` envelope of ``shape`` with each corner's hold slack
    replaced in corner order (the flat shape has a single corner)."""
    if shape == "flat":
        return _with_hold(_FLAT, holds[0])
    return {
        **_MULTI,
        "corners": [
            _with_hold(corner, hold)
            for corner, hold in zip(_MULTI["corners"], holds, strict=True)
        ],
    }


def _clean(shape: str) -> dict:
    """The untouched clean envelope of ``shape``: every hold slack measured."""
    return _FLAT if shape == "flat" else _MULTI


def _all_corners(shape: str, hold) -> dict:
    """The clean envelope of ``shape`` with every corner's hold slack set to
    ``hold``."""
    return _envelope(shape, *([hold] * (1 if shape == "flat" else 2)))


def _shortfall(corner, hold) -> dict:
    return {"corner": corner, "worst_hold_slack_ns": hold}


def _require(**extra) -> dict:
    return {_OPTION: True, **extra}


# --- default behaviour: the gap this issue closes ---------------------------


@_SHAPES
@pytest.mark.parametrize("hold", [None, _MISSING], ids=["null", "missing"])
def test_unmeasured_hold_slack_reads_as_clean_by_default(tmp_path, shape, hold):
    """The ``None`` allowance: without the opt-in an unmeasured hold slack is
    indistinguishable from a measured, clean one."""
    item = _grade_sta_item_5(tmp_path, _all_corners(shape, hold))
    assert item["status"] == "met"
    assert "detail" not in item
    assert item == _grade_sta_item_5(tmp_path, _clean(shape))


@_SHAPES
def test_false_preserves_the_verdict_and_detail(tmp_path, shape):
    item = _grade_sta_item_5(tmp_path, _all_corners(shape, None), **{_OPTION: False})
    assert item["status"] == "met"
    assert item == _grade_sta_item_5(tmp_path, _clean(shape))


@pytest.mark.parametrize("value", ["true", "yes", 1, 0, None, [True]])
def test_non_boolean_option_is_invalid_evidence(tmp_path, value):
    item = _grade_sta_item_5(tmp_path, _MULTI, **{_OPTION: value})
    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")


# --- require_measured_hold_slack (opt-in) ------------------------------------


@pytest.mark.parametrize("hold", [None, _MISSING], ids=["null", "missing"])
def test_unmeasured_corner_outside_the_worst_setup_corner_is_refused(tmp_path, hold):
    """The shortfall sits on the corner with the *better* setup slack, so a
    worst-setup summary alone would never have shown it."""
    assert _OTHER != min(_MULTI["corners"], key=lambda c: c["worst_slack_ns"])["corner"]
    item = _grade_sta_item_5(tmp_path, _envelope("multi", 0.02011, hold), **_require())
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["citation"] is None
    assert item["detail"] == {
        "sta_hold_slack_unmeasured": [_shortfall(_OTHER, None)],
        "failed_citations": [item["citations_graded"][0]["citation"]],
    }
    assert [(g["status"], g["reason"]) for g in item["citations_graded"]] == [
        ("unmet", "check_failed"),
        ("met", None),
    ]


def test_every_unmeasured_corner_is_listed_in_envelope_order(tmp_path):
    item = _grade_sta_item_5(tmp_path, _envelope("multi", None, _MISSING), **_require())
    assert item["detail"]["sta_hold_slack_unmeasured"] == [
        _shortfall(_WORST_SETUP, None),
        _shortfall(_OTHER, None),
    ]


@pytest.mark.parametrize(
    ("holds", "expected"),
    [
        ((0.02011, "0.03812"), [_shortfall(_OTHER, "0.03812")]),
        (("0.02011", 0.03812), [_shortfall(_WORST_SETUP, "0.02011")]),
        ((0.02011, True), [_shortfall(_OTHER, True)]),
        ((0.02011, [0.03812]), [_shortfall(_OTHER, [0.03812])]),
    ],
    ids=["other-string", "worst-string", "other-bool", "other-list"],
)
def test_malformed_hold_slack_is_listed_on_the_citation_it_already_failed(
    tmp_path, holds, expected
):
    """Malformed data already fails the baseline timing rule; the opt-in makes
    the item name the corner rather than leaving a bare ``check_failed``."""
    item = _grade_sta_item_5(tmp_path, _envelope("multi", *holds), **_require())
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"]["sta_hold_slack_unmeasured"] == expected
    # The baseline rule's own failure detail rides along.
    assert "cited_evidence" in item["detail"]


@pytest.mark.parametrize("options", [{}, {_OPTION: False}], ids=["omitted", "false"])
def test_malformed_hold_slack_keeps_its_default_detail(tmp_path, options):
    item = _grade_sta_item_5(
        tmp_path, _envelope("multi", 0.02011, "0.03812"), **options
    )
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert "sta_hold_slack_unmeasured" not in item["detail"]


@pytest.mark.parametrize("hold", [None, _MISSING], ids=["null", "missing"])
def test_flat_envelope_shortfall_is_identified_as_the_single_corner(tmp_path, hold):
    item = _grade_sta_item_5(tmp_path, _envelope("flat", hold), **_require())
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"]["sta_hold_slack_unmeasured"] == [
        {**_shortfall(None, None), "single_corner": True}
    ]


def test_flat_envelope_shortfall_keeps_its_own_corner_name(tmp_path):
    named = {**_envelope("flat", None), "corner": _OTHER}
    item = _grade_sta_item_5(tmp_path, named, **_require())
    assert item["reason"] == "check_failed"
    assert item["detail"]["sta_hold_slack_unmeasured"] == [_shortfall(_OTHER, None)]


@_SHAPES
@pytest.mark.parametrize(
    "hold", [0, 0.0, 0.03812], ids=["zero-int", "zero-float", "positive"]
)
def test_zero_and_positive_hold_slack_satisfy_the_requirement(tmp_path, shape, hold):
    item = _grade_sta_item_5(tmp_path, _all_corners(shape, hold), **_require())
    assert item["status"] == "met"
    assert "detail" not in item
    assert [g["status"] for g in item["citations_graded"]] == ["met", "met"]


# --- the existing timing rules still govern ----------------------------------


@_SHAPES
def test_negative_hold_slack_fails_without_becoming_a_shortfall(tmp_path, shape):
    """A negative slack is a measurement: the baseline rule fails it and the
    opt-in adds nothing to the detail."""
    item = _grade_sta_item_5(tmp_path, _all_corners(shape, -0.005), **_require())
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert "sta_hold_slack_unmeasured" not in item["detail"]


@pytest.mark.parametrize(
    "envelope",
    [
        STA_MULTI_CORNER_SETUP_VIOLATION_ENVELOPE,
        STA_UNCONSTRAINED_ENVELOPE,
        {**_MULTI, "corners": []},
        {**_MULTI, "corners": ["junk", 5]},
    ],
    ids=["setup-violation", "unconstrained", "no-corners", "malformed-corners"],
)
def test_other_timing_failures_are_unchanged_by_the_opt_in(tmp_path, envelope):
    with_option = _grade_sta_item_5(tmp_path, envelope, **_require())
    assert (with_option["status"], with_option["reason"]) == ("unmet", "check_failed")
    assert "sta_hold_slack_unmeasured" not in with_option["detail"]
    assert with_option == _grade_sta_item_5(tmp_path, envelope)


def test_unmeasured_hold_slack_is_listed_beside_a_failed_status(tmp_path):
    envelope = {**_all_corners("multi", None), "status": "error"}
    item = _grade_sta_item_5(tmp_path, envelope, **_require())
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"]["sta_status"] == "error"
    assert item["detail"]["sta_hold_slack_unmeasured"] == [
        _shortfall(_WORST_SETUP, None),
        _shortfall(_OTHER, None),
    ]


def test_an_earlier_opt_in_shortfall_is_reported_first(tmp_path):
    """The refusal chain keeps its order: annotation, constraints, geometry,
    then measured hold slack."""
    envelope = _all_corners("multi", None)
    envelope["corners"][0]["spef_annotation"] = {
        "annotation_complete": False,
        "annotation_warning": "delay_changed was false: parasitics not applied",
    }
    item = _grade_sta_item_5(
        tmp_path, envelope, require_annotation_complete=True, **_require()
    )
    assert item["reason"] == "check_failed"
    assert "sta_annotation_incomplete" in item["detail"]
    assert "sta_hold_slack_unmeasured" not in item["detail"]


def test_option_has_no_effect_on_a_non_sta_citation(tmp_path):
    sta_path = _write(tmp_path, "sta.json", _MULTI)
    fv_path = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_PASS_ENVELOPE)

    result = build_tier_report(
        _manifest(
            kind="digital", evidence={"5.digital": [sta_path, _require(file=fv_path)]}
        )
    )

    item_5 = next(i for i in result["items"] if i["id"] == 5)
    assert item_5["status"] == "met"


def test_cli_manifest_grades_the_unmeasured_hold_slack_unmet(tmp_path, capsys):
    """The reported gap, end to end: the same envelope is ``met`` without the
    key and ``unmet`` with it."""
    sta_file = _write(tmp_path, "sta.json", _envelope("multi", 0.02011, None))
    fv_file = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_PASS_ENVELOPE)
    for entry, unmet in (({"file": sta_file}, False), (_require(file=sta_file), True)):
        manifest = _write(
            tmp_path,
            "manifest.json",
            {
                "block": "gcd",
                "kind": "digital",
                "evidence": {"5.digital": [entry, fv_file]},
            },
        )
        code = main(
            [
                "signoff",
                "--manifest",
                manifest,
                "--repo-root",
                str(tmp_path),
                "--format",
                "json",
            ]
        )
        assert code == 3  # the other T1 items are uncited either way
        report = json.loads(capsys.readouterr().out)
        item = next(item for item in report["items"] if item["id"] == 5)
        assert item["status"] == ("unmet" if unmet else "met")
        detail = item.get("detail") or {}
        assert detail.get("sta_hold_slack_unmeasured") == (
            [_shortfall(_OTHER, None)] if unmet else None
        )


# --- the predicates ----------------------------------------------------------


def test_option_is_registered_with_the_sta_booleans():
    assert _OPTION in STA_BOOL_OPTIONS


def test_shortfalls_follow_the_baseline_corner_set():
    assert sta_hold_slack_shortfalls(_MULTI) == []
    assert sta_hold_slack_shortfalls(_envelope("multi", None, 0.03812)) == [
        _shortfall(_WORST_SETUP, None)
    ]
    assert sta_hold_slack_shortfalls(_envelope("flat", _MISSING)) == [
        {**_shortfall(None, None), "single_corner": True}
    ]
    # A response with nothing usable to grade has no corner to list.
    assert sta_hold_slack_shortfalls({"corners": []}) == []
    assert sta_hold_slack_shortfalls({"corners": ["junk", 5]}) == []
    # A usable entry beside an unusable one is still graded.
    assert sta_hold_slack_shortfalls(
        {"corners": ["junk", _with_hold(_MULTI["corners"][1], None)]}
    ) == [_shortfall(_OTHER, None)]


def test_refusal_is_off_unless_literally_true_and_only_for_sta():
    unmeasured = _all_corners("multi", None)
    detail = {
        "sta_hold_slack_unmeasured": [
            _shortfall(_WORST_SETUP, None),
            _shortfall(_OTHER, None),
        ]
    }
    assert sta_hold_slack_refusal("sta", {_OPTION: True}, unmeasured) == (
        "unmet",
        "check_failed",
        None,
        detail,
    )
    assert sta_hold_slack_refusal("sta", {}, unmeasured) is None
    assert sta_hold_slack_refusal("sta", {_OPTION: False}, unmeasured) is None
    assert sta_hold_slack_refusal("sta", {_OPTION: "true"}, unmeasured) is None
    assert sta_hold_slack_refusal("drc", {_OPTION: True}, unmeasured) is None
    assert sta_hold_slack_refusal("sta", {_OPTION: True}, _MULTI) is None


def test_failure_detail_merges_status_and_hold_shortfalls():
    failed_status = {**_all_corners("multi", None), "status": "error"}
    assert sta_failure_detail("sta", {_OPTION: True}, failed_status) == {
        "sta_status": "error",
        "sta_hold_slack_unmeasured": [
            _shortfall(_WORST_SETUP, None),
            _shortfall(_OTHER, None),
        ],
    }
    # Off: the status alone. Measured: nothing. Another kind: nothing.
    assert sta_failure_detail("sta", {}, failed_status) == {"sta_status": "error"}
    assert sta_failure_detail("sta", {_OPTION: True}, _MULTI) == {}
    assert sta_failure_detail("drc", {_OPTION: True}, failed_status) == {}
