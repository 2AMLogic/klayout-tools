"""Grading behaviour of ``klt sim-reassess`` (issue #11395).

Every case archives a run made under the default ``on_unreached`` policy and
re-grades that archive offline under ``"null"``, then checks the derived
report against the oracle: a fresh run that declared ``"null"`` from the
start. The stubbed ngspice is ``tests/helpers/sim_reassess_bench.py``; no
binary is required. Refusals and the CLI contract are in
``test_sim_reassess_inputs.py``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import (
    ABORT_TRAILER,
    OTHER,
    PLAIN_LOG,
    STEPPING_LOG,
    TCROSS,
    archive,
    grade_view,
    only,
    opt_in,
    oracle,
    stub_engine,
    write_request,
)
from klayout_tools import sim
from klayout_tools.sim_reassess import reassess_report

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_SECOND_MISS_LOG = PLAIN_LOG + (
    "Error: measure other when(WHEN) : out of interval\n"
    " .meas tran other when v(mid)=7 cross=1 failed!\n"
)


def _reassess(tmp_path: Path, request: Path, report: Path, *names: str) -> dict:
    return reassess_report(str(request), str(report), [*names])


def _by_name(report: dict, name: str) -> dict:
    return next(m for m in report["measurements"] if m["name"] == name)


# --------------------------------------------------------------------------- #
# A confirmed miss
# --------------------------------------------------------------------------- #


def test_a_confirmed_miss_grades_as_the_normal_run_under_null(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, {**OTHER, "limits": {"max": 2e-9}}])
    report = archive(tmp_path, request)
    assert json.loads(report.read_text())["status"] == "error"

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(
        oracle(tmp_path, opt_in(TCROSS, {**OTHER, "limits": {"max": 2e-9}}))
    )
    (corner,) = derived["corners"]
    (miss,) = [m for m in corner["measurements"] if m["name"] == "tcross"]
    assert miss["status"] == "not_reached"
    assert miss["value"] is None and miss["margin"] is None
    assert corner["status"] == "pass" and derived["status"] == "pass"
    assert derived["errored"] == 0 and derived["not_reached"] == 1
    codes = [(d["severity"], d["code"]) for d in corner["diagnostics"]]
    assert codes == [("info", "measurement_not_reached")]


def test_the_reached_sibling_still_fails_its_limit(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    failing = {**OTHER, "limits": {"max": 1e-9}}
    request = write_request(tmp_path, [TCROSS, failing])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(TCROSS, failing)))
    assert derived["status"] == "fail" and derived["failed"] == 1
    assert _by_name(derived, "other")["status"] == "fail"
    assert _by_name(derived, "tcross")["status"] == "not_reached"


def test_the_missed_limit_is_skipped_and_named_in_coverage(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    bounded = {**TCROSS, "limits": {"max": 1e-9}}
    request = write_request(tmp_path, [bounded, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())
    assert archived["coverage"]["skipped"] == [
        {
            "id": 'limit:[0,"default/1.800V/27C","tcross","max"]',
            "reason": "unavailable_measurement",
        }
    ]

    derived = _reassess(tmp_path, request, report, "tcross")

    assert derived["coverage"]["skipped"] == [
        {"id": 'limit:[0,"default/1.800V/27C","tcross","max"]', "reason": "not_reached"}
    ]
    assert derived["status"] == "pass_partial"
    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(bounded, OTHER)))


def test_a_summarised_archive_stays_summarised(tmp_path, monkeypatch):
    """The rebuilt block keeps the source report's coverage form (#11820)."""
    stub_engine(monkeypatch, PLAIN_LOG)
    bounded = {**TCROSS, "limits": {"max": 1e-9}}
    options = {"summarise_coverage": True}
    request = write_request(tmp_path, [bounded, OTHER], options=options)
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert derived["coverage"]["summary"]["skipped_units"] == 1
    fresh = oracle(tmp_path, opt_in(bounded, OTHER), options=options)
    assert grade_view(derived) == grade_view(fresh)


def test_the_block_names_the_source_the_policy_and_the_outcome(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    block = _reassess(tmp_path, request, report, "tcross")["reassess"]

    raw = report.read_bytes()
    assert block["schema_version"] == 1
    assert block["source_report"]["content_hash"] == (
        "sha256:" + hashlib.sha256(raw).hexdigest()
    )
    assert set(block["source_report"]["path"]) == {"path", "scope"}
    assert block["source_report"]["status"] == "error"
    assert block["source_report"]["errored"] == 1
    assert set(block["request"]["path"]) == {"path", "scope"}
    assert block["policy"] == {"on_unreached": {"tcross": "null"}}
    assert block["measurements"] == [
        {
            "name": "tcross",
            "on_unreached": "null",
            "request_on_unreached": None,
            "status": {"from": "error", "to": "not_reached"},
            "candidates": 1,
            "regraded": 1,
            "retained": 0,
        }
    ]
    assert block["regraded"] == 1 and block["retained"] == 0
    assert block["candidates"] == [
        {
            "corner_id": "default/1.800V/27C",
            "measurement": "tcross",
            "outcome": "regraded",
            "measurement_status": {"from": "error", "to": "not_reached"},
            "corner_status": {"from": "error", "to": "pass"},
        }
    ]


def test_the_source_report_and_its_artifacts_are_untouched(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())
    log = Path(archived["corners"][0]["artifacts"]["log"])
    before = (report.read_bytes(), request.read_bytes(), log.read_bytes())

    derived = _reassess(tmp_path, request, report, "tcross")

    assert before == (report.read_bytes(), request.read_bytes(), log.read_bytes())
    assert "reassess" not in archived
    assert derived["corners"][0]["artifacts"] == archived["corners"][0]["artifacts"]


# --------------------------------------------------------------------------- #
# The runtime distinctions
# --------------------------------------------------------------------------- #


def test_recovered_stepping_is_downgraded_as_at_run_time(tmp_path, monkeypatch):
    stub_engine(monkeypatch, STEPPING_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())["corners"][0]
    assert ("error", "singular_matrix") in [
        (d["severity"], d["code"]) for d in archived["diagnostics"]
    ]

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(TCROSS, OTHER)))
    codes = [(d["severity"], d["code"]) for d in derived["corners"][0]["diagnostics"]]
    assert ("warning", "singular_matrix") in codes
    assert ("warning", "nonconvergence") in codes
    assert not any(sev == "error" for sev, _ in codes)


def test_an_abort_with_window_miss_text_stays_error(tmp_path, monkeypatch):
    stub_engine(monkeypatch, STEPPING_LOG + ABORT_TRAILER)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(TCROSS, OTHER)))
    corner = derived["corners"][0]
    assert corner["status"] == "error"
    assert _by_name(corner, "tcross")["status"] == "error"
    assert ("error", "analysis_aborted") in [
        (d["severity"], d["code"]) for d in corner["diagnostics"]
    ]
    (row,) = derived["reassess"]["candidates"]
    assert row["outcome"] == "retained"
    assert row["reason"] == "blocked_by_engine_error"
    assert "analysis_aborted" in row["detail"]
    assert row["corner_status"] == {"from": "error", "to": "error"}


def test_a_second_errored_measurement_keeps_the_corner_in_error(tmp_path, monkeypatch):
    stub_engine(monkeypatch, _SECOND_MISS_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, only(TCROSS, OTHER)))
    corner = derived["corners"][0]
    assert corner["status"] == "error" and derived["errored"] == 1
    assert _by_name(corner, "tcross")["status"] == "not_reached"
    assert _by_name(corner, "other")["status"] == "error"
    assert derived["reassess"]["candidates"][0]["corner_status"]["to"] == "error"


def test_a_non_window_meas_failure_is_retained(tmp_path, monkeypatch):
    log = (
        "Error: measure tcross when(WHEN) : Expressions like 0.5*1.62 are not "
        "supported.\n .meas tran tcross when v(mid)=5 cross=1 failed!\n"
        "other                =   1.500e-09\n"
    )
    stub_engine(monkeypatch, log)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(TCROSS, OTHER)))
    (row,) = derived["reassess"]["candidates"]
    assert (row["outcome"], row["reason"]) == ("retained", "not_a_window_miss")
    assert derived["status"] == "error"


def test_a_solver_error_still_blocks_the_opt_in(tmp_path, monkeypatch):
    stub_engine(monkeypatch, "Error: Timestep too small; run aborted\n" + PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(TCROSS, OTHER)))
    (row,) = derived["reassess"]["candidates"]
    assert row["reason"] == "blocked_by_engine_error"
    assert "timestep_too_small" in row["detail"]


def test_a_timeout_still_blocks_the_opt_in(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG, timeout_at="1.8")
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    assert json.loads(report.read_text())["corners"][0]["status"] == "error"

    derived = _reassess(tmp_path, request, report, "tcross")

    (row,) = derived["reassess"]["candidates"]
    assert row["outcome"] == "retained" and "timeout" in row["detail"]
    assert derived["corners"][0]["status"] == "error"


@pytest.mark.parametrize(
    "code, log",
    [
        ("singular_matrix", STEPPING_LOG),
        ("measurement_not_reached", PLAIN_LOG),
        ("transient_op_recovery", STEPPING_LOG),
    ],
)
def test_fail_on_diagnostic_is_honoured(tmp_path, monkeypatch, code, log):
    stub_engine(monkeypatch, log)
    options = {"fail_on_diagnostic": [code]}
    request = write_request(tmp_path, [TCROSS, OTHER], options=options)
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(
        oracle(tmp_path, opt_in(TCROSS, OTHER), options=options)
    )
    corner = derived["corners"][0]
    assert corner["status"] == "inconclusive" and derived["inconclusive"] == 1
    assert any(
        d["code"] == "inconclusive" and code in d["message"]
        for d in corner["diagnostics"]
    )


def test_legacy_archive_recovers_transient_op_from_retained_log(tmp_path, monkeypatch):
    stub_engine(monkeypatch, STEPPING_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())
    corner = archived["corners"][0]
    corner["diagnostics"] = [
        d for d in corner["diagnostics"] if d["code"] != "transient_op_recovery"
    ]
    report.write_text(json.dumps(archived))

    derived = _reassess(tmp_path, request, report, "tcross")
    assert grade_view(derived) == grade_view(oracle(tmp_path, opt_in(TCROSS, OTHER)))
    assert derived["diagnostic_counts"]["by_code"]["transient_op_recovery"] == 1


def test_a_multi_corner_grid_regrades_only_the_misses(tmp_path, monkeypatch):
    reached = "tcross               =   2.000e-08\nother                =   1.500e-09\n"
    stub_engine(monkeypatch, {"1.8": PLAIN_LOG, "1.62": reached})
    corners = {"supply_v": {"vvdd": [1.8, 1.62]}}
    request = write_request(
        tmp_path, [{**TCROSS, "limits": {"max": 1e-8}}, OTHER], corners=corners
    )
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(
        oracle(
            tmp_path,
            opt_in({**TCROSS, "limits": {"max": 1e-8}}, OTHER),
            corners=corners,
        )
    )
    assert [c["status"] for c in derived["corners"]] == ["pass", "fail"]
    assert [row["corner_id"] for row in derived["reassess"]["candidates"]] == [
        "default/1.800V/27C"
    ]
    assert derived["not_reached"] == 1 and derived["status"] == "fail"


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #


def test_a_legacy_report_without_a_log_retains_the_grade(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    legacy = json.loads(report.read_text())
    for corner in legacy["corners"]:
        corner["artifacts"]["log"] = None  # a run without options.keep_artifacts
    report.write_text(json.dumps(legacy))

    derived = _reassess(tmp_path, request, report, "tcross")

    (row,) = derived["reassess"]["candidates"]
    assert row["outcome"] == "retained" and row["reason"] == "log_not_retained"
    assert "artifacts.log is null" in row["detail"]
    assert derived["corners"][0]["status"] == "error"
    assert derived["status"] == "error" and "not_reached" in derived
    assert derived["not_reached"] == 0
    assert _by_name(derived, "tcross")["status"] == "error"


def test_the_hint_alone_does_not_establish_eligibility(tmp_path, monkeypatch):
    # ngspice's reason line is present without the card's own `failed!` echo.
    log = PLAIN_LOG.replace(" .meas tran tcross when v(mid)=5 cross=1 failed!\n", "")
    stub_engine(monkeypatch, log)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    assert "out of interval" in json.dumps(json.loads(report.read_text())["corners"])

    derived = _reassess(tmp_path, request, report, "tcross")

    (row,) = derived["reassess"]["candidates"]
    assert row["reason"] == "not_a_window_miss"
    assert derived["corners"][0]["status"] == "error"


def test_a_log_missing_from_disk_retains_the_grade(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    log = Path(json.loads(report.read_text())["corners"][0]["artifacts"]["log"])
    log.unlink()

    derived = _reassess(tmp_path, request, report, "tcross")

    (row,) = derived["reassess"]["candidates"]
    assert row["reason"] == "log_not_retained" and "cannot be read" in row["detail"]


# --------------------------------------------------------------------------- #
# Idempotence and the request's own declaration
# --------------------------------------------------------------------------- #


def test_an_archive_already_under_the_policy_has_no_candidates(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, opt_in(TCROSS, OTHER))
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    block = derived["reassess"]
    assert block["candidates"] == [] and block["regraded"] == 0
    assert block["measurements"][0]["request_on_unreached"] == "null"
    assert block["measurements"][0]["status"] == {
        "from": "not_reached",
        "to": "not_reached",
    }
    assert grade_view(derived) == grade_view(json.loads(report.read_text()))


def test_an_explicit_error_policy_is_overridden_for_the_selection(
    tmp_path, monkeypatch
):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [{**TCROSS, "on_unreached": "error"}, OTHER])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    assert derived["reassess"]["measurements"][0]["request_on_unreached"] == "error"
    assert _by_name(derived, "tcross")["status"] == "not_reached"


def test_an_undeclared_not_reached_count_is_absent_without_a_regrade(
    tmp_path, monkeypatch
):
    stub_engine(monkeypatch, PLAIN_LOG, timeout_at="1.8")
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    derived = _reassess(tmp_path, request, report, "tcross")

    # The policy is applied, so the key is present -- counting zero.
    assert derived["not_reached"] == 0


def test_run_sim_is_never_called(tmp_path, monkeypatch):
    stub_engine(monkeypatch, PLAIN_LOG)
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)

    def forbidden(*args, **kwargs):
        raise AssertionError("no solver may run")

    monkeypatch.setattr(sim, "run_sim", forbidden)
    monkeypatch.setattr(sim.subprocess, "run", forbidden)
    assert _reassess(tmp_path, request, report, "tcross")["status"] == "pass"


@pytest.mark.parametrize(
    "policy, expected",
    [
        ("measurement_not_reached", "inconclusive"),
        ("measurement_absent", "pass"),
        ("singular_matrix", "inconclusive"),
    ],
)
def test_optional_window_miss_matches_live_policy_precedence(
    tmp_path, monkeypatch, policy, expected
):
    stub_engine(monkeypatch, STEPPING_LOG)
    optional = {**TCROSS, "optional": True}
    options = {"fail_on_diagnostic": [policy]}
    request = write_request(tmp_path, [optional, OTHER], options=options)
    report = archive(tmp_path, request)
    assert (
        json.loads(report.read_text())["corners"][0]["measurements"][0]["status"]
        == "absent"
    )

    derived = _reassess(tmp_path, request, report, "tcross")

    assert grade_view(derived) == grade_view(
        oracle(tmp_path, only(optional, OTHER), options=options)
    )
    assert derived["corners"][0]["status"] == expected
    (row,) = derived["reassess"]["candidates"]
    assert row["measurement_status"] == {"from": "absent", "to": "not_reached"}
