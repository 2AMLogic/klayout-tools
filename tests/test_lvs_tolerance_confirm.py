"""Whether a trial pairing of ``options.parameter_tolerance`` is confirmed.

Issue #11339. A pair proposed from an unmatched cascade
(``tests/test_lvs_tolerance_pairing_units.py``) is disclosed only when the
compare behind the report matched it on corresponding nets
(``klayout_tools.lvs_tolerance_evidence``). These drive that evidence, and the
confirm / restore / re-compare / timeout decisions of
``klayout_tools.lvs_tolerance_passes``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from klayout_tools import lvs_tolerance_evidence as evidence
from klayout_tools import lvs_tolerance_pairing as pairing
from klayout_tools import lvs_tolerance_passes as passes
from klayout_tools.lvs_mismatch_tolerance import _ToleratedParam
from klayout_tools.lvs_timeout import CompareTimeout
from test_lvs_tolerance_pairing_units import _circuit, _compared

# --------------------------------------------------------------------------- #
# Connectivity evidence
# --------------------------------------------------------------------------- #


def _resistor_pair(layout_ends, *, layout_cell_net=None, reference_cell_net=None):
    """``R1`` in series with ``R2`` from pin ``a`` to pin ``b`` on each side,
    the layout's ``R1`` drawn on ``layout_ends``, optionally with an instance
    of a one-pin cell on a named net. Returns the logger and the ``R1`` pair."""
    import klayout.db as kdb

    circuits = []
    netlists = []
    for ends, cell_net in (
        (layout_ends, layout_cell_net),
        (("a", "x"), reference_cell_net),
    ):
        netlist = kdb.Netlist()
        netlists.append(netlist)
        resistor = kdb.DeviceClassResistor()
        resistor.name = "r"
        netlist.add(resistor)
        circuit = _circuit(
            netlist,
            "top",
            "ab",
            [(resistor, "R1", list(ends)), (resistor, "R2", ["x", "b"])],
        )
        if cell_net is not None:
            cell = _circuit(netlist, "cell", "p", [])
            instance = circuit.create_subcircuit(cell, "X1")
            net = next(n for n in circuit.each_net() if n.name == cell_net)
            instance.connect_pin(cell.pin_by_name("p").id(), net)
        circuits.append(circuit)
    logger = _compared(*circuits)
    a, b = (next(c.each_device()) for c in circuits)
    # The netlists own the devices; keep them alive with the pair.
    return logger, pairing._CascadePair(a, b, []), netlists


def test_interchangeable_terminals_correspond_in_either_order():
    logger, pair, _netlists = _resistor_pair(("x", "a"))

    assert evidence._confirmed_pairs([pair], logger) == [pair]


def test_pair_is_not_confirmed_when_the_compare_did_not_match_it():
    logger, pair, _netlists = _resistor_pair(("a", "x"))
    logger.device_matches.clear()

    assert evidence._confirmed_pairs([pair], logger) == []


@pytest.mark.parametrize(("cell_net", "confirmed"), [("x", True), ("a", False)])
def test_unmatched_nets_correspond_only_with_the_same_subcircuit_pins(
    cell_net, confirmed
):
    """A net the comparer left unmatched is corroborated by what it connects,
    a subcircuit pin included."""
    logger, pair, _netlists = _resistor_pair(
        ("a", "x"), layout_cell_net="x", reference_cell_net=cell_net
    )
    logger.net_matches.clear()

    assert bool(evidence._confirmed_pairs([pair], logger)) is confirmed


# --------------------------------------------------------------------------- #
# Confirm, revert, resync
# --------------------------------------------------------------------------- #


class _Device:
    def __init__(self, device_id):
        self._id = device_id

    def circuit(self):
        return SimpleNamespace(name="top")

    def id(self):
        return self._id


class _Netlist:
    """Records ``set_parameter`` calls by ``(device id, parameter id)``."""

    def __init__(self):
        self.values = {}

    def circuit_by_name(self, name):
        return self

    def device_by_id(self, device_id):
        def set_parameter(param_id, value):
            self.values[(device_id, param_id)] = value

        return SimpleNamespace(set_parameter=set_parameter)


def _snap(device_id, layout_value, reference_value):
    return _ToleratedParam(
        circuit_name="top",
        device_id=device_id,
        param_id=0,
        display_name="r",
        layout_value=layout_value,
        reference_value=reference_value,
        layout_device=f"${device_id}",
        reference_device=f"R{device_id}",
        device_class="rppd",
        relative_delta=abs(layout_value - reference_value) / layout_value,
    )


def _outcome(matched, result=False, timeout=None):
    logger = SimpleNamespace(device_matches=list(matched))
    return passes._ToleranceOutcome(SimpleNamespace(logger=logger), result, timeout)


@pytest.fixture(autouse=True)
def _fake_evidence(monkeypatch):
    """The fake outcomes carry no nets: confirm a pair by its device match
    alone. The connectivity half has its own tests above."""

    def confirmed(trial, logger):
        if not isinstance(logger, SimpleNamespace):
            return evidence._confirmed_pairs(trial, logger)
        matched = {pairing._pair_key(a, b) for a, b in logger.device_matches}
        return [
            pair
            for pair in trial
            if pairing._pair_key(pair.layout_device, pair.reference_device) in matched
        ]

    monkeypatch.setattr(passes, "_confirmed_pairs", confirmed)


def _apply(snaps, *, trial, compares, before):
    """``_apply_and_compare`` on ``snaps``/``trial`` against the outcomes the
    mocked compare returns in order: the result, the disclosures, the values
    the reference netlist ended with, and how many compares ran."""
    netlist = _Netlist()
    calls = []

    def compare(_budget):
        calls.append(_budget)
        return compares[len(calls) - 1]

    outcome, disclosed = passes._apply_and_compare(
        snaps,
        trial=trial,
        before=before,
        budget=None,
        compare=compare,
        reference_netlist=netlist,
        tolerance=0.01,
    )
    return outcome, disclosed, netlist.values, len(calls)


def test_trial_confirmed_by_a_better_compare_is_disclosed():
    """The compare matched the pair and more devices than before: the snap
    stays, one disclosure per record, and no second compare."""
    pair = pairing._CascadePair(_Device(1), _Device(1), [_snap(1, 1000.5, 1000.0)])
    after = _outcome([(_Device(1), _Device(1))])

    outcome, disclosed, values, compares = _apply(
        pair.records, trial=[pair], compares=[after], before=_outcome([])
    )

    assert outcome is after
    assert len(disclosed) == 1
    assert values == {(1, 0): 1000.5}
    assert compares == 1


def test_trial_that_moves_the_failure_elsewhere_is_reverted():
    """A pair the compare matched without matching more devices than before
    gained nothing: every trial value goes back, the previous outcome stands,
    nothing is disclosed, and no second compare runs."""
    pair = pairing._CascadePair(_Device(1), _Device(1), [_snap(1, 1000.5, 1000.0)])
    before = _outcome([(_Device(9), _Device(9))])
    after = _outcome([(_Device(1), _Device(1))])

    outcome, disclosed, values, compares = _apply(
        pair.records, trial=[pair], compares=[after], before=before
    )

    assert outcome is before
    assert disclosed == []
    assert values == {(1, 0): 1000.0}
    assert compares == 1


def test_partly_confirmed_trial_restores_the_rest_and_compares_again():
    """Of two proposed pairs the compare matched one and improved on the
    pass before it: that pair is disclosed, the other's values are restored,
    and the outcome is the compare that ran on the restored values."""
    first = pairing._CascadePair(_Device(1), _Device(1), [_snap(1, 1000.5, 1000.0)])
    second = pairing._CascadePair(_Device(2), _Device(2), [_snap(2, 500.35, 500.0)])
    resync = _outcome([(_Device(1), _Device(1))])

    outcome, disclosed, values, compares = _apply(
        [*first.records, *second.records],
        trial=[first, second],
        compares=[_outcome([(_Device(1), _Device(1))]), resync],
        before=_outcome([]),
    )

    assert outcome is resync
    assert len(disclosed) == 1
    assert values == {(1, 0): 1000.5, (2, 0): 500.0}
    assert compares == 2


def test_rollback_that_unpairs_a_confirmed_pair_discloses_nothing():
    """The compare after a partial rollback no longer matches the pair the
    first one did: it is restored too, and the previous outcome stands."""
    first = pairing._CascadePair(_Device(1), _Device(1), [_snap(1, 1000.5, 1000.0)])
    second = pairing._CascadePair(_Device(2), _Device(2), [_snap(2, 500.35, 500.0)])
    before = _outcome([])

    outcome, disclosed, values, compares = _apply(
        [*first.records, *second.records],
        trial=[first, second],
        compares=[_outcome([(_Device(1), _Device(1))]), _outcome([])],
        before=before,
    )

    assert outcome is before
    assert disclosed == []
    assert values == {(1, 0): 1000.0, (2, 0): 500.0}
    assert compares == 2


@pytest.mark.parametrize("timed_out_compare", [1, 2])
def test_trial_compare_that_times_out_is_restored_and_propagated(timed_out_compare):
    """Whether the first confirming compare or the one after a rollback runs
    out of time, every trial value goes back and the timeout is the outcome."""
    first = pairing._CascadePair(_Device(1), _Device(1), [_snap(1, 1000.5, 1000.0)])
    second = pairing._CascadePair(_Device(2), _Device(2), [_snap(2, 500.35, 500.0)])
    timed_out = _outcome([], timeout=CompareTimeout(1.0, 2.0))
    compares = [_outcome([(_Device(1), _Device(1))])][: timed_out_compare - 1]

    outcome, disclosed, values, ran = _apply(
        [*first.records, *second.records],
        trial=[first, second],
        compares=[*compares, timed_out],
        before=_outcome([]),
    )

    assert outcome is timed_out
    assert disclosed == []
    assert values == {(1, 0): 1000.0, (2, 0): 500.0}
    assert ran == timed_out_compare


def test_rollback_that_does_not_settle_is_abandoned():
    """Every re-compare unpairs one more pair: after the pass cap the trial is
    given up whole rather than re-compared once per proposal."""
    trial = [
        pairing._CascadePair(_Device(i), _Device(i), [_snap(i, 1000.5, 1000.0)])
        for i in range(1, 7)
    ]
    compares = [
        _outcome([(_Device(i), _Device(i)) for i in range(1, last + 1)])
        for last in (5, 4, 3, 2, 1)
    ]
    before = _outcome([])

    outcome, disclosed, values, ran = _apply(
        [record for pair in trial for record in pair.records],
        trial=trial,
        compares=compares,
        before=before,
    )

    assert outcome is before
    assert disclosed == []
    assert values == {(i, 0): 1000.0 for i in range(1, 7)}
    assert ran == len(compares)


def test_ordinary_snaps_are_disclosed_without_a_trial():
    """A snap proposed on a pair the previous compare had already paired is
    disclosed as it always was, whatever this compare then matched."""
    snaps = [_snap(1, 1000.5, 1000.0)]
    after = _outcome([])

    outcome, disclosed, values, compares = _apply(
        snaps, trial=[], compares=[after], before=_outcome([])
    )

    assert outcome is after
    assert len(disclosed) == 1
    assert values == {(1, 0): 1000.5}
    assert compares == 1
