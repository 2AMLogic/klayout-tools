"""Structural pins for the ``yield`` group's module split (issue #8724).

``yield_analysis.py`` was decomposed into ``yield_base`` (leaf vocabulary),
``yield_readers`` (measurement readers), ``yield_samples`` (``klt
yield-samples``) and ``yield_csv_control`` (``klt yield-csv``). Behaviour is
covered by ``tests/test_yield.py`` and friends, which import every name from
``klayout_tools.yield_analysis`` exactly as before; these tests pin the
properties the split exists for, so a later edit cannot quietly undo them.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from klayout_tools import (
    _jsonnum,
    yield_analysis,
    yield_base,
    yield_csv_control,
    yield_provenance,
    yield_readers,
    yield_samples,
    yield_sampling_fields,
)
from klayout_tools.yield_base import YieldError

_SRC = Path(yield_analysis.__file__).resolve().parent


def test_moved_names_are_re_exported_from_yield_analysis():
    # Every CLI adapter, sibling module and test keeps importing from
    # `klayout_tools.yield_analysis`; each name must be the sibling's own
    # object, not a copy, so monkeypatching and `is` checks keep working.
    assert yield_analysis.YieldError is yield_base.YieldError
    assert (
        yield_analysis.SAMPLE_SET_SCHEMA_VERSION is yield_base.SAMPLE_SET_SCHEMA_VERSION
    )
    assert (
        yield_analysis._SIM_INCONCLUSIVE_STATUS is yield_base._SIM_INCONCLUSIVE_STATUS
    )
    assert (
        yield_analysis._measurements_from_sim_report
        is yield_readers._measurements_from_sim_report
    )
    assert (
        yield_analysis._read_qualification_keys
        is yield_readers._read_qualification_keys
    )
    assert yield_analysis.derive_sample_set is yield_samples.derive_sample_set
    assert (
        yield_analysis.derive_sample_set_from_csv
        is yield_csv_control.derive_sample_set_from_csv
    )


@pytest.mark.parametrize(
    ("owner", "names"),
    [
        (_jsonnum, ("is_finite_number", "is_int", "is_number")),
        (
            yield_csv_control,
            (
                "_csv_reader",
                "_csv_row_group",
                "_csv_row_sample",
                "_read_csv_bytes",
                "draw_csv_rows",
            ),
        ),
        (yield_provenance, ("_spec_row_from", "nominal_provenance")),
        (
            yield_readers,
            (
                "_count_from",
                "_draw_from_mc_corners",
                "_is_distrusted",
                "_negative_control_from",
                "_not_applicable_control_from",
            ),
        ),
        (
            yield_samples,
            (
                "_derived_entry",
                "_draw_count",
                "_index_by_name",
                "_load_sim_report_bytes",
                "_matched_pair",
                "_selected_names",
                "_sim_report_entries",
                "_unique_match",
            ),
        ),
        (yield_sampling_fields, ("_analytic_cross_check_from", "_sampling_from")),
    ],
)
def test_legacy_helpers_are_importable_from_yield_analysis(owner, names):
    for name in names:
        assert getattr(yield_analysis, name) is getattr(owner, name)


def test_lazy_import_shim_is_gone_and_siblings_raise_the_leaf_error():
    # `yield_provenance._yield_error` existed only because `YieldError` lived
    # in `yield_analysis`, which imports that module at load time. With the
    # error in the `yield_base` leaf the shim is deleted and both readers
    # raise it directly.
    assert not hasattr(yield_provenance, "_yield_error")
    with pytest.raises(YieldError, match="spec_row must be a string"):
        yield_provenance._spec_row_from(1, "m", "sample set")
    with pytest.raises(YieldError, match="has a non-object sampling"):
        yield_sampling_fields._sampling_from(1, "m", "sample set")


def test_yield_base_is_a_leaf():
    # The leaf must import nothing `yield*`, or the cycle the shim worked
    # around comes back. Checked on the AST, like the import-boundary gate.
    tree = ast.parse((_SRC / "yield_base.py").read_text())
    imported = [
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    ]
    assert [m for m in imported if "yield" in m] == []


def test_yield_samples_reads_both_inputs_through_the_shared_sim_report_reader():
    # The draw-screening rules must be decided in one place: `klt
    # yield-samples` resolves the same function object `klt yield` does.
    assert (
        yield_samples._measurements_from_sim_report
        is yield_readers._measurements_from_sim_report
    )


def test_importance_weights_are_validated_by_one_helper(monkeypatch):
    calls: list[tuple[object, str, str]] = []

    def fake(raw_weights, name, where):
        calls.append((raw_weights, name, where))
        return [0.5]

    monkeypatch.setattr(yield_sampling_fields, "_importance_weights", fake)
    out = yield_sampling_fields._sampling_from(
        {"strategy": "importance", "weights": [1, 2]}, "m", "sample set"
    )
    assert out == {"strategy": "importance", "weights": [0.5]}
    assert calls == [([1, 2], "m", "sample set")]


@pytest.mark.parametrize(
    ("weights", "message"),
    [
        ([], "must be a non-empty array"),
        ("1,2", "must be a non-empty array"),
        ([1, "x"], "entries must be numbers"),
    ],
)
def test_importance_weights_rejects_junk(weights, message):
    with pytest.raises(YieldError, match=message):
        yield_sampling_fields._importance_weights(weights, "m", "sample set")


def test_importance_weights_accept_numbers():
    out = yield_sampling_fields._importance_weights([1, 2.5], "m", "sample set")
    assert out == [1.0, 2.5]


def test_both_sample_readers_share_one_parser(monkeypatch):
    # A measurement's own `samples` and a negative control's used to carry
    # two copies of the same screening loop; both must now route through
    # `_parse_samples`.
    calls: list[str] = []

    def fake(raw_samples, errored, subject):
        calls.append(subject)
        return [1.0], 7

    monkeypatch.setattr(yield_readers, "_parse_samples", fake)
    control = yield_readers._negative_control_from(
        {"samples": [5.0]}, "m", "sample set"
    )
    (entry,) = yield_readers._measurements_from_sample_set(
        {"measurements": [{"name": "m", "samples": [5.0]}]}
    )
    assert calls == [
        "sample set: measurement 'm' negative_control",
        "sample set: measurement 'm'",
    ]
    assert (control["samples"], control["errored"]) == ([1.0], 7)
    assert (entry["samples"], entry["errored"]) == ([1.0], 7)


def test_parse_samples_folds_nulls_into_errored():
    out = yield_readers._parse_samples([1, None, 2.5, None], 3, "subject")
    assert out == ([1.0, 2.5], 5)
    assert yield_readers._parse_samples([], None, "subject") == ([], 0)


@pytest.mark.parametrize(
    ("raw_samples", "message"),
    [
        (None, "subject has no 'samples' array"),
        ("1 2", "subject has no 'samples' array"),
        ([1, "x"], "subject has a non-numeric sample value"),
    ],
)
def test_parse_samples_rejects_junk(raw_samples, message):
    with pytest.raises(YieldError, match=message):
        yield_readers._parse_samples(raw_samples, 0, "subject")


def test_run_yield_limit_merging_lives_in_one_helper():
    # `run_yield` hands limit merging / skipping to `_prepare_request_measurements`,
    # which returns the request list plus the Python-side warnings and the
    # issue #4523 verdicts the native core must never see.
    selected = [
        {"name": "limited", "limits": {"min": 0.0}, "negative_control": None},
        {"name": "unlimited", "limits": {}, "negative_control": None},
        {
            "name": "na",
            "limits": {"max": 1.0},
            "negative_control": {"not_applicable": True, "reason": "by design"},
        },
    ]
    request, warnings, not_applicable = yield_analysis._prepare_request_measurements(
        selected, {"limited": {"max": 2.0}}, {"target_yield": 0.9}, None
    )
    assert [m["name"] for m in request] == ["limited", "na"]
    assert request[0]["limits"] == {"min": 0.0, "max": 2.0, "target_yield": 0.9}
    assert request[1]["limits"] == {"max": 1.0, "target_yield": 0.9}
    assert request[1]["negative_control"] is None
    assert warnings == [
        "measurement 'unlimited' declares no spec limits and was skipped; "
        "supply limits via --limits to include it"
    ]
    assert not_applicable == {"na": "by design"}


def test_prepare_request_measurements_rejects_an_explicit_unlimited_measurement():
    selected = [{"name": "unlimited", "limits": {}, "negative_control": None}]
    with pytest.raises(YieldError, match="was requested explicitly but declares no"):
        yield_analysis._prepare_request_measurements(selected, {}, {}, ["unlimited"])
