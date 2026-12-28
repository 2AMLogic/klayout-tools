"""The report-level timeout hints, moved verbatim out of ``sim.py``.

Issue #10314's size-ratchet pay-down: ``environment.timeout_budget_hint``
(issue #2894) and ``environment.job_diagnostic``'s ``all_units_at_timeout``
(issue #2970) now live in :mod:`klayout_tools.sim_timeout_report`, and
``klayout_tools.sim`` re-exports them under the names every existing caller
and test uses. Their behaviour is pinned in ``tests/test_sim.py``.
"""

from __future__ import annotations

from klayout_tools import sim, sim_timeout_report


def _corner(runtime_s: float, *, code: str | None = None) -> dict:
    return {
        "corner_id": f"c{runtime_s:g}",
        "runtime_s": runtime_s,
        "diagnostics": [{"code": code}] if code else [],
    }


def test_the_hints_keep_their_sim_names():
    assert sim._timeout_budget_hint is sim_timeout_report._timeout_budget_hint
    assert sim._job_timeout_diagnostic is sim_timeout_report._job_timeout_diagnostic
    assert sim.ALL_UNITS_AT_TIMEOUT_CODE == sim_timeout_report.ALL_UNITS_AT_TIMEOUT_CODE
    assert sim.ALL_UNITS_AT_TIMEOUT_CODE in sim.DIAGNOSTIC_CODES


def test_attach_writes_each_block_only_when_due():
    quiet: dict = {}
    sim_timeout_report._attach_timeout_budget_hint(quiet, [_corner(10.0)], 600)
    assert quiet == {}

    near_budget: dict = {}
    sim_timeout_report._attach_timeout_budget_hint(near_budget, [_corner(590.0)], 600)
    assert set(near_budget) == {"timeout_budget_hint"}
    assert near_budget["timeout_budget_hint"]["units_timed_out"] == 0

    all_timed_out: dict = {}
    sim_timeout_report._attach_timeout_budget_hint(
        all_timed_out, [_corner(600.0, code="timeout"), _corner(600.0)], 600
    )
    assert set(all_timed_out) == {"timeout_budget_hint", "job_diagnostic"}
    assert all_timed_out["job_diagnostic"]["code"] == sim.ALL_UNITS_AT_TIMEOUT_CODE
    assert all_timed_out["job_diagnostic"]["units"] == 2
