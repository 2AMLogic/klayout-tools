"""The plumbing behind `klt yield`'s per-corner `target_sigma` gate (issue
#9408).

A ``limits.target_sigma_scope: "per_corner"`` gate can only run on a draw
whose per-sample originating corner reached the engine. These tests pin the
pieces that carry it -- both input readers, the run-level default, `klt
yield-samples`, and the campaign path's hold-out of the yield-only key --
without needing the native extension. The gate itself is
``tests/test_yield_sigma_scope.py``.
"""

from __future__ import annotations

import json

import pytest

from _yield_corner_support import (
    _CORNER_A,
    _CORNER_B,
    _grid,
    _hiding_report,
    _mc_report,
    _write_json,
)
from klayout_tools import yield_campaign
from klayout_tools.yield_analysis import (
    YieldError,
    _measurements_from_sample_set,
    _measurements_from_sim_report,
    _prepare_request_measurements,
    _read_samples,
    derive_sample_set,
    run_yield,
)


def test_sim_report_reader_carries_each_samples_originating_corner(tmp_path):
    """Per-sample attribution reaches the engine positionally: ``None`` marks a
    sample whose corner carries no string ``corner_id``; an errored draw gets
    no entry at all, exactly as it gets no sample."""
    path = tmp_path / "sim.json"
    path.write_text(
        json.dumps(
            {
                "measurements": [{"name": "vref", "limits": {}}],
                "corners": [
                    {
                        "corner_id": f"{_CORNER_A}/mc0",
                        "measurements": [{"name": "vref", "value": 1.0}],
                        "monte_carlo": {"sample_index": 0},
                    },
                    {
                        "corner_id": f"{_CORNER_A}/mc1",
                        "measurements": [{"name": "vref", "value": None}],
                        "monte_carlo": {"sample_index": 1},
                    },
                    {
                        "corner_id": f"{_CORNER_B}/mc2",
                        "measurements": [{"name": "vref", "value": 3.0}],
                        "monte_carlo": {"sample_index": 2},
                    },
                    {
                        "measurements": [{"name": "vref", "value": 5.0}],
                        "monte_carlo": {"sample_index": 3},
                    },
                ],
            }
        )
    )
    (entry,) = _measurements_from_sim_report(json.loads(path.read_text()))
    assert entry["samples"] == [1.0, 3.0, 5.0]
    assert entry["sample_corners"] == [_CORNER_A, _CORNER_B, None]
    assert entry["errored"] == 1
    assert entry["source_corners"] == [_CORNER_A, _CORNER_B]


def test_sample_set_reader_screens_sample_corners_against_the_raw_samples():
    """``sample_corners`` is parallel to the ``samples`` array *as written*,
    so a ``null`` sample's corner entry is dropped along with the sample."""
    entry = {
        "name": "m",
        "samples": [1.0, None, 2.0, 3.0],
        "sample_corners": [_CORNER_A, _CORNER_A, None, _CORNER_B],
    }
    (out,) = _measurements_from_sample_set({"measurements": [entry]})
    assert out["samples"] == [1.0, 2.0, 3.0]
    assert out["sample_corners"] == [_CORNER_A, None, _CORNER_B]
    (absent,) = _measurements_from_sample_set(
        {"measurements": [{"name": "m", "samples": [1.0]}]}
    )
    assert absent.get("sample_corners") is None


@pytest.mark.parametrize(
    ("corners", "message"),
    [
        ("tt,ss", "non-array 'sample_corners'"),
        ([_CORNER_A], "1 sample_corners entries for 2 samples"),
        ([_CORNER_A, 7], "sample_corners entries must be strings"),
    ],
)
def test_sample_set_reader_rejects_a_malformed_sample_corners(corners, message):
    entry = {"name": "m", "samples": [1.0, 2.0], "sample_corners": corners}
    with pytest.raises(YieldError, match=message):
        _measurements_from_sample_set({"measurements": [entry]})


@pytest.mark.parametrize("scope", ["per-corner", "corners", True, 1])
def test_invalid_target_sigma_scope_is_rejected_per_measurement_and_run_level(
    tmp_path, scope
):
    path = _write_json(
        tmp_path / "s.json",
        {"measurements": [{"name": "m", "samples": _grid(50), "limits": {}}]},
    )
    per_measurement = _write_json(
        tmp_path / "per.json",
        {
            "measurements": {
                "m": {
                    "min": -4.0,
                    "max": 4.0,
                    "target_sigma": 3.0,
                    **{"target_sigma_scope": scope},
                }
            }
        },
    )
    with pytest.raises(YieldError, match="target_sigma_scope"):
        run_yield(path, limits_path=per_measurement)
    run_level = _write_json(
        tmp_path / "run.json",
        {
            "target_sigma": 3.0,
            "target_sigma_scope": scope,
            "measurements": {"m": {"min": -4.0, "max": 4.0}},
        },
    )
    with pytest.raises(YieldError, match="target_sigma_scope"):
        run_yield(path, limits_path=run_level)


def test_run_level_scope_lands_only_where_a_target_sigma_is_resolved():
    """A run-level scope modifies ``target_sigma``, so it follows it: a
    measurement left without a target gets no scope, and a per-measurement
    scope wins."""
    selected = [
        {"name": "gated", "limits": {"min": 0.0, "max": 1.0, "target_sigma": 3.0}},
        {
            "name": "explicit",
            "limits": {
                "min": 0.0,
                "max": 1.0,
                "target_sigma": 3.0,
                "target_sigma_scope": "pooled",
            },
        },
        {"name": "ungated", "limits": {"min": 0.0, "max": 1.0}},
    ]
    request, _, _ = _prepare_request_measurements(
        selected, {}, {"target_sigma_scope": "per_corner"}, None
    )
    limits = {m["name"]: m["limits"] for m in request}
    assert limits["gated"]["target_sigma_scope"] == "per_corner"
    assert limits["explicit"]["target_sigma_scope"] == "pooled"
    assert "target_sigma_scope" not in limits["ungated"]
    request, _, _ = _prepare_request_measurements(
        [{"name": "m", "limits": {"min": 0.0, "max": 1.0}}],
        {},
        {"target_sigma": 5.0, "target_sigma_scope": "per_corner"},
        None,
    )
    assert request[0]["limits"] == {
        "min": 0.0,
        "max": 1.0,
        "target_sigma": 5.0,
        "target_sigma_scope": "per_corner",
    }


def test_yield_samples_carries_the_corner_attribution_into_its_output(tmp_path):
    nominal = _hiding_report(tmp_path, {"min": -4.0, "max": 4.0})
    control = _mc_report(
        tmp_path,
        {_CORNER_A: _grid(40, 0.5, 0.5), _CORNER_B: _grid(40, 0.5, 0.5)},
        {"min": -4.0, "max": 4.0},
        filename="control.json",
    )
    derived = _write_json(
        tmp_path / "derived.json", derive_sample_set(nominal, control, description="d")
    )
    (direct,) = _read_samples(nominal)[1]
    (via_derived,) = _read_samples(derived)[1]
    assert via_derived["sample_corners"] == direct["sample_corners"]
    assert via_derived["sample_corners"] == [_CORNER_A] * 2000 + [_CORNER_B] * 2000


def test_campaign_carries_the_scope_key_past_the_sim_dispatch():
    """`klt sim` does not recognise ``target_sigma_scope`` (its coverage skip
    would downgrade the run), so the campaign path must hold it out of the
    dispatch and put it back on the report `klt yield` reads."""
    gated = {"target_sigma": 3.0, "target_sigma_scope": "per_corner"}
    spec = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [
            {
                "name": "vout",
                "spice": ".meas tran vout FIND v(out) AT=1u",
                "limits": {"min": 0.3, "max": 0.7, **gated},
            }
        ],
        "monte_carlo": {"n": 6, "vary": "mismatch"},
    }
    request, _, carried, _, _ = yield_campaign._resolve_request(
        spec, spec_dir=".", seed_override=None
    )
    assert request["measurements"][0]["limits"] == {"min": 0.3, "max": 0.7}
    assert carried == {"vout": gated}
    report = {"measurements": [{"name": "vout", "limits": {"min": 0.3, "max": 0.7}}]}
    restored = yield_campaign._restore_yield_only_limits(report, carried)
    assert restored["measurements"][0]["limits"] == {"min": 0.3, "max": 0.7, **gated}
