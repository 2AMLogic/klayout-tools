"""The reader plumbing behind `klt yield`'s count input (issue #9989).

A sample-set entry carrying ``criteria`` instead of ``samples`` is a count
entry: an operating point whose binary counts are graded as given, each
criterion naming its sample unit, count pair, statistic, comparator and
literal threshold. These tests pin the reader -- shape, provenance pass-through
and every junk input it refuses -- without needing the native extension. The
grading itself is ``tests/test_yield_counts.py``.
"""

from __future__ import annotations

import pytest

from _yield_count_support import (
    CONTROL,
    POINT,
    count_doc,
    criterion,
    two_criterion_point,
)
from klayout_tools.yield_analysis import (
    YieldError,
    _measurements_from_sample_set,
    _read_samples,
)


def test_count_entry_is_read_as_an_operating_point(tmp_path):
    path = count_doc(
        tmp_path,
        two_criterion_point(),
        {
            "seed": 20261219,
            "stop": {"outcome": "capped", "cap": 1000},
            "negative_control": {**CONTROL, "description": "ack gated off"},
        },
    )
    kind, entries, _source = _read_samples(path)
    assert kind == "sample-set"
    assert entries == [
        {
            "name": POINT,
            "seed": 20261219,
            "stop": {"outcome": "capped", "cap": 1000},
            "criteria": two_criterion_point(),
            "negative_control": {**CONTROL, "description": "ack gated off"},
        }
    ]


def test_count_entry_provenance_is_optional_and_echoed_as_supplied(tmp_path):
    (bare,) = _read_samples(count_doc(tmp_path, [criterion()]))[1]
    assert (bare["seed"], bare["stop"], bare["negative_control"]) == (None, None, None)

    path = count_doc(
        tmp_path,
        [criterion("perfect", "trial", 40, 40, comparator=">=", threshold=1)],
        {"seed": "seed-42", "stop": {"outcome": "stopped"}},
    )
    (entry,) = _read_samples(path)[1]
    assert entry["seed"] == "seed-42"
    assert entry["stop"] == {"outcome": "stopped", "cap": None}
    # A JSON integer threshold is normalised to a float, like `limits.min`.
    assert entry["criteria"][0]["threshold"] == 1.0


@pytest.mark.parametrize(
    ("criteria", "message"),
    [
        ([], "criteria must be a non-empty array"),
        ("39/40", "criteria must be a non-empty array"),
        ([{"unit": "packet", "numerator": 39, "denominator": 40}], "malformed"),
        ([criterion(unit="")], "criterion 'delivery' unit must be a non-empty"),
        ([criterion(numerator=1.5)], "numerator must be a non-negative integer"),
        ([criterion(numerator=True)], "numerator must be a non-negative integer"),
        ([criterion(denominator=-40)], "denominator must be a non-negative integer"),
        ([criterion(denominator=None)], "denominator must be a non-negative integer"),
        ([criterion(statistic="upper")], "statistic must be one of 'observed'"),
        ([criterion(statistic=None)], "statistic must be one of"),
        (
            [criterion(comparator="=<")],
            r"comparator must be one of '<', '<=', '>', '>='",
        ),
        ([criterion(threshold="0.975")], "threshold must be a finite number"),
        ([criterion(threshold=True)], "threshold must be a finite number"),
    ],
)
def test_count_criterion_junk_is_rejected_by_the_reader(tmp_path, criteria, message):
    with pytest.raises(YieldError, match=message):
        _read_samples(count_doc(tmp_path, criteria))


def test_an_entry_declaring_both_samples_and_criteria_is_an_error(tmp_path):
    path = count_doc(
        tmp_path, None, entry={"name": "m", "samples": [1.0], "criteria": []}
    )
    with pytest.raises(YieldError, match="declares both 'samples' and 'criteria'"):
        _read_samples(path)


@pytest.mark.parametrize("seed", ["", "  ", 1.5, True, [], {"seed": 1}])
def test_count_entry_seed_junk_is_rejected(tmp_path, seed):
    with pytest.raises(
        YieldError, match="seed must be an integer or a non-empty string"
    ):
        _read_samples(count_doc(tmp_path, [criterion()], {"seed": seed}))


@pytest.mark.parametrize(
    ("stop", "message"),
    [
        ("capped", "stop must be an object with a string 'outcome'"),
        ({"outcome": ""}, "stop.outcome must be a non-empty string"),
        ({"cap": 1000}, "stop.outcome must be a non-empty string"),
        ({"outcome": "capped", "cap": -1}, "stop.cap must be a non-negative integer"),
        ({"outcome": "capped", "cap": 1.5}, "stop.cap must be a non-negative integer"),
    ],
)
def test_count_entry_stop_junk_is_rejected(tmp_path, stop, message):
    with pytest.raises(YieldError, match=message):
        _read_samples(count_doc(tmp_path, [criterion()], {"stop": stop}))


@pytest.mark.parametrize(
    ("control", "message"),
    [
        ([0] * 10, "negative_control must be an object"),
        (
            {"samples": [0] * 10},
            "negative_control on a count entry carries 'numerator'/'denominator' "
            "counts, not 'samples'",
        ),
        (
            {"numerator": 0, "denominator": 10},
            "negative_control unit must be a non-empty",
        ),
        (
            {"unit": "packet", "numerator": 0},
            "denominator must be a non-negative integer",
        ),
        (
            {**CONTROL, "description": 7},
            "negative_control.description must be a string",
        ),
    ],
)
def test_count_negative_control_junk_is_rejected(tmp_path, control, message):
    with pytest.raises(YieldError, match=message):
        _read_samples(count_doc(tmp_path, [criterion()], {"negative_control": control}))


@pytest.mark.parametrize(
    ("control", "message"),
    [
        ({"not_applicable": False, "reason": "r"}, "not_applicable must be true"),
        ({"not_applicable": True}, "no non-empty string 'reason'"),
        ({"not_applicable": True, "reason": " "}, "no non-empty string 'reason'"),
    ],
)
def test_a_malformed_not_applicable_count_control_is_an_error(
    tmp_path, control, message
):
    with pytest.raises(YieldError, match=message):
        _read_samples(count_doc(tmp_path, [criterion()], {"negative_control": control}))


def test_a_not_applicable_count_control_is_read_like_a_sample_entries(tmp_path):
    path = count_doc(
        tmp_path,
        [criterion()],
        {"negative_control": {"not_applicable": True, "reason": " by design "}},
    )
    (entry,) = _read_samples(path)[1]
    assert entry["negative_control"] == {"not_applicable": True, "reason": "by design"}


def test_sample_entries_beside_a_count_entry_are_still_expanded(tmp_path):
    """One document may mix both entry kinds; each keeps its own reader."""
    doc = {
        "measurements": [
            {"name": "vref", "samples": [1.0, None, 2.0], "limits": {"min": 0.5}},
            {"name": POINT, "criteria": [criterion()]},
        ]
    }
    vref, point = _measurements_from_sample_set(doc)
    assert (vref["samples"], vref["errored"]) == ([1.0, 2.0], 1)
    assert point["criteria"][0]["numerator"] == 39
    assert "samples" not in point


def test_the_count_document_is_still_a_sample_set_for_the_cli(tmp_path):
    kind, _entries, source = _read_samples(count_doc(tmp_path, [criterion()]))
    assert kind == "sample-set"
    assert source["kind"] == "sample-set"
