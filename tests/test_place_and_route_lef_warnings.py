"""Tests for ``klayout_tools.place_and_route_lef_warnings`` (issue #10982).

OpenROAD skips a technology-LEF rule it does not support, or whose value it
cannot parse, saying so on stdout/stderr and exiting ``0`` -- so a block
could be routed without a rule its own LEF states while the response said
``status: "ok"``. These tests pin the scan point: both disclosure shapes on
either stream, at ``WARNING`` and ``INFO`` level; one record per rule however
many sessions repeat it, including a ``--resume``d stage's retained logs; the
``lef_rule_coverage`` block as a valid version 1 block that reads ``partial``
with a rule and ``full`` without one; ``status`` ``ok_partial``/``ok``/
``failed`` as the common rollup's own rows; and the refusal
``request.fail_on_skipped_lef_rule`` turns a skip into. The canned lines were
captured on OpenROAD ``26Q3-1510-g6cb3f2b704`` with invented LEFs; the live
test re-reads the issue's invented LEF with whatever ``openroad`` is on
``$PATH``. The wiring into ``klt place-and-route`` is
``test_place_and_route_lef_warnings_flow``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route_lef_warnings as lef_warnings
from klayout_tools.coverage import (
    RESULT_FULL,
    RESULT_PARTIAL,
    coverage_rollup,
    coverage_state,
)
from klayout_tools.place_and_route import PlaceAndRouteError

#: Verbatim disclosures from OpenROAD ``26Q3-1510-g6cb3f2b704``.
_ODB_0254 = (
    "[WARNING ODB-0254] unsupported LEF58_SPACING property for layer metA "
    ':"SPACING 0.09 SAMEMASK ; "'
)
_ODB_0256 = (
    "[WARNING ODB-0256] unsupported LEF58_SPACINGTABLE property for layer metA "
    ':"SPACINGTABLE 0.09 0.10 SAMEMASK ;"'
)
_ODB_0388 = (
    "[INFO ODB-0388] unsupported LEF58_CORNERLENGTH property for layer metA "
    ':"CORNERLENGTH 0.05 ;"'
)
_ODB_0279 = (
    "[WARNING ODB-0279] parse mismatch in layer property LEF58_MINSTEP for "
    'layer metA : "MINSTEP notanumber ;"'
)

_SCAN = 'lef_rule_skip_scan:["{}"]'


def _records(*lines: str) -> list[lef_warnings.LefRuleSkip]:
    return lef_warnings.lef_rule_skip_records("\n".join(lines))


def _stages(*names: str) -> list[dict[str, str]]:
    return [{"name": name} for name in names]


def _partial_block() -> dict:
    return lef_warnings.lef_rule_coverage(
        _stages("floorplan", "place"), _records(_ODB_0279, _ODB_0388, _ODB_0254)
    )


# --- Parsing and accumulation. ---


def test_parse_unsupported_property_disclosure():
    assert lef_warnings.parse_lef_rule_skip(f"  {_ODB_0254}  \n") == {
        "layer": "metA",
        "property": "LEF58_SPACING",
        "code": "ODB-0254",
        "kind": "unsupported",
        "level": "warning",
        "message": _ODB_0254,
    }


def test_parse_reports_the_code_of_the_line_not_a_fixed_list():
    """OpenROAD numbers the disclosure per property, so the shape is matched
    and the code read off the line."""
    assert lef_warnings.parse_lef_rule_skip(_ODB_0256)["code"] == "ODB-0256"
    info = lef_warnings.parse_lef_rule_skip(_ODB_0388)
    assert (info["code"], info["kind"], info["level"]) == (
        "ODB-0388",
        "unsupported",
        "info",
    )
    assert lef_warnings.parse_lef_rule_skip(_ODB_0279)["level"] == "warning"


def test_parse_mismatch_is_its_own_kind():
    record = lef_warnings.parse_lef_rule_skip(_ODB_0279)
    assert (record["layer"], record["property"], record["code"]) == (
        "metA",
        "LEF58_MINSTEP",
        "ODB-0279",
    )
    assert record["kind"] == "parse_mismatch"


@pytest.mark.parametrize(
    "line",
    [
        "[WARNING ODB-0253] some other ODB diagnostic",
        '[ERROR ODB-0254] unsupported LEF58_SPACING property for layer metA :"x"',
        '[INFO ODB-0388] unsupported MYPROP property for layer metA :"custom ;"',
        "[INFO ODB-0227] LEF file: /pdk/install/x.tlef, created 1 layers",
        "[WARNING STA-1253] lib.lib line 4021, table_template t7 not found.",
    ],
)
def test_parse_ignores_every_other_line(line):
    """A user property is not a rule, an error is not a skip, and unrelated
    engine lines -- Liberty's included -- are left to their own readers."""
    assert lef_warnings.parse_lef_rule_skip(line) is None


def test_records_keep_each_rule_once_across_streams():
    records = lef_warnings.lef_rule_skip_records(
        f"{_ODB_0254}\n", "", f"{_ODB_0254}\n{_ODB_0279}\n"
    )
    assert [(r["property"], r["code"]) for r in records] == [
        ("LEF58_SPACING", "ODB-0254"),
        ("LEF58_MINSTEP", "ODB-0279"),
    ]


def test_merge_keeps_the_first_message_of_a_repeated_rule():
    respaced = _ODB_0254.replace('metA :"', 'metA : "')
    records = lef_warnings.merge_lef_rule_skip_records(
        _records(_ODB_0254), respaced, _ODB_0256
    )
    assert [r["message"] for r in records] == [_ODB_0254, _ODB_0256]


def test_skipped_rules_are_sorted_by_identity():
    rules = lef_warnings.skipped_lef_rules(_records(_ODB_0254, _ODB_0279, _ODB_0388))
    assert [r["property"] for r in rules] == [
        "LEF58_CORNERLENGTH",
        "LEF58_MINSTEP",
        "LEF58_SPACING",
    ]


# --- Coverage block, status and warnings. ---


def test_coverage_block_is_partial_and_valid():
    block = _partial_block()
    assert block["scope"] == "lef_rule_skips"
    assert block["known"] is True
    assert block["checked"] == [_SCAN.format("floorplan"), _SCAN.format("place")]
    assert block["skipped"] == [
        {
            "id": 'lef_rule:["metA","LEF58_CORNERLENGTH","ODB-0388"]',
            "reason": "engine_unsupported_rule",
        },
        {
            "id": 'lef_rule:["metA","LEF58_MINSTEP","ODB-0279"]',
            "reason": "engine_rule_parse_mismatch",
        },
        {
            "id": 'lef_rule:["metA","LEF58_SPACING","ODB-0254"]',
            "reason": "engine_unsupported_rule",
        },
    ]
    assert [r["property"] for r in block["skipped_rules"]] == [
        "LEF58_CORNERLENGTH",
        "LEF58_MINSTEP",
        "LEF58_SPACING",
    ]
    assert block["inapplicable"] == []
    assert block["unknown"] == []
    assert block["nothing_checked"] is False
    assert block["nothing_checked_reasons"] == []
    assert coverage_state({"coverage": block}) == RESULT_PARTIAL
    schema = json.loads(
        (Path(__file__).parents[1] / "docs/schemas/coverage.schema.json").read_text()
    )
    jsonschema.validate(block, schema)


def test_coverage_block_is_full_without_a_skipped_rule():
    block = lef_warnings.lef_rule_coverage(_stages("floorplan"), [])
    assert block["skipped"] == []
    assert block["skipped_rules"] == []
    assert coverage_state({"coverage": block}) == RESULT_FULL


def test_status_is_the_common_rollups_row_in_this_verbs_vocabulary():
    partial = _partial_block()
    full = lef_warnings.lef_rule_coverage(_stages("floorplan"), [])
    assert coverage_rollup({"coverage": partial}).result == RESULT_PARTIAL
    assert coverage_rollup({"coverage": full}).result == RESULT_FULL
    assert lef_warnings.lef_rule_status(partial, failed=False) == "ok_partial"
    assert lef_warnings.lef_rule_status(full, failed=False) == "ok"
    assert lef_warnings.lef_rule_status(partial, failed=True) == "failed"
    assert lef_warnings.lef_rule_status(full, failed=True) == "failed"


def test_aggregate_status_of_the_corner_units():
    aggregate = lef_warnings.aggregate_status
    assert lef_warnings.SUCCESS_STATUSES == ("ok", "ok_partial")
    assert aggregate(["ok", "ok"]) == "ok"
    assert aggregate(["ok", "ok_partial"]) == "ok_partial"
    assert aggregate(["ok_partial", "failed", "ok"]) == "failed"


def test_corner_helpers_split_units_on_success_not_on_partial():
    units = [
        {"corner": "a", "status": "ok"},
        {"corner": "b", "status": "ok_partial"},
        {"corner": "c", "status": "failed"},
    ]
    assert lef_warnings.failed_corners(units) == ["c"]
    assert [unit["corner"] for unit in lef_warnings.successful_units(units)] == [
        "a",
        "b",
    ]


def test_warning_names_each_rule_or_says_nothing():
    assert lef_warnings.lef_rule_warning([]) is None
    assert lef_warnings.lef_rule_response_warnings([]) == []
    (warning,) = lef_warnings.lef_rule_response_warnings(_records(_ODB_0254))
    assert "1 technology LEF rule " in warning
    assert "metA LEF58_SPACING [ODB-0254]" in warning
    assert "ok_partial" in warning
    both = lef_warnings.lef_rule_warning(_records(_ODB_0254, _ODB_0279))
    assert "2 technology LEF rules" in both
    assert "metA LEF58_MINSTEP [ODB-0279]" in both


def test_warning_and_refusal_name_a_bounded_number_of_rules():
    lines = [_ODB_0254.replace("metA", f"met{index}") for index in range(6)]
    (warning,) = lef_warnings.lef_rule_response_warnings(_records(*lines))
    assert "met0 LEF58_SPACING [ODB-0254]" in warning
    assert "met4 LEF58_SPACING [ODB-0254]" in warning
    assert "met5 LEF58_SPACING" not in warning
    assert "and 1 more" in warning
    with pytest.raises(PlaceAndRouteError) as refused:
        lef_warnings.refuse_skipped_lef_rules(_records(*lines), stage="floorplan")
    assert "and 1 more" in str(refused.value)


# --- Stage-loop entry points and the refusal. ---


def test_after_stage_collects_and_refuses_only_when_asked():
    clean = fake_completed(stdout="no rule here\n")
    records = lef_warnings.after_stage(
        None, "floorplan", fake_completed(stderr=_ODB_0254), False
    )
    assert [r["property"] for r in records] == ["LEF58_SPACING"]
    assert lef_warnings.after_stage(None, "floorplan", clean, True) == []
    with pytest.raises(PlaceAndRouteError):
        lef_warnings.after_stage(
            None, "floorplan", fake_completed(stdout=_ODB_0254), True
        )
    with pytest.raises(PlaceAndRouteError):
        # a rule an earlier stage disclosed still refuses the later one
        lef_warnings.after_stage(records, "place", clean, True)
    assert len(lef_warnings.after_stage(records, "place", clean, False)) == 1


def test_refusal_names_each_rule_with_a_code_and_details():
    with pytest.raises(PlaceAndRouteError) as refused:
        lef_warnings.refuse_skipped_lef_rules(_records(_ODB_0254), stage="floorplan")
    error = refused.value
    assert error.code == "lef_rule_skipped"
    assert "openroad skipped 1 technology LEF rule at the 'floorplan' stage" in str(
        error
    )
    assert "metA LEF58_SPACING [ODB-0254]" in str(error)
    assert "request.fail_on_skipped_lef_rule is true" in str(error)
    assert error.details == {
        "stage": "floorplan",
        "lef_rule_skips": _records(_ODB_0254),
    }
    assert lef_warnings.refuse_skipped_lef_rules([], stage="floorplan") is None


def test_resumed_recovers_retained_logs(tmp_path):
    """A `--resume`d stage's disclosures survive only in the retained
    `openroad-logs` -- both streams are read, a missing log contributes
    nothing, and the strict flag refuses from them."""
    logs_root = tmp_path / "openroad-logs" / "abc123"
    logs_root.mkdir(parents=True)
    (logs_root / "stdout.log").write_text(f"{_ODB_0254}\n", encoding="utf-8")
    (logs_root / "stderr.log").write_text(f"{_ODB_0279}\n", encoding="utf-8")
    logs = [{"invocation_id": "abc123"}, {"invocation_id": "gone"}]

    records = lef_warnings.resumed(None, "floorplan", logs, str(tmp_path), False)

    assert sorted(r["property"] for r in records) == [
        "LEF58_MINSTEP",
        "LEF58_SPACING",
    ]
    assert (
        lef_warnings.resumed(
            None, "floorplan", [{"invocation_id": "gone"}], str(tmp_path), False
        )
        == []
    )
    with pytest.raises(PlaceAndRouteError) as refused:
        lef_warnings.resumed(None, "floorplan", logs, str(tmp_path), True)
    assert refused.value.details["stage"] == "floorplan"


def test_request_flag_is_a_boolean_defaulting_to_false():
    validate = lef_warnings.validate_fail_on_skipped_lef_rule
    assert validate(None) is False
    assert validate(True) is True
    for value in ("yes", 1, [], {}):
        with pytest.raises(
            PlaceAndRouteError,
            match="request.fail_on_skipped_lef_rule must be a boolean",
        ):
            validate(value)


# --- Live OpenROAD. ---


_INVENTED_LEF = """\
VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
PROPERTYDEFINITIONS
  LAYER LEF58_SPACING STRING ;
END PROPERTYDEFINITIONS
LAYER metA
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  MASK 2 ;
  PITCH 0.1 ;
  WIDTH 0.05 ;
  SPACING 0.05 ;
  PROPERTY LEF58_SPACING "SPACING 0.09 SAMEMASK ;" ;
END metA
SITE unit
  CLASS CORE ;
  SYMMETRY Y ;
  SIZE 0.1 BY 0.1 ;
END unit
END LIBRARY
"""

_PLAIN_LEF = """\
VERSION 5.8 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
LAYER metB
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  PITCH 0.1 ;
  WIDTH 0.05 ;
  SPACING 0.05 ;
END metB
SITE unit
  CLASS CORE ;
  SIZE 0.1 BY 0.1 ;
END unit
END LIBRARY
"""

#: The live tier's gate, as ``test_place_and_route`` defines it: a real
#: ``openroad`` on ``$PATH`` and no local opt-out.
_HAVE_OPENROAD = shutil.which("openroad") is not None and (
    os.environ.get("KLT_SKIP_OPENROAD_TESTS") != "1"
)


@pytest.mark.skipif(not _HAVE_OPENROAD, reason="openroad is not installed")
def test_live_openroad_discloses_the_invented_lef_once(tmp_path):
    (tmp_path / "metA.lef").write_text(_INVENTED_LEF, encoding="utf-8")
    (tmp_path / "metB.lef").write_text(_PLAIN_LEF, encoding="utf-8")
    (tmp_path / "probe.tcl").write_text(
        f"read_lef {tmp_path}/metA.lef\nread_lef {tmp_path}/metB.lef\nexit\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        ["openroad", "-exit", "-no_init", str(tmp_path / "probe.tcl")],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    # The read succeeds: a skip is a disclosure, never an engine failure.
    assert completed.returncode == 0
    records = lef_warnings.lef_rule_skip_records(completed.stdout, completed.stderr)
    assert [(r["layer"], r["property"], r["code"], r["kind"]) for r in records] == [
        ("metA", "LEF58_SPACING", "ODB-0254", "unsupported")
    ]
    assert (
        lef_warnings.lef_rule_status(
            lef_warnings.lef_rule_coverage(_stages("floorplan"), records), failed=False
        )
        == "ok_partial"
    )
