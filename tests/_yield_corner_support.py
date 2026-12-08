"""Shared fixtures for the issue-#9408 per-corner `target_sigma` tests.

Two corners, one measurement, and a `klt sim` Monte Carlo report builder
whose samples are attributed corner by corner -- the shape
``tests/test_yield_sigma_scope.py`` gates and
``tests/test_yield_sample_corners.py`` checks the plumbing of.
"""

from __future__ import annotations

import json
from statistics import NormalDist

_CORNER_A = "tt/1.800V/27C"
_CORNER_B = "ss/1.620V/125C"
_PER_CORNER = {
    "min": -4.0,
    "max": 4.0,
    "target_sigma": 3.0,
    "target_sigma_scope": "per_corner",
}


def _grid(n, mu=0.0, sigma=1.0):
    """`n` inverse-CDF-spaced draws from `N(mu, sigma)` -- deterministic, and
    as close to the analytic distribution as a finite sample gets."""
    return [mu + sigma * NormalDist().inv_cdf((i - 0.5) / n) for i in range(1, n + 1)]


def _mc_report(tmp_path, draws, limits, name="vref", filename="sim.json"):
    """A `klt sim` Monte Carlo report over one measurement: ``draws`` maps an
    originating corner to its per-sample values (``None`` = errored)."""
    corners = []
    index = 0
    for origin, values in draws.items():
        for value in values:
            corners.append(
                {
                    "corner_id": f"{origin}/mc{index}",
                    "status": "pass",
                    "measurements": [{"name": name, "value": value, "unit": "V"}],
                    "monte_carlo": {"sample_index": index, "seed": 1000 + index},
                }
            )
            index += 1
    report = {
        "schema_version": 1,
        "netlist": "tb.spice",
        "status": "pass",
        "environment": {"monte_carlo": {"n": index, "seed": 1000}},
        "measurements": [{"name": name, "unit": "V", "limits": limits}],
        "corners": corners,
    }
    path = tmp_path / filename
    path.write_text(json.dumps(report))
    return str(path)


def _write_json(path, doc):
    path.write_text(json.dumps(doc))
    return str(path)


def _hiding_report(tmp_path, limits=_PER_CORNER):
    """Two corners, one population each: ``tt`` is comfortably inside 3 sigma
    on its own, ``ss`` is outside it, and the pool passes anyway."""
    return _mc_report(
        tmp_path,
        {_CORNER_A: _grid(2000, 0.0, 0.5), _CORNER_B: _grid(2000, 0.0, 1.6)},
        limits,
    )
