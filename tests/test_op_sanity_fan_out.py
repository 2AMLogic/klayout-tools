"""Work-bound regression tests for the `--op-lint` hierarchy-expansion cap
(issue #8466).

The fan-out case must return quickly at the default cap, but a wall-clock
assertion failed on a loaded hosted runner while both functional assertions
passed. These tests bound the *work* instead -- the number of
`_walk_instance` visits, which a scheduling delay cannot change -- with a
CPU-time backstop and a negative control proving the budget trips when the
cap stops working. Split out of test_op_sanity.py for the file-size
ratchet."""

from __future__ import annotations

import time

import pytest

from klayout_tools import op_sanity
from test_op_sanity import _fan_out_netlist


def _count_instance_walks(monkeypatch, budget: int) -> list[int]:
    """Wrap ``_walk_instance`` so every visit is counted (the recursion
    resolves the name through the module globals, so it sees the wrapper) and
    the walk fails fast once it exceeds ``budget`` visits. Returns the running
    count as a one-element list."""
    original = op_sanity._walk_instance
    visits = [0]

    def counting_walk(*args, **kwargs):
        visits[0] += 1
        assert visits[0] <= budget, (
            f"hierarchy walk exceeded its budget of {budget} _walk_instance visits"
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(op_sanity, "_walk_instance", counting_walk)
    return visits


def test_parse_netlist_fan_out_case_returns_quickly_at_the_default_cap(monkeypatch):
    budget = 2 * op_sanity._MAX_EXPANDED_INSTANCES
    visits = _count_instance_walks(monkeypatch, budget)
    start = time.process_time()
    parsed = op_sanity.parse_netlist(_fan_out_netlist(7, 8), {})

    assert parsed.expansion_truncated
    assert parsed.expanded_instances == op_sanity._MAX_EXPANDED_INSTANCES
    assert visits[0] <= budget
    assert time.process_time() - start < 10.0


def test_parse_netlist_fan_out_walk_budget_trips_when_the_cap_is_disabled(monkeypatch):
    monkeypatch.setattr(op_sanity, "_MAX_EXPANDED_INSTANCES", 10**9)
    visits = _count_instance_walks(monkeypatch, budget=1000)

    with pytest.raises(AssertionError):
        op_sanity.parse_netlist(_fan_out_netlist(5, 8), {})

    assert visits[0] == 1001
