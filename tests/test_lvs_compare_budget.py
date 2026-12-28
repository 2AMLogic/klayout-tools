"""The per-pass compare budget ``options.compare_timeout_s`` gives a
``klayout``-engine compare pass (issue #9163), and the deadline checkpoints
the ``options.derive_net_anchors`` refinement observes under it.

``CompareBudget`` is the primitive; ``test_lvs_derived_anchor_timeout.py``
exercises it through ``klt lvs`` and reuses the hand-driven clock and
call-spy helpers defined here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import klayout.db as kdb
import pytest

import test_lvs as base
import test_lvs_same_nets_replay as replay
from klayout_tools import lvs, lvs_derived_anchors, lvs_timeout
from klayout_tools.lvs_timeout import CompareBudget, CompareTimeout

_BUDGET = 10.0


class _Clock:
    """``time.monotonic`` under the test's control: every read returns the
    same instant until the test moves it (or :attr:`step` does), so a phase
    "takes" exactly as long as a test says it does."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.step = 0.0

    def __call__(self) -> float:
        self.now += self.step
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _Checkpoint:
    """A deadline checkpoint that gives out on its ``expires_at``-th call."""

    def __init__(self, expires_at: int) -> None:
        self.expires_at = expires_at
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1
        if self.calls == self.expires_at:
            raise CompareTimeout(_BUDGET, _BUDGET)


class _StubCompare:
    """A ``lvs._guarded_compare`` stand-in: records the ``timeout_s`` it is
    handed and answers ``result(timeout_s)``."""

    def __init__(self, result: Callable[[float | None], tuple]) -> None:
        self.handed: list[float | None] = []
        self._result = result

    def __call__(self, comparer, layout_netlist, reference_netlist, timeout_s, context):
        self.handed.append(timeout_s)
        return self._result(timeout_s)


def install_clock(monkeypatch) -> _Clock:
    """Make ``time.monotonic`` a :class:`_Clock` the test moves by hand."""
    fake = _Clock()
    # Only the compare budget uses the test clock; the process supervisor
    # needs a real monotonic clock for its IPC waits.
    monkeypatch.setattr(lvs_timeout, "time", SimpleNamespace(monotonic=fake))
    return fake


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    return install_clock(monkeypatch)


def _spy(monkeypatch, owner, name, before=None, after=None) -> list:
    """Wrap ``owner.name``: records ``(args, kwargs)`` per call, and runs
    ``before(call number)`` / ``after()`` around each call of the real
    function."""
    calls: list = []
    real = getattr(owner, name)

    def wrapper(*args, **kwargs):
        calls.append((args, kwargs))
        if before is not None:
            before(len(calls))
        result = real(*args, **kwargs)
        if after is not None:
            after()
        return result

    monkeypatch.setattr(owner, name, wrapper)
    return calls


def test_a_budget_is_spent_at_its_deadline_and_never_launches_a_compare(clock):
    budget = CompareBudget(_BUDGET)

    clock.advance(9.0)
    budget.check()

    clock.advance(1.0)
    with pytest.raises(CompareTimeout, match="exceeded 10s") as spent:
        budget.check()

    assert (spent.value.timeout_s, spent.value.elapsed_s) == (_BUDGET, _BUDGET)
    assert budget.spent is spent.value
    with pytest.raises(CompareTimeout):
        budget.check()
    assert budget.guarded_compare(None, None, None, {}) == (False, spent.value)


def test_an_unbounded_budget_hands_the_compare_no_deadline(clock, monkeypatch):
    """No ``options.compare_timeout_s``: nothing to observe, however long a
    phase takes, and the compare is launched with no deadline."""
    stub = _StubCompare(lambda timeout_s: (True, None))
    monkeypatch.setattr(lvs, "_guarded_compare", stub)
    clock.step = 1.0  # Each read would advance the clock.
    before = clock.now
    budget = CompareBudget(None)
    for _ in range(6):
        budget.check()

    assert budget.spent is None
    assert budget.guarded_compare("c", "l", "r", {}) == (True, None)
    assert stub.handed == [None]
    assert clock.now == before


def test_a_compare_timeout_is_reported_against_the_option(clock, monkeypatch):
    """The compare runs on the remainder, but its timeout names the caller's
    budget and the whole pass's elapsed time, not the remainder."""
    stub = _StubCompare(lambda timeout_s: (False, CompareTimeout(timeout_s, timeout_s)))
    monkeypatch.setattr(lvs, "_guarded_compare", stub)
    budget = CompareBudget(_BUDGET)
    clock.advance(6.0)
    budget.check()  # Derivation completed.
    clock.advance(11.0)  # Bookkeeping before the compare.

    result, timeout = budget.guarded_compare("c", "l", "r", {})

    assert stub.handed == [4.0]
    assert result is False
    assert (timeout.timeout_s, timeout.elapsed_s) == (_BUDGET, _BUDGET)


_NETLISTS: list[kdb.Netlist] = []


def _ladder_circuit(tmp_path: Path):
    """The ladder as one ``kdb.Circuit``. A circuit is valid only while the
    netlist it belongs to is alive, so each read netlist is retained."""
    netlist = kdb.Netlist()
    netlist.read(
        base._write(tmp_path / "ladder.spice", replay._LADDER),
        kdb.NetlistSpiceReader(),
    )
    _NETLISTS.append(netlist)
    return netlist.circuit_by_name("LADDER")


@pytest.mark.parametrize(
    ("expires_at", "graphs", "rounds_run", "collected"),
    [
        (0, 2, 3, 1),
        (1, 1, 0, 0),
        (2, 2, 0, 0),
        (3, 2, 0, 0),
        (4, 2, 1, 0),
        (5, 2, 2, 0),
        (6, 2, 3, 0),
        (7, 2, 3, 1),
    ],
)
def test_the_derivation_stops_at_the_checkpoint_that_expires(
    tmp_path, monkeypatch, expires_at, graphs, rounds_run, collected
):
    """The ladder's derivation observes its deadline seven times: after each
    of its two graph builds, at the top of each of its three rounds, and
    before and after the pair collection. An expiry at any checkpoint stops
    the derivation there (``expires_at`` 0 never does)."""
    built = _spy(monkeypatch, lvs_derived_anchors, "_circuit_graph")
    rounds = _spy(monkeypatch, lvs_derived_anchors, "_refine_round")
    pairs = _spy(monkeypatch, lvs_derived_anchors, "_unique_pairs")
    circuit = _ladder_circuit(tmp_path)
    check = _Checkpoint(expires_at)

    if expires_at:
        with pytest.raises(CompareTimeout, match="exceeded 10s"):
            lvs_derived_anchors._derive(circuit, circuit, {}, check=check)
    else:
        candidates = lvs_derived_anchors._derive(circuit, circuit, {}, check=check)
        assert len(candidates.pairs) == 4
        assert candidates.rounds == 3

    assert (len(built), len(rounds), len(pairs)) == (graphs, rounds_run, collected)
    assert check.calls == (expires_at or 7)
