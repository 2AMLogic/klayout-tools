"""Shared fixtures for the issue-#9989 count-input tests.

One operating point, its criteria, and the two document builders the
``klt yield`` count tests need -- the shape ``tests/test_yield_counts.py``
grades and ``tests/test_yield_count_reader.py`` checks the plumbing of. Split
out like ``tests/_yield_corner_support.py`` so each test file stays under the
file-size ratchet.
"""

from __future__ import annotations

import json

#: The exact 95% Clopper-Pearson endpoints of 39 successes in 40 trials --
#: the issue's reproduction, quoted at full precision.
DELIVERY_LOW = 0.8684141415172346
DELIVERY_HIGH = 0.9993672550679507
CONTROL = {"unit": "packet", "numerator": 0, "denominator": 10}
POINT = "tt_1p80V_27C"


def criterion(
    name="delivery", unit="packet", numerator=39, denominator=40, **overrides
):
    """One count criterion in its default form: the 39/40 delivery draw,
    graded on the lower confidence endpoint."""
    return {
        "name": name,
        "unit": unit,
        "numerator": numerator,
        "denominator": denominator,
        "statistic": "lower_bound",
        "comparator": ">=",
        "threshold": 0.975,
        **overrides,
    }


def loss(**overrides):
    """2 losses in 100 attempted transactions against an observed ceiling."""
    base = criterion(
        "transaction_loss",
        "transaction",
        2,
        100,
        statistic="observed",
        comparator="<=",
        threshold=0.02,
    )
    base.update(overrides)
    return base


def two_criterion_point():
    """The two-criterion example docs/cli/yield.md documents: one operating
    point held to a delivery claim on its lower confidence endpoint and, over
    a second denominator, to an observed loss ceiling."""
    return [criterion(), loss()]


def count_doc(tmp_path, criteria, extra=None, entry=None, filename="counts.json"):
    """A sample-set document holding one count entry (an operating point):
    its ``criteria`` plus optional provenance ``extra``, or a whole ``entry``."""
    entry = entry or {"name": POINT, "criteria": criteria, **(extra or {})}
    path = tmp_path / filename
    path.write_text(json.dumps({"measurements": [entry]}))
    return str(path)


def sample_set(tmp_path, samples, limits, name="samples.json"):
    """A sample-set document holding one sample-array measurement."""
    entry = {"name": "m", "samples": samples, "limits": limits}
    path = tmp_path / name
    path.write_text(json.dumps({"measurements": [entry]}))
    return str(path)
