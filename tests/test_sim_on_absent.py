"""``measurements[].on_absent: "inconclusive"`` (issue #11903): an ``optional``
measurement whose absence must not let its corner read ``pass``.

By default (issue #2925) an ``optional`` measurement with no value is
``status: "absent"`` and its ``limits`` are never evaluated, yet the corner
grades from its other measurements -- ``pass`` when they pass. The opt-in
grades that corner ``inconclusive`` instead, per measurement, and nothing
else changes. The default's own tests are in ``test_sim.py`` ("Optional
measurements"); this file sits apart because that one is at its file-size
cap. Re-assessment of an opted-in archive is in ``test_sim_reassess_on_absent.py``.
"""

from __future__ import annotations

import json

import pytest

from helpers.sim_reassess_bench import (
    OTHER,
    PLAIN_LOG,
    STEPPING_LOG,
    TCROSS,
    archive,
    stub_engine,
    write_request,
)
from klayout_tools import sim, sim_on_absent, sim_steps
from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

OPTED = {**TCROSS, "optional": True, "on_absent": "inconclusive"}
#: A second card the log never mentions: absent with no engine reason at all.
UNTOUCHED = {"name": "third", "spice": ".meas tran third when v(mid)=9 cross=1"}
REACHED_LOG = "tcross               =   2.000e-08\nother                =   1.500e-09\n"
MISS_ID = 'limit:[0,"default/1.800V/27C","tcross","max"]'


def _corner(report: dict) -> dict:
    (corner,) = report["corners"]
    return corner


def _by_name(report: dict, name: str) -> dict:
    return next(m for m in report["measurements"] if m["name"] == name)


def _measurement(corner: dict, name: str) -> dict:
    return next(m for m in corner["measurements"] if m["name"] == name)


def _markers(corner: dict) -> list[dict]:
    return [
        d
        for d in corner["diagnostics"]
        if d["code"] == sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE
    ]


def test_opted_in_absent_measurement_grades_its_corner_inconclusive(
    tmp_path, monkeypatch
):
    stub_engine(monkeypatch, PLAIN_LOG)
    bounded = {**OPTED, "limits": {"max": 1e-9}}
    report = archive(tmp_path, write_request(tmp_path, [bounded, OTHER]))
    doc = json.loads(report.read_text())

    corner = _corner(doc)
    assert corner["status"] == "inconclusive"
    assert (doc["passed"], doc["failed"], doc["errored"], doc["inconclusive"]) == (
        0,
        0,
        0,
        1,
    )
    assert doc["status"] == "inconclusive"
    # The entry itself is unchanged data: absent, not a simulator failure.
    assert _measurement(corner, "tcross") == {
        "name": "tcross",
        "value": None,
        "unit": None,
        "status": "absent",
        "margin": None,
    }
    assert _measurement(corner, "other")["status"] == "pass"
    codes = [(d["severity"], d["code"]) for d in corner["diagnostics"]]
    assert ("info", "measurement_absent") in codes
    assert ("warning", sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE) in codes
    assert not any(severity == "error" for severity, _ in codes)
    (marker,) = _markers(corner)
    assert marker["message"] == (
        "graded inconclusive: optional measurement 'tcross' produced no value, "
        'so its limits were not evaluated (on_absent: "inconclusive")'
    )
    # The rollup is not a pass, the sibling's is unchanged, and coverage
    # still names the bound that was never applied.
    assert _by_name(doc, "tcross")["status"] == "inconclusive"
    assert _by_name(doc, "tcross")["worst_case"] is None
    assert _by_name(doc, "other")["status"] == "pass"
    assert doc["coverage"]["skipped"] == [
        {"id": MISS_ID, "reason": "unavailable_measurement"}
    ]
    assert (
        doc["diagnostic_counts"]["by_code"][sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE]
        == 1
    )


def test_cli_exits_4_for_an_opted_in_absent_measurement(tmp_path, monkeypatch, capsys):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [{**OPTED, "limits": {"max": 1e-9}}, OTHER])

    exit_code = main(["sim", str(request), "--format", "json"])

    assert exit_code == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "inconclusive"
    assert report["passed"] == 0 and report["inconclusive"] == 1


@pytest.mark.parametrize("policy", [None, "absent"])
def test_the_default_and_its_explicit_spelling_leave_the_corner_passing(
    tmp_path, monkeypatch, policy
):
    stub_engine(monkeypatch, PLAIN_LOG)
    plain = {"name": "tcross", "spice": TCROSS["spice"], "optional": True}
    if policy is not None:
        plain["on_absent"] = policy
    doc = json.loads(
        archive(tmp_path, write_request(tmp_path, [plain, OTHER])).read_text()
    )

    corner = _corner(doc)
    assert corner["status"] == "pass" and doc["status"] == "pass_partial"
    assert _by_name(doc, "tcross")["status"] == "absent"
    assert _markers(corner) == []


def test_the_opt_in_is_per_measurement(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [OPTED, {**UNTOUCHED, "optional": True}, OTHER])
    doc = json.loads(archive(tmp_path, request).read_text())

    corner = _corner(doc)
    assert corner["status"] == "inconclusive"
    assert [
        _measurement(corner, n)["status"] for n in ("tcross", "third", "other")
    ] == [
        "absent",
        "absent",
        "pass",
    ]
    # Only the opted-in card is named; the sibling absent card stays plain data.
    (marker,) = _markers(corner)
    assert "'tcross'" in marker["message"] and "third" not in marker["message"]
    assert _by_name(doc, "tcross")["status"] == "inconclusive"
    assert _by_name(doc, "third")["status"] == "absent"
    assert _by_name(doc, "other")["status"] == "pass"


def test_two_opted_in_absent_measurements_share_one_marker(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    second = {**UNTOUCHED, "optional": True, "on_absent": "inconclusive"}
    doc = json.loads(
        archive(tmp_path, write_request(tmp_path, [OPTED, second])).read_text()
    )

    (marker,) = _markers(_corner(doc))
    assert marker["message"] == (
        "graded inconclusive: optional measurements 'tcross', 'third' produced no "
        'value, so their limits were not evaluated (on_absent: "inconclusive")'
    )
    assert [_by_name(doc, n)["status"] for n in ("tcross", "third")] == [
        "inconclusive",
        "inconclusive",
    ]


def test_a_rejected_meas_card_still_grades_error_with_the_opt_in(tmp_path, monkeypatch):
    log = (
        "Error: measure tcross when(WHEN) : Expressions like 0.5*1.62 are not "
        "supported.\n .meas tran tcross when v(mid)=5 cross=1 failed!\n"
        "other                =   1.500e-09\n"
    )
    stub_engine(monkeypatch, log)
    doc = json.loads(
        archive(tmp_path, write_request(tmp_path, [OPTED, OTHER])).read_text()
    )

    corner = _corner(doc)
    assert corner["status"] == "error" and doc["errored"] == 1
    assert _measurement(corner, "tcross")["status"] == "error"
    assert _markers(corner) == []
    assert not any(d["code"] == "measurement_absent" for d in corner["diagnostics"])
    assert _by_name(doc, "tcross")["status"] == "error"


@pytest.mark.parametrize("bound, expected", [(1e-8, "fail"), (1e-7, "pass")])
def test_an_opted_in_measurement_with_a_value_grades_normally(
    tmp_path, monkeypatch, bound, expected
):
    stub_engine(monkeypatch, REACHED_LOG)
    measurements = [{**OPTED, "limits": {"max": bound}}, OTHER]
    doc = json.loads(
        archive(tmp_path, write_request(tmp_path, measurements)).read_text()
    )

    corner = _corner(doc)
    assert corner["status"] == expected and doc["status"] == expected
    assert _measurement(corner, "tcross")["status"] == expected
    assert _markers(corner) == []
    assert not any(d["code"] == "measurement_absent" for d in corner["diagnostics"])
    assert _by_name(doc, "tcross")["status"] == expected


def test_rollup_absent_on_one_corner_and_passing_on_others_is_inconclusive(
    tmp_path, monkeypatch
):
    stub_engine(monkeypatch, {"1.8": PLAIN_LOG, "1.62": REACHED_LOG})
    corners = {"supply_v": {"vvdd": [1.8, 1.62]}}
    measurements = [OPTED, OTHER]
    doc = json.loads(
        archive(
            tmp_path, write_request(tmp_path, measurements, corners=corners)
        ).read_text()
    )

    assert [c["status"] for c in doc["corners"]] == ["inconclusive", "pass"]
    assert (doc["passed"], doc["inconclusive"]) == (1, 1)
    assert doc["status"] == "inconclusive"
    rolled = _by_name(doc, "tcross")
    assert rolled["status"] == "inconclusive"
    # `worst_case` still skips the absent corner and names the measured one.
    assert rolled["worst_case"]["corner_id"] == "default/1.620V/27C"
    assert rolled["worst_case"]["value"] == pytest.approx(2e-08)
    assert _by_name(doc, "other")["status"] == "pass"


def test_absent_at_every_corner_rolls_up_inconclusive_not_absent(tmp_path, monkeypatch):
    stub_engine(monkeypatch, "other                =   1.500e-09\n")
    doc = json.loads(
        archive(tmp_path, write_request(tmp_path, [OPTED, OTHER])).read_text()
    )

    assert _by_name(doc, "tcross")["status"] == "inconclusive"
    assert doc["status"] == "inconclusive"


@pytest.mark.parametrize("code", ["measurement_absent", "transient_op_recovery"])
def test_fail_on_diagnostic_still_distrusts_the_whole_corner(
    tmp_path, monkeypatch, code
):
    """The sibling exemption is for the opt-in alone. A corner-wide
    disqualification keeps pulling its grade onto every measurement."""
    stub_engine(monkeypatch, STEPPING_LOG)
    options = {"fail_on_diagnostic": [code]}
    doc = json.loads(
        archive(
            tmp_path, write_request(tmp_path, [OPTED, OTHER], options=options)
        ).read_text()
    )

    corner = _corner(doc)
    assert corner["status"] == "inconclusive"
    codes = [d["code"] for d in corner["diagnostics"]]
    assert codes.count(code) == 1
    assert codes.index(code) < codes.index(sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE)
    assert codes[-1] == sim.INCONCLUSIVE_DIAGNOSTIC_CODE
    assert _by_name(doc, "tcross")["status"] == "inconclusive"
    assert _by_name(doc, "other")["status"] == "inconclusive"


@pytest.mark.parametrize(
    "spec, match",
    [
        ({**TCROSS, "on_absent": "inconclusive"}, "without 'optional: true'"),
        (
            {**TCROSS, "optional": False, "on_absent": "inconclusive"},
            "without 'optional",
        ),
        (
            {**TCROSS, "optional": True, "on_absent": "pass"},
            r"on_absent='pass': must be one of 'absent', 'inconclusive'",
        ),
        (
            {**TCROSS, "optional": "true", "on_absent": "inconclusive"},
            "non-boolean 'optional'",
        ),
        (
            {
                "name": "x",
                "crossings": {"signal": "v(o)", "level": 0.5},
                "on_absent": "inconclusive",
            },
            "without 'optional: true'",
        ),
    ],
)
def test_invalid_declarations_are_refused_up_front(tmp_path, monkeypatch, spec, match):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [spec, OTHER])
    with pytest.raises(sim.SimError, match=match):
        sim.run_sim(str(request))


def test_on_absent_is_refused_inside_analysis_steps():
    """Like ``optional``, the opt-in is scalar-analysis only: a step-scoped
    card or a request's top-level derived entry is refused, never ignored."""

    def steps_request() -> dict:
        return {
            "netlist": "body.spice",
            "analysis_steps": [
                {
                    "name": "lo",
                    "analysis": {"kind": "op", "args": ""},
                    "alter": {"VIN": 3.0},
                    "measurements": [{"name": "vout", "expr": "v(out)"}],
                }
            ],
            "measurements": [{"name": "shift", "expr": "lo.vout * 2"}],
        }

    scoped = steps_request()
    scoped["analysis_steps"][0]["measurements"][0]["on_absent"] = "inconclusive"
    with pytest.raises(sim.SimError, match="without 'optional: true'"):
        sim_steps.resolve_analysis_steps(scoped)
    scoped["analysis_steps"][0]["measurements"][0]["optional"] = True
    with pytest.raises(sim.SimError, match="'optional' is not supported"):
        sim_steps.resolve_analysis_steps(scoped)
    derived = steps_request()
    derived["measurements"][0].update(on_absent="inconclusive", optional=True)
    with pytest.raises(sim.SimError, match="'optional' is not supported"):
        sim_steps.resolve_analysis_steps(derived)


def test_the_marker_is_a_never_selectable_grading_marker():
    code = sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE
    assert code in sim._GRADING_MARKER_CODES
    assert code not in sim.DIAGNOSTIC_CODES
    with pytest.raises(sim.SimError, match="emitted, never selectable"):
        sim._validate_fail_on_diagnostic([code])


def test_solely_unevaluated_reads_the_corner_markers():
    def corner(status, codes, measurement_status="pass"):
        return {
            "corner_id": "c",
            "status": status,
            "diagnostics": [{"severity": "warning", "code": code} for code in codes],
            "measurements": [{"name": "m", "status": measurement_status}],
        }

    marker = sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE
    inconclusive = sim.INCONCLUSIVE_DIAGNOSTIC_CODE
    assert sim_on_absent.solely_unevaluated(corner("inconclusive", [marker])) is True
    # No marker (every corner of a request that never opted in): never.
    assert sim_on_absent.solely_unevaluated(corner("inconclusive", [])) is False
    # A corner-wide disqualification or a distrusted value still distrusts all.
    assert sim_on_absent.solely_unevaluated(
        corner("inconclusive", [marker, inconclusive])
    ) is (False)
    assert sim_on_absent.solely_unevaluated(
        corner("inconclusive", [marker], "inconclusive")
    ) is (False)
    assert (
        sim_on_absent.solely_unevaluated({"corner_id": "c", "status": "pass"}) is False
    )


def test_rollup_pair_status_pulls_the_corner_down_except_for_the_opt_in_alone():
    marker = sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE
    solely = {"status": "inconclusive", "diagnostics": [{"code": marker}]}
    distrusted = {"status": "inconclusive", "diagnostics": [{"code": "inconclusive"}]}
    passed = {"status": "pass", "diagnostics": []}
    sibling = {"name": "other", "status": "pass"}
    absent = {"name": "opt", "status": "absent"}

    assert sim_on_absent.rollup_pair_status(solely, sibling, opted=False) == "pass"
    assert sim_on_absent.rollup_pair_status(distrusted, sibling, opted=False) == (
        "inconclusive"
    )
    assert (
        sim_on_absent.rollup_pair_status(solely, absent, opted=True) == "inconclusive"
    )
    assert sim_on_absent.rollup_pair_status(solely, absent, opted=False) == "absent"
    assert sim_on_absent.rollup_pair_status(distrusted, absent, opted=False) == (
        "inconclusive"
    )
    # A corner that did not grade on the opt-in (an older runner ignored it).
    assert (
        sim_on_absent.rollup_pair_status(passed, absent, opted=True) == "inconclusive"
    )
    assert sim_on_absent.rollup_pair_status(passed, sibling, opted=True) == "pass"
