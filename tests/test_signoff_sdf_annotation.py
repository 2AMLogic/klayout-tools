"""Stored FV metadata must not gain post-layout credit through JSON truthiness,
and the opt-in ``require_sdf_delay_complete`` that refuses dropped SDF delay
(issue #9512)."""

import json
import sys

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_signoff, build_tier_report
from klayout_tools.signoff_sdf_delay import (
    SDF_ZERO_DELAY_DROPPED_CLASSES,
    sdf_delay_refusal,
)
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    PEX_PASS_ENVELOPE,
    STA_MULTI_CORNER_CLEAN_ENVELOPE,
    _write,
)


def _passing_regression():
    """Complete counts also satisfy the stricter FV execution contract."""
    return {
        "schema_version": 1,
        "status": "pass",
        "test_count": 3,
        "passed_count": 2,
        "failed_count": 0,
        "skipped_count": 1,
        "tests": [
            {"name": "first", "status": "passed"},
            {"name": "second", "status": "passed"},
            {"name": "optional", "status": "skipped"},
        ],
        "environment": {"sdf": {"annotated": True, "corner": "typ"}},
    }


def _assert_annotation_credit(tmp_path, envelope, *, annotated, corner="typ"):
    # Both public consumers parse the saved JSON, as with old or external
    # producers. Only optional annotation metadata varies across these cases.
    path = tmp_path / "functional.json"
    path.write_text(json.dumps(envelope, allow_nan=False), encoding="utf-8")
    plain = build_signoff([str(path)])
    assert plain["status"] == "pass"
    check = plain["checks"][0]
    assert check["passed"] is True
    assert check["kind"] == "functional-verification"
    assert check["detail"]["sdf_annotated"] is annotated
    assert check["detail"]["sdf_corner"] == corner
    assert check["detail"]["passed_count"] == 2
    assert check["detail"]["skipped_count"] == 1

    # Digital item 5 needs STA plus the functional suite (issue #3741).
    sta_path = tmp_path / "sta.json"
    sta_path.write_text(json.dumps(STA_MULTI_CORNER_CLEAN_ENVELOPE), encoding="utf-8")
    tier = build_tier_report(
        {
            "block": "sdf-domain",
            "kind": "digital",
            "evidence": {"5": [str(path), str(sta_path)], "7": str(path)},
        }
    )
    items = {item["id"]: item for item in tier["items"]}
    assert items[5]["status"] == "met"
    assert items[5]["citation"]["kind"] == "functional-verification"
    assert items[7]["status"] == ("met" if annotated else "unmet")
    assert items[7]["reason"] == (None if annotated else "not_post_layout")
    if annotated:
        assert items[7]["citation"]["kind"] == "functional-verification"
    else:
        assert items[7]["citation"] is None


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        None,
        "",
        "false",
        "true",
        " ",
        0,
        1,
        -1,
        0.0,
        1.0,
        [],
        [False],
        {},
        {"failed": True},
    ],
)
def test_annotation_credit_requires_json_true(tmp_path, value):
    envelope = _passing_regression()
    envelope["environment"]["sdf"]["annotated"] = value
    _assert_annotation_credit(tmp_path, envelope, annotated=value is True)


@pytest.mark.parametrize("field", ["environment", "sdf"])
@pytest.mark.parametrize(
    "value", [None, True, False, "", "malformed", 0, 1, 1.0, [], [True], {}]
)
def test_malformed_metadata_container_cannot_qualify(tmp_path, field, value):
    envelope = _passing_regression()
    parent = envelope if field == "environment" else envelope["environment"]
    parent[field] = value
    _assert_annotation_credit(tmp_path, envelope, annotated=False, corner=None)


@pytest.mark.parametrize("field", ["environment", "sdf", "annotated"])
def test_missing_annotation_metadata_cannot_qualify(tmp_path, field):
    envelope = _passing_regression()
    parent = envelope
    if field != "environment":
        parent = parent["environment"]
    if field == "annotated":
        parent = parent["sdf"]
    del parent[field]
    _assert_annotation_credit(
        tmp_path,
        envelope,
        annotated=False,
        corner="typ" if field == "annotated" else None,
    )


# --- require_sdf_delay_complete (issue #9512) --------------------------------

#: `environment.sdf.dropped` classes that cannot change a simulated delay.
_ZERO_DELAY_CLASSES = (
    "timingcheck",
    "zero_delay_alias_port_interconnect",
    "zero_delay_physical_only_interconnect",
    "zero_delay_bus_port_source_interconnect",
    "zero_delay_internal_bus_net_interconnect",
)
#: The five classes that omit SDF module-path delay, the requested net-delay-only
#: mode, and a class this build has never heard of (fails closed).
_REFUSED_CLASSES = (
    "iopath_cond_expression",
    "iopath_cond_unsupported",
    "iopath_ifnone_edge_modpath",
    "iopath_bus_bit_modpath",
    "iopath_empty_delay",
    "iopath_interconnect_only",
    "a_future_class",
)
_MALFORMED_DROPPED = [None, [], ["timingcheck"], "", "none", 0, 1, False, True]
_ABSENT = object()
_OPTION = {"require_sdf_delay_complete": True}


def _dropped_map(counts=None, **more):
    """A `dropped` map in the producer's own `{count, reason}` shape."""
    return {
        klass: {"count": count, "reason": "why"}
        for klass, count in {**(counts or {}), **more}.items()
    }


def _annotated(dropped=_ABSENT):
    """A passing, SDF-annotated regression; `dropped` is `environment.sdf.dropped`
    (absent by default, exactly as `_passing_regression` writes it)."""
    envelope = _passing_regression()
    if dropped is not _ABSENT:
        envelope["environment"]["sdf"]["dropped"] = dropped
    return envelope


def _grade(tmp_path, evidence, item="7"):
    tier = build_tier_report(
        {"block": "sdf-domain", "kind": "digital", "evidence": {item: evidence}}
    )
    return next(i for i in tier["items"] if i["id"] == int(item.split(".")[0]))


def _cat(path):
    """A command-backed entry whose stdout is the envelope at `path`."""
    return {"command": [sys.executable, "-c", f"print(open({path!r}).read())"]}


def test_allow_list_is_exactly_the_documented_zero_delay_classes():
    assert SDF_ZERO_DELAY_DROPPED_CLASSES == frozenset(_ZERO_DELAY_CLASSES)
    assert not SDF_ZERO_DELAY_DROPPED_CLASSES & set(_REFUSED_CLASSES)


def test_annotation_credit_ignores_every_dropped_class_by_default(tmp_path):
    """The gap the issue names: a run that dropped module-path delay grades
    item 7 `met` exactly like a clean one, unless the entry opts in."""
    for dropped in (_dropped_map({"iopath_cond_expression": 10193}), {}):
        path = _write(tmp_path, "fv.json", _annotated(dropped))
        item = _grade(tmp_path, path)
        assert (item["status"], item["reason"]) == ("met", None)
        assert item["citation"]["kind"] == "functional-verification"


@pytest.mark.parametrize(
    "dropped",
    [
        {},
        *(_dropped_map({klass: 3}) for klass in _ZERO_DELAY_CLASSES),
        *(_dropped_map({klass: 3}) for klass in _REFUSED_CLASSES),
        *_MALFORMED_DROPPED,
        pytest.param(_ABSENT, id="<absent>"),
    ],
    ids=str,
)
def test_option_absent_or_false_grades_byte_identically(tmp_path, dropped):
    path = _write(tmp_path, "fv.json", _annotated(dropped))
    without = _grade(tmp_path, {"file": path})
    with_false = _grade(tmp_path, {"file": path, "require_sdf_delay_complete": False})
    assert (without["status"], without["reason"]) == ("met", None)
    assert json.dumps(with_false, sort_keys=True) == json.dumps(without, sort_keys=True)
    assert "sdf_delay_dropped" not in (without.get("detail") or {})


@pytest.mark.parametrize(
    "dropped",
    [{}, *(_dropped_map({klass: 3}) for klass in _ZERO_DELAY_CLASSES)],
    ids=str,
)
def test_option_passes_an_annotated_run_with_only_zero_delay_drops(tmp_path, dropped):
    path = _write(tmp_path, "fv.json", _annotated(dropped))
    item = _grade(tmp_path, {"file": path, **_OPTION})
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["kind"] == "functional-verification"
    assert "sdf_delay_dropped" not in (item.get("detail") or {})


@pytest.mark.parametrize("klass", _REFUSED_CLASSES)
@pytest.mark.parametrize("backed", ["file", "command"])
def test_option_refuses_any_class_outside_the_allow_list(tmp_path, klass, backed):
    path = _write(tmp_path, "fv.json", _annotated(_dropped_map({klass: 7})))
    entry = {"file": path} if backed == "file" else _cat(path)
    item = _grade(tmp_path, {**entry, **_OPTION})
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["citation"] is None
    assert item["detail"] == {"sdf_delay_dropped": [{"class": klass, "count": 7}]}


def test_refusal_lists_each_offending_class_sorted_with_its_own_count(tmp_path):
    dropped = {
        **_dropped_map(
            timingcheck=1,
            iopath_cond_expression=10193,
            iopath_interconnect_only=16361,
        ),
        "iopath_ifnone_edge_modpath": {"reason": "no count"},
        "iopath_bus_bit_modpath": {"count": "12"},
        "iopath_empty_delay": {"count": True},
        "zero_delay_alias_port_interconnect": None,
    }
    path = _write(tmp_path, "fv.json", _annotated(dropped))
    item = _grade(tmp_path, {"file": path, **_OPTION})
    assert item["detail"] == {
        "sdf_delay_dropped": [
            {"class": "iopath_bus_bit_modpath", "count": None},
            {"class": "iopath_cond_expression", "count": 10193},
            {"class": "iopath_empty_delay", "count": None},
            {"class": "iopath_ifnone_edge_modpath", "count": None},
            {"class": "iopath_interconnect_only", "count": 16361},
        ]
    }


@pytest.mark.parametrize("dropped", _MALFORMED_DROPPED, ids=str)
def test_non_object_dropped_fails_closed_under_the_option(tmp_path, dropped):
    path = _write(tmp_path, "fv.json", _annotated(dropped))
    item = _grade(tmp_path, {"file": path, **_OPTION})
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["citation"] is None
    assert item["detail"] == {
        "sdf_delay_dropped": [],
        "sdf_dropped_malformed": {
            "dropped": dropped,
            "problem": "environment.sdf.dropped is not an object",
        },
    }


def test_missing_dropped_fails_closed_under_the_option(tmp_path):
    path = _write(tmp_path, "fv.json", _annotated())
    item = _grade(tmp_path, {"file": path, **_OPTION})
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"] == {
        "sdf_delay_dropped": [],
        "sdf_dropped_malformed": {
            "dropped": None,
            "problem": "environment.sdf.dropped is missing",
        },
    }


@pytest.mark.parametrize("sdf", [None, {"annotated": False}, {"annotated": "true"}])
def test_unannotated_run_still_reports_not_post_layout_first(tmp_path, sdf):
    envelope = _passing_regression()
    envelope["environment"]["sdf"] = sdf
    path = _write(tmp_path, "fv.json", envelope)
    item = _grade(tmp_path, {"file": path, **_OPTION})
    assert (item["status"], item["reason"]) == ("unmet", "not_post_layout")
    assert "detail" not in item  # the SDF-delay refusal never ran


@pytest.mark.parametrize("value", ["yes", "true", 1, 0, None, [], {}])
def test_non_boolean_option_is_invalid_evidence(tmp_path, value):
    path = _write(tmp_path, "fv.json", _annotated({}))
    item = _grade(tmp_path, {"file": path, "require_sdf_delay_complete": value})
    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")


def test_option_is_a_no_op_on_other_kinds(tmp_path):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    item = _grade(tmp_path, {"file": pex, **_OPTION})
    assert (item["status"], item["reason"]) == ("met", None)
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    item = _grade(tmp_path, {"file": drc, **_OPTION}, item="3")
    assert (item["status"], item["reason"]) == ("met", None)


def test_wrong_kind_outranks_the_option(tmp_path):
    """Item 3 never accepts a functional-verification citation: that is the
    more fundamental problem, exactly as for `not_post_layout`."""
    path = _write(tmp_path, "fv.json", _annotated(_dropped_map(a_future_class=1)))
    item = _grade(tmp_path, {"file": path, **_OPTION}, item="3")
    assert (item["status"], item["reason"]) == ("unmet", "wrong_kind")


def test_option_applies_wherever_the_kind_is_accepted(tmp_path):
    """Item 5's digital functional half is the other FV consumer; an entry
    that opted in is graded by the same rule there."""
    path = _write(tmp_path, "fv.json", _annotated(_dropped_map(a_future_class=1)))
    sta = _write(tmp_path, "sta.json", STA_MULTI_CORNER_CLEAN_ENVELOPE)
    clean = _write(tmp_path, "clean.json", _annotated({}))
    refused = _grade(tmp_path, [{"file": path, **_OPTION}, sta], item="5.digital")
    assert (refused["status"], refused["reason"]) == ("unmet", "check_failed")
    accepted = _grade(tmp_path, [{"file": clean, **_OPTION}, sta], item="5.digital")
    assert (accepted["status"], accepted["reason"]) == ("met", None)


def test_refusal_predicate_is_off_unless_literally_true_and_kind_scoped():
    envelope = _annotated(_dropped_map(iopath_cond_expression=2))
    spec = {"require_sdf_delay_complete": True}
    assert sdf_delay_refusal("functional-verification", spec, envelope) == (
        "unmet",
        "check_failed",
        None,
        {"sdf_delay_dropped": [{"class": "iopath_cond_expression", "count": 2}]},
    )
    for off in (
        {},
        {"require_sdf_delay_complete": False},
        {"require_sdf_delay_complete": "true"},
    ):
        assert sdf_delay_refusal("functional-verification", off, envelope) is None
    assert sdf_delay_refusal("pex", spec, envelope) is None
    assert sdf_delay_refusal("functional-verification", spec, _annotated({})) is None


def test_cli_manifest_reports_the_dropped_classes(tmp_path, capsys):
    path = _write(
        tmp_path, "fv.json", _annotated(_dropped_map(iopath_cond_expression=10193))
    )
    manifest = _write(
        tmp_path,
        "manifest.json",
        {
            "block": "scratch",
            "kind": "digital",
            "evidence": {"7": {"file": path, **_OPTION}},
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
    assert code == 3
    report = json.loads(capsys.readouterr().out)
    item = next(item for item in report["items"] if item["id"] == 7)
    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"] == {
        "sdf_delay_dropped": [{"class": "iopath_cond_expression", "count": 10193}]
    }
