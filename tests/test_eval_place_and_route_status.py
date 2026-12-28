"""`klt eval` grades a `klt place-and-route` verdict (issue #6905).

`klt place-and-route` used to report `"status": "ok"` unconditionally; it now
reports `"status": "failed"` (and exits 1) when the routed result carries a
confirmed open or an unrouted net. `klt eval` is the one in-repo consumer that
scores a P&R report, so the new verdict has to reach it -- otherwise a
candidate with a physical open is scored `valid: true`.

Kept apart from `tests/test_eval.py` / `tests/test_digital_fleet.py`, which sit
at their `file-size-baseline.json` ceilings.
"""

from __future__ import annotations

import json

import pytest

import klayout_tools.eval as eval_module
from klayout_tools import digital_fleet as df
from klayout_tools.cli import main
from klayout_tools.eval import run_eval
from klayout_tools.eval_status import derive_status
from klayout_tools.place_and_route_lef_warnings import (
    lef_rule_coverage,
    lef_rule_skip_records,
)

_OK = {"status": "ok", "stage_reached": "route", "worst_slack_ns": 0.4}
# A routed result OpenROAD completed without one technology-LEF rule (#10982),
# carrying the block the verb itself builds for it.
_PARTIAL = dict(
    _OK,
    status="ok_partial",
    lef_rule_coverage=lef_rule_coverage(
        [{"name": "floorplan"}],
        lef_rule_skip_records(
            "[INFO ODB-0388] unsupported LEF58_EOLENCLOSURE property "
            'for layer Via1 :"..."'
        ),
    ),
)
_SKIPPED = _PARTIAL["lef_rule_coverage"]["skipped_rules"]
# The shape `klt place-and-route` emits for a confirmed routed open: a
# complete route-stage report whose verdict is `failed`.
_OPEN = {
    "status": "failed",
    "stage_reached": "route",
    "worst_slack_ns": 0.4,
    "congestion": {
        "completeness": {
            "unrouted_net_count": 0,
            "partially_routed_net_count": 1,
            "pin_connectivity": {
                "status": "open",
                "open_nets": [
                    {"net": "net331", "affected_pins": [{"instance": "u1", "pin": "I"}]}
                ],
            },
        }
    },
}
_UNROUTED = dict(_OPEN, congestion={"completeness": {"unrouted_net_count": 2}})


def _gate(**extra):
    return {"check": "place-and-route", "name": "place-and-route", **extra}


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (_OK, ("pass", 0, None)),
        (_PARTIAL, ("pass", 0, None)),
        (_OPEN, ("fail", 1, None)),
        (_UNROUTED, ("fail", 1, None)),
    ],
)
def test_default_derivation_mirrors_the_verbs_own_exit(report, expected):
    # No threshold: pass iff `status` is `ok`/`ok_partial`, citing the exit `klt
    # place-and-route` itself returns (0 / 1) -- as `status_drc`/`status_lvs`.
    assert derive_status("place-and-route", report, _gate()) == expected


def test_explicit_threshold_still_overrides_the_default_derivation():
    # Documented: a `threshold` replaces the check's own derivation. A
    # `status` threshold is how a descriptor spells the same verdict.
    status_gate = _gate(threshold={"metric": "status", "equals": "ok"})
    assert derive_status("place-and-route", _OPEN, status_gate)[0] == "fail"
    assert derive_status("place-and-route", _OK, status_gate)[0] == "pass"
    slack_gate = _gate(threshold={"metric": "worst_slack_ns", "min": 0})
    assert derive_status("place-and-route", _OPEN, slack_gate)[0] == "pass"


def _run(tmp_path, monkeypatch, report, gates):
    calls = []

    def _fake(request_path):
        calls.append(request_path)
        return dict(report)

    monkeypatch.setattr(eval_module, "run_place_and_route", _fake)
    (tmp_path / "pnr_request.json").write_text("{}")
    args = {"request": "pnr_request.json"}
    descriptor = {
        "gates": [dict(gate, args=args) for gate in gates],
        "objective": {
            "check": "place-and-route",
            "metric": "worst_slack_ns",
            "args": args,
        },
    }
    path = tmp_path / "descriptor.json"
    path.write_text(json.dumps(descriptor))
    return run_eval(str(path)), calls


def test_gate_without_threshold_no_longer_raises_and_grades_status(
    tmp_path, monkeypatch
):
    ok, _ = _run(tmp_path, monkeypatch, _OK, [_gate()])
    assert ok["valid"] is True
    bad, _ = _run(tmp_path, monkeypatch, _OPEN, [_gate()])
    assert bad["valid"] is False
    (gate,) = bad["gates"]
    assert (gate["status"], gate["exit_code"]) == ("fail", 1)


def test_ok_partial_passes_and_the_gate_lists_the_skipped_rules(
    tmp_path, monkeypatch, capsys
):
    assert [rule["layer"] for rule in _SKIPPED] == ["Via1"]
    report, _ = _run(tmp_path, monkeypatch, _PARTIAL, [_gate()])
    assert report["valid"] is True
    (gate,) = report["gates"]
    assert (gate["status"], gate["exit_code"]) == ("pass", 0)
    assert gate["skipped_rules"] == _SKIPPED
    assert main(["eval", str(tmp_path / "descriptor.json")]) == 0
    assert "skipped LEF rule: LEF58_EOLENCLOSURE on Via1" in capsys.readouterr().out


def test_strict_status_threshold_fails_ok_partial_and_still_lists_the_rules(
    tmp_path, monkeypatch
):
    strict = _gate(threshold={"metric": "status", "equals": "ok"})
    report, _ = _run(tmp_path, monkeypatch, _PARTIAL, [strict])
    assert report["valid"] is False
    assert report["gates"][0]["skipped_rules"] == _SKIPPED


def test_clean_run_gate_has_no_skipped_rules_field(tmp_path, monkeypatch):
    report, _ = _run(tmp_path, monkeypatch, _OK, [_gate()])
    assert "skipped_rules" not in report["gates"][0]


def test_rebuild_corners_gate_collects_each_skipped_rule_once(tmp_path, monkeypatch):
    corners = {"status": "ok_partial", "worst_slack_ns": 0.4}
    respaced = dict(_SKIPPED[0], message=_SKIPPED[0]["message"].replace(':"', ': "'))
    other_coverage = dict(_PARTIAL["lef_rule_coverage"], skipped_rules=[respaced])
    corners["corner_runs"] = [
        dict(_PARTIAL, corner="tt"),
        dict(_PARTIAL, corner="ss", lef_rule_coverage=other_coverage),
    ]
    report, _ = _run(tmp_path, monkeypatch, corners, [_gate()])
    assert report["valid"] is True
    assert report["gates"][0]["skipped_rules"] == _SKIPPED


def test_eval_text_discloses_an_unknown_layer(tmp_path, monkeypatch, capsys):
    coverage = lef_rule_coverage(
        [{"name": "floorplan"}],
        lef_rule_skip_records(
            "[WARNING ODB-0281] parse mismatch in layer property LEF58_Pitch for layer"
        ),
    )
    report = dict(_PARTIAL, lef_rule_coverage=coverage)
    _run(tmp_path, monkeypatch, report, [_gate()])

    assert main(["eval", str(tmp_path / "descriptor.json")]) == 0
    assert (
        "skipped LEF rule: LEF58_Pitch on an unknown layer" in capsys.readouterr().out
    )


def test_status_gate_plus_timing_gate_runs_the_flow_once(tmp_path, monkeypatch):
    # The documented recipe for keeping the verdict *and* a timing ceiling:
    # two gates over identical `args` share one cached invocation.
    timing = _gate(name="timing", threshold={"metric": "worst_slack_ns", "min": 0})
    report, calls = _run(tmp_path, monkeypatch, _OPEN, [_gate(), timing])
    assert report["valid"] is False
    assert [g["status"] for g in report["gates"]] == ["fail", "pass"]
    assert len(calls) == 1


def _fleet_descriptor(tmp_path):
    """The eval descriptor `digital_fleet` actually ships for a candidate,
    written out the way the remote job would see it."""
    rtl = tmp_path / "top.v"
    rtl.write_text("module top; endmodule\n")
    candidate = df.DigitalCandidate(
        candidate_id="cand-0",
        rtl_sources=(str(rtl),),
        hdl_toplevel="top",
        pdk={"cell_library": "sky130_fd_sc_hd"},
        floorplan={"method": "utilization", "utilization_pct": 40, "site": "unithd"},
        seed=1,
    )
    job = df.build_digital_job_description(candidate)
    for item in job.inputs:
        if item.content is not None:
            (tmp_path / item.remote_name).write_text(item.content)
    return str(tmp_path / "eval_descriptor.json")


@pytest.mark.parametrize(
    ("report", "valid"), [(_OK, True), (_PARTIAL, True), (_OPEN, False)]
)
def test_digital_fleet_candidate_gate_rejects_a_routed_open(
    tmp_path, monkeypatch, report, valid
):
    # The descriptor `build_digital_job_description` composes used to threshold
    # on `stage_reached` -- which only echoes `target_stage` -- so a confirmed
    # open scored `valid: true` and a fleet sweep ranked it.
    synth = {"status": "ok", "instance_count": 3, "area_um2": 1.0}
    monkeypatch.setattr(eval_module, "run_synthesize", lambda request_path: dict(synth))
    monkeypatch.setattr(
        eval_module,
        "run_place_and_route",
        lambda request_path: dict(report, die_area_um2=100.0),
    )
    result = run_eval(_fleet_descriptor(tmp_path))
    assert result["valid"] is valid
    gate = {g["name"]: g for g in result["gates"]}["place-and-route"]
    assert gate["status"] == ("pass" if valid else "fail")
    assert gate.get("skipped_rules") == (_SKIPPED if report is _PARTIAL else None)
