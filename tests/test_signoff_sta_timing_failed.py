"""``detail.sta_timing_failed``: a ``check_failed`` row over a `klt sta`
citation names the corners that failed timing (issue #10448).

Kept out of ``test_signoff.py`` (file-size ratchet); reuses its fixtures.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.signoff_unmet_text import print_unmet_listings
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_sta_geometry import (
    drop_unrecorded_sta_timing_failed,
    sta_corner_failed_checks,
    sta_timing_failures,
)
from test_output import _stdout_of
from test_signoff import (
    FUNCTIONAL_VERIFICATION_PASS_ENVELOPE,
    STA_MULTI_CORNER_CLEAN_ENVELOPE,
    STA_SINGLE_CORNER_CLEAN_ENVELOPE,
    _manifest,
    _write,
)

_KEY = "sta_timing_failed"
_MULTI = STA_MULTI_CORNER_CLEAN_ENVELOPE
_FLAT = STA_SINGLE_CORNER_CLEAN_ENVELOPE
_SS, _TT = _MULTI["corners"]


def _multi(*overrides: dict) -> dict:
    """The clean two-corner envelope with ``overrides[i]`` applied to corner
    ``i``."""
    return {
        **_MULTI,
        "corners": [
            {**corner, **override}
            for corner, override in zip(_MULTI["corners"], overrides, strict=True)
        ],
    }


#: The issue's case: corner 1 misses setup, corner 2 misses hold.
_BOTH_SIDES = _multi({"worst_slack_ns": -0.12}, {"worst_hold_slack_ns": -0.03})

_SS_ENTRY = {
    "corner": "ss_100C_1v60",
    "timing_status": "constrained",
    "worst_slack_ns": -0.12,
    "worst_hold_slack_ns": 0.02011,
    "failed": ["setup"],
}
_TT_ENTRY = {
    "corner": "tt_025C_1v80",
    "timing_status": "constrained",
    "worst_slack_ns": 0.41233,
    "worst_hold_slack_ns": -0.03,
    "failed": ["hold"],
}


def _item_5(evidence) -> dict:
    result = build_tier_report(_manifest(kind="digital", evidence={"5": evidence}))
    return next(item for item in result["items"] if item["id"] == 5)


# --- the listing ------------------------------------------------------------


def test_each_failing_corner_is_named_with_its_side_in_envelope_order(tmp_path):
    item = _item_5(_write(tmp_path, "sta.json", _BOTH_SIDES))

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert item["detail"][_KEY] == [_SS_ENTRY, _TT_ENTRY]


def test_a_clean_corner_is_not_listed(tmp_path):
    envelope = _multi({}, {"worst_hold_slack_ns": -0.03})

    item = _item_5(_write(tmp_path, "sta.json", envelope))

    assert item["detail"][_KEY] == [_TT_ENTRY]


@pytest.mark.parametrize(
    "fields,failed",
    [
        ({"worst_slack_ns": -1, "worst_hold_slack_ns": -1}, ["setup", "hold"]),
        ({"worst_slack_ns": None}, ["setup"]),
        ({"worst_slack_ns": "0.4"}, ["setup"]),
        ({"worst_hold_slack_ns": "0.4"}, ["hold"]),
        ({"worst_slack_ns": -1, "worst_hold_slack_ns": None}, ["setup"]),
        # The slacks of an unconstrained corner are not read.
        ({"timing_status": "unconstrained", "worst_slack_ns": -1}, ["timing_status"]),
        ({"timing_status": None}, ["timing_status"]),
        ({"worst_slack_ns": 0, "worst_hold_slack_ns": 0}, []),
        ({"worst_hold_slack_ns": None}, []),
    ],
)
def test_failed_names_each_part_of_the_rule(fields, failed):
    assert sta_corner_failed_checks({**_SS, **fields}) == failed


def test_a_flat_envelope_lists_its_single_corner(tmp_path):
    envelope = {**_FLAT, "worst_slack_ns": -0.5}

    item = _item_5(_write(tmp_path, "sta.json", envelope))

    assert item["detail"][_KEY] == [
        {
            "corner": None,
            "timing_status": "constrained",
            "worst_slack_ns": -0.5,
            "worst_hold_slack_ns": 0.03812,
            "failed": ["setup"],
            "single_corner": True,
        }
    ]


def test_a_corner_entry_that_is_not_an_object_is_listed():
    assert sta_timing_failures({"corners": [_TT, "ss"]}) == [
        {
            "corner": None,
            "timing_status": None,
            "worst_slack_ns": None,
            "worst_hold_slack_ns": None,
            "failed": ["timing_status"],
        }
    ]


def test_two_failing_envelopes_name_their_citation(tmp_path):
    first = _write(tmp_path, "a.json", _multi({"worst_slack_ns": -0.12}, {}))
    second = _write(tmp_path, "b.json", _multi({}, {"worst_hold_slack_ns": -0.03}))

    item = _item_5([first, second])

    assert item["detail"][_KEY] == [
        {**_SS_ENTRY, "citation": first},
        {**_TT_ENTRY, "citation": second},
    ]


def test_a_failing_sta_member_behind_another_failure_is_still_named(tmp_path):
    fv = _write(
        tmp_path,
        "fv.json",
        {**FUNCTIONAL_VERIFICATION_PASS_ENVELOPE, "status": "fail"},
    )
    sta = _write(tmp_path, "sta.json", _BOTH_SIDES)

    item = _item_5([fv, sta])

    assert item["reason"] == "check_failed"
    assert item["detail"]["failed_citations"] == [fv, sta]
    assert item["detail"][_KEY] == [
        {**_SS_ENTRY, "citation": sta},
        {**_TT_ENTRY, "citation": sta},
    ]


# --- rows that stay as they were --------------------------------------------


def test_a_passing_citation_has_no_listing(tmp_path):
    fv = _write(tmp_path, "fv.json", FUNCTIONAL_VERIFICATION_PASS_ENVELOPE)
    sta = _write(tmp_path, "sta.json", _MULTI)

    item = _item_5([sta, fv])

    assert item["status"] == "met"
    assert _KEY not in item.get("detail", {})


def test_a_row_with_another_reason_has_no_listing(tmp_path):
    sta = _write(tmp_path, "sta.json", _BOTH_SIDES)

    item = _item_5([str(tmp_path / "absent.json"), sta])

    assert item["reason"] != "check_failed"
    assert _KEY not in item["detail"]


@pytest.mark.parametrize(
    "envelope",
    [{**_MULTI, "status": "failed"}, {**_MULTI, "corners": []}],
    ids=["status-not-ok", "no-corners"],
)
def test_check_failed_with_no_failing_corner_has_no_listing(tmp_path, envelope):
    item = _item_5(_write(tmp_path, "sta.json", envelope))

    assert item["reason"] == "check_failed"
    assert _KEY not in item["detail"]


# --- text rendering ---------------------------------------------------------


def test_text_prints_one_line_per_corner_under_the_reason(tmp_path, capsys):
    sta = _write(tmp_path, "sta.json", _BOTH_SIDES)
    manifest = _write(
        tmp_path, "m.json", _manifest(kind="digital", evidence={"5": sta})
    )

    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3

    lines = capsys.readouterr().out.splitlines()
    start = next(i for i, line in enumerate(lines) if "timing failed:" in line)
    assert "reason: check_failed" in lines[start - 1]
    assert [line.strip() for line in lines[start : start + 2]] == [
        "timing failed: ss_100C_1v60 (setup): worst_slack_ns=-0.12, "
        'worst_hold_slack_ns=0.02011, timing_status="constrained"',
        "timing failed: tt_025C_1v80 (hold): worst_slack_ns=0.41233, "
        'worst_hold_slack_ns=-0.03, timing_status="constrained"',
    ]
    assert sum("timing failed:" in line for line in lines) == 2


def _text(tmp_path, capsys, envelope: dict) -> str:
    """``klt signoff --format text`` over ``envelope`` cited as item 5."""
    sta = _write(tmp_path, "sta.json", envelope)
    manifest = _write(
        tmp_path, "m.json", _manifest(kind="digital", evidence={"5": sta})
    )
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    return capsys.readouterr().out


def test_text_shows_a_control_character_in_a_corner_name_as_an_escape(tmp_path, capsys):
    """The corner name is the cited report's own text: an ESC in it must not
    reach the terminal, and a line break must not start a row of its own."""
    failing = {"worst_slack_ns": -0.1}
    plain = _text(tmp_path, capsys, _multi(failing, failing))

    hostile = _text(
        tmp_path,
        capsys,
        _multi(
            {**failing, "corner": "ss\x1b[2J\x1b[32mFORGED"},
            {**failing, "corner": "tt\n    5. [MET] forged row\r"},
        ),
    )

    lines = hostile.splitlines()
    assert len(lines) == len(plain.splitlines())
    assert "\x1b" not in hostile and "\r" not in hostile
    assert [line.strip() for line in lines if "timing failed:" in line] == [
        r"timing failed: ss\x1b[2J\x1b[32mFORGED (setup): worst_slack_ns=-0.1, "
        'worst_hold_slack_ns=0.02011, timing_status="constrained"',
        r"timing failed: tt\n    5. [MET] forged row\r (setup): "
        'worst_slack_ns=-0.1, worst_hold_slack_ns=0.03812, timing_status="constrained"',
    ]
    assert not any(line.lstrip().startswith("5. [MET]") for line in lines)


def _timing_lines(capsys, **fields) -> list[str]:
    """What the text renderer prints for a row listing one entry:
    ``_SS_ENTRY`` with ``fields`` applied."""
    print_unmet_listings({"detail": {_KEY: [{**_SS_ENTRY, **fields}]}})
    return capsys.readouterr().out.splitlines()


_SS_VALUES = (
    'worst_slack_ns=-0.12, worst_hold_slack_ns=0.02011, timing_status="constrained"'
)


def test_text_fits_unicode_corner_and_citation_to_stdout(tmp_path, monkeypatch):
    first = _write(
        tmp_path, "a.json", _multi({"corner": "低温", "worst_slack_ns": -0.12}, {})
    )
    second = _write(tmp_path, "高温.json", _multi({}, {"worst_hold_slack_ns": -0.03}))
    manifest = _manifest(kind="digital", evidence={"5": [first, second]})
    argv = [
        "signoff",
        "--manifest",
        _write(tmp_path, "m.json", manifest),
        "--format",
        "text",
    ]

    utf8 = _stdout_of(monkeypatch, "utf-8", "surrogateescape")
    assert main(argv) == 3
    reference = utf8.getvalue().decode("utf-8")
    assert f"timing failed: 低温 (setup): {_SS_VALUES} [{first}]" in reference
    assert f"[{second}]" in reference
    assert reference.splitlines()[-1].startswith("build: klt ")

    legacy = _stdout_of(monkeypatch, "cp1252", "surrogateescape")
    assert main(argv) == 3
    assert legacy.getvalue() == reference.encode("cp1252", "backslashreplace")


def test_text_shows_a_control_character_in_a_citation_label_as_an_escape(capsys):
    lines = _timing_lines(capsys, citation="a\x1b[2J\n    5. [MET] forged.json\r")

    assert lines == [
        f"        timing failed: ss_100C_1v60 (setup): {_SS_VALUES} "
        r"[a\x1b[2J\n    5. [MET] forged.json\r]"
    ]


@pytest.mark.parametrize(
    "fields,label",
    [
        ({"corner": 0}, "0"),
        ({"corner": False}, "false"),
        ({"corner": {"name": "ss\n"}}, r'{"name": "ss\n"}'),
        ({"corner": None}, "(unnamed corner)"),
        ({"corner": ""}, "(unnamed corner)"),
        ({"corner": None, "single_corner": True}, "(single corner)"),
    ],
    ids=["zero", "false", "object", "null", "empty", "flat"],
)
def test_text_labels_a_corner_whose_name_is_not_a_string(capsys, fields, label):
    """Only a missing or empty name reads as unnamed; any other value prints
    as its JSON, so ``"corner": 0`` is not mistaken for no name."""
    assert _timing_lines(capsys, **fields) == [
        f"        timing failed: {label} (setup): {_SS_VALUES}"
    ]


# --- `--check` --------------------------------------------------------------


def _committed(tmp_path, evidence: str, edit) -> tuple[dict, str]:
    """The manifest over ``evidence`` and its report, rewritten by ``edit``
    (called on item 5's row) and saved."""
    manifest = _manifest(kind="digital", evidence={"5": evidence})
    report = json.loads(json.dumps(build_tier_report(manifest)))
    edit(next(item for item in report["items"] if item["id"] == 5))
    return manifest, _write(tmp_path, "committed.json", report)


def test_check_matches_a_report_committed_before_the_key(tmp_path):
    sta = _write(tmp_path, "sta.json", _BOTH_SIDES)
    manifest, committed = _committed(tmp_path, sta, lambda row: row["detail"].pop(_KEY))

    result = check_tier_report(committed, manifest)

    assert (result["status"], result["drift"]) == ("match", [])
    assert result["doc_drift"] is False
    fresh = next(item for item in result["fresh"]["items"] if item["id"] == 5)
    assert fresh["detail"][_KEY] == [_SS_ENTRY, _TT_ENTRY]


def test_check_reports_drift_for_a_malformed_committed_detail(tmp_path):
    sta = _write(tmp_path, "sta.json", _BOTH_SIDES)
    manifest, committed = _committed(tmp_path, sta, lambda row: row.update(detail=5))

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["items.4.detail"]


def test_check_compares_a_committed_listing(tmp_path):
    sta = _write(tmp_path, "sta.json", _BOTH_SIDES)

    def edit(row):
        row["detail"][_KEY][0]["worst_slack_ns"] = -9.0

    manifest, committed = _committed(tmp_path, sta, edit)

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        f"items.4.detail.{_KEY}.0.worst_slack_ns"
    ]


def test_check_still_drifts_when_an_older_report_s_verdict_moves(tmp_path):
    sta = _write(tmp_path, "sta.json", _MULTI)
    manifest = _manifest(kind="digital", evidence={"5": sta})
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))
    _write(tmp_path, "sta.json", _BOTH_SIDES)

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert "items.4.reason" in {entry["field"] for entry in result["drift"]}


def test_a_report_without_items_is_returned_as_it_is():
    """A fleet report rolls blocks up and has no ``items`` list, so there is
    no listing to drop on either side."""
    fresh = {"blocks": [{"block": "demo-block", "t1_verdict": "unmet"}]}

    assert drop_unrecorded_sta_timing_failed({"blocks": []}, fresh) is fresh
    assert drop_unrecorded_sta_timing_failed({"items": []}, fresh) is fresh
