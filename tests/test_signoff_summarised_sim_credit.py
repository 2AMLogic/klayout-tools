"""`klt signoff` grades a summarised ``klt sim`` coverage block exactly as it
grades the per-corner one (issue #11820).

The envelopes are built with `klt sim`'s own rollup and coverage builders (no
ngspice), once per form, so the group identities the credit reads are the
producer's. The shared item-5 helpers live in ``test_signoff_derived_rows``.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools.coverage import coverage_refusal_reason, work_id
from klayout_tools.signoff_derived_bounds import (
    grouped_limits_checked,
    limit_work_names,
)
from test_signoff_derived_rows import SIM_FAIL_ENVELOPE, _item5, _write

_ROWS = ["A", "B"]
_SPECS = [
    {"name": "A", "limits": {"min": 1, "max": 2}, "spec_row": "A"},
    {"name": "B", "limits": {"max": 1.5}, "spec_row": "B"},
]


def _sample(corner_id: str, a: tuple, b: tuple) -> dict:
    measurements = [
        {"name": n, "value": v, "status": s, "margin": None if v is None else 0.1}
        for n, (v, s) in (("A", a), ("B", b))
    ]
    bad = any(m["status"] in {"fail", "error"} for m in measurements)
    return {
        "corner_id": corner_id,
        "status": "fail" if bad else "pass",
        "measurements": measurements,
    }


def _envelope(corners: list[dict], *, summarise: bool) -> dict:
    """A failing ``sim`` report: ``A`` passes, ``B`` misses its bound, over
    Monte Carlo samples of one corner, in either coverage form."""
    rollup = sim._rollup_measurements(_SPECS, corners)
    return {
        **SIM_FAIL_ENVELOPE,
        "corner_count": len(corners),
        "failed": sum(c["status"] == "fail" for c in corners),
        "passed": sum(c["status"] == "pass" for c in corners),
        "corners": corners,
        "measurements": rollup,
        "coverage": sim._build_coverage(rollup, corners, summarise=summarise),
    }


def _grade(tmp_path, envelope: dict) -> dict:
    path = _write(tmp_path, "sim.json", envelope)
    return _item5({"5": [{"file": path, "rows": _ROWS}]}, [{"id": r} for r in _ROWS])


def _samples(n: int, a: tuple = (1.7, "pass")) -> list[dict]:
    b = (1.7, "fail")
    return [_sample(f"tt/mc{k}", a, b) for k in range(n)]


def test_fully_checked_samples_credit_the_row_in_both_forms(tmp_path):
    full = _envelope(_samples(40), summarise=False)
    grouped = _envelope(_samples(40), summarise=True)
    assert (
        grouped["coverage"]["summary"]["checked_units"]
        == len(full["coverage"]["checked"])
        == 120
    )
    assert work_id("limit_group", "A", "min") in grouped["coverage"]["checked"]

    expected = (["B"], {"A": "derived"})
    assert _grade(tmp_path, full)["reason"] == "check_failed"
    assert _grade(tmp_path, grouped)["reason"] == "check_failed"
    for item in (_grade(tmp_path, full), _grade(tmp_path, grouped)):
        assert (
            item["detail"]["failed_rows"],
            item["detail"]["row_sources"],
        ) == expected


@pytest.mark.parametrize(
    "unchecked",
    [
        (None, "not_reached"),
        (None, "error"),
        (None, "inconclusive"),
    ],
    ids=["not_reached", "error", "implausible"],
)
def test_a_bound_any_sample_did_not_check_is_withheld_in_both_forms(
    tmp_path, unchecked
):
    corners = _samples(40)
    corners[7] = _sample("tt/mc7", unchecked, (1.7, "fail"))
    full = _envelope(corners, summarise=False)
    grouped = _envelope(corners, summarise=True)

    assert coverage_refusal_reason(grouped) is None
    # 39 samples still checked both bounds of A: the group is there, and the
    # counted skip is what keeps the row out of the credit.
    assert work_id("limit_group", "A", "min") in grouped["coverage"]["checked"]
    assert sum(r["count"] for r in grouped["coverage"]["skipped"]) == 2
    assert "A" in limit_work_names(r["id"] for r in grouped["coverage"]["skipped"])

    for envelope in (full, grouped):
        item = _grade(tmp_path, envelope)
        assert item["detail"]["failed_rows"] == ["A", "B"]
        assert item["detail"]["row_sources"] == {}


def _without_skips(partial: dict, clean: dict) -> dict:
    return {**partial["coverage"], "skipped": []}


def _from_sample_zero(partial: dict, clean: dict) -> dict:
    return clean["coverage"]


@pytest.mark.parametrize(
    "damage",
    [_without_skips, _from_sample_zero],
    ids=["incomplete", "stale"],
)
def test_a_summary_missing_the_skip_does_not_credit_the_row(tmp_path, damage):
    # The group is in `checked`, nothing is listed as skipped and A still rolls
    # up `pass`, but sample 1 itself shows A was never compared with its limits.
    unreached = _sample("tt/mc1", (None, "not_reached"), (1.7, "fail"))
    corners = [_samples(1)[0], unreached]
    partial = _envelope(corners, summarise=True)
    clean = _envelope(corners[:1], summarise=True)
    damaged = {**partial, "coverage": damage(partial, clean)}
    assert not damaged["coverage"]["skipped"]
    assert work_id("limit_group", "A", "min") in damaged["coverage"]["checked"]

    item = _grade(tmp_path, damaged)
    assert item["detail"]["failed_rows"] == ["A", "B"]
    assert item["detail"]["row_sources"] == {}


@pytest.mark.parametrize(
    "corner",
    [
        _sample("tt/mc1", (None, "not_reached"), (1.7, "fail")),
        _sample("tt/mc1", (None, "error"), (1.7, "fail")),
        _sample("tt/mc1", (1.7, "inconclusive"), (1.7, "fail")),
        None,
        {},
        {"measurements": None},
        {"measurements": [None]},
    ],
    ids=[
        "not_reached",
        "error",
        "implausible",
        "not_a_dict",
        "no_list",
        "null_list",
        "bad_entry",
    ],
)
def test_a_group_needs_a_graded_result_at_every_corner(corner):
    checked = {work_id("limit_group", "A", "max")}
    graded = _sample("tt/mc0", (1.7, "pass"), (1.7, "fail"))
    assert grouped_limits_checked("A", ["max"], checked, [graded])
    assert not grouped_limits_checked("A", ["max"], checked, [graded, corner])


def test_summarised_block_never_turns_a_skipped_run_into_a_pass(tmp_path):
    # Every sample skipped A: the report is `pass_partial`, not a pass, and
    # signoff still refuses to credit A -- the group is absent, not emptied.
    corners = [
        _sample(f"tt/mc{k}", (None, "not_reached"), (1.7, "fail")) for k in range(10)
    ]
    grouped = _envelope(corners, summarise=True)
    assert work_id("limit_group", "A", "min") not in grouped["coverage"]["checked"]
    item = _grade(tmp_path, grouped)
    assert item["detail"]["failed_rows"] == ["A", "B"]


def test_limit_work_names_reads_group_identities():
    ids = [
        work_id("limit_group", "A", "max"),
        work_id("limit_group", "A", "max", "not_reached"),
        work_id("limit", 0, "tt", "C", "min"),
        work_id("derived_limit", "D", "g", "min"),
        work_id("measurement_group", "E") + "/observation",
        "simulation:corner_matrix",
        "limit_group:[1]",
    ]
    assert limit_work_names(ids) == {"A", "C", "D"}
