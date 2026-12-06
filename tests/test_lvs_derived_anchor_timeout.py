"""``options.compare_timeout_s`` bounds the ``options.derive_net_anchors``
refinement too, pass by pass through ``klt lvs`` (issue #9163).

The refinement runs before the guarded compare, outside the forked child the
deadline used to bound. Each compare pass -- the first, a
``parameter_tolerance`` re-pass, the repeated-label retry -- has one budget
(:class:`~klayout_tools.lvs_timeout.CompareBudget`, unit-tested in
``test_lvs_compare_budget.py``) covering its derivation and its compare: the
derivation observes the deadline between its phases, the compare gets what is
left, and an expiry reports the same ``compare.timeout`` /
``status: "inconclusive"`` outcome as a compare that ran out of time. The
retry is optional, so its expiry keeps the first pass's verdict instead.

Every test but one drives ``time.monotonic`` with a clock it moves by hand,
so none sleeps and none depends on how fast the host runs the refinement.
Lives apart from ``test_lvs_derived_anchors.py`` to respect the file-size
ratchet.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_lvs as base
import test_lvs_compare_budget as cb
import test_lvs_repeated_label as repeated
import test_lvs_same_nets_replay as replay
from klayout_tools import lvs, lvs_derived_anchors, lvs_timeout
from klayout_tools.cli import lvs_cmd, main, output
from klayout_tools.lvs import run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

clock = cb.clock  # pytest collects the fixture by module-level name
_spy = cb._spy

_TIMEOUT = "compare.timeout"
_DERIVED = "topology.net_anchors_derived"
_LADDER_PAIRS = [["A", "A"], ["B", "B"], ["T0", "T0"], ["T1", "T1"]]
_BUDGET = 10.0
_TOLERANCE = {"parameter_tolerance": 0.001}


@pytest.fixture
def compares(monkeypatch) -> list:
    """Every guarded compare the run launches, in order: which passes reached
    their compare at all, and on what budget (see :func:`_handed`)."""
    return _spy(monkeypatch, lvs, "_guarded_compare")


def _handed(compares: list) -> list[float | None]:
    """The ``timeout_s`` of each recorded guarded compare."""
    return [args[3] for args, _ in compares]


def _overrun_in(monkeypatch, clock, owner, name) -> list:
    """Make every call of ``owner.name`` take the whole budget."""
    return _spy(monkeypatch, owner, name, after=lambda: clock.advance(_BUDGET))


def _delay_before_derivation(monkeypatch, clock, nth: int, seconds: float = _BUDGET):
    """Make the ``nth`` anchor derivation of a run start ``seconds`` late, as
    if the phase before its first checkpoint had taken that long."""
    return _spy(
        monkeypatch,
        lvs_derived_anchors,
        "apply_derived_net_anchors",
        before=lambda calls: clock.advance(seconds) if calls == nth else None,
    )


def _request(tmp_path, layout_text, reference_text, *, top, **options) -> str:
    request = {
        "layout": {"netlist": base._write(tmp_path / "layout.spice", layout_text)},
        "reference": {"netlist": base._write(tmp_path / "ref.spice", reference_text)},
    }
    request["layout"]["top"] = request["reference"]["top"] = top
    if options:
        request["options"] = options
    return base._write_request(tmp_path / "request.json", request)


def _ladder(tmp_path, **options) -> dict:
    """``run_lvs`` on the three-resistor ladder against itself: four nets,
    all four derived, in three refinement rounds."""
    path = _request(tmp_path, replay._LADDER, replay._LADDER, top="ladder", **options)
    return run_lvs(path)


def _rounded_lvs(tmp_path, **options) -> dict:
    """``run_lvs`` on the ladder against its rounded self: the request that
    mismatches once and needs the ``parameter_tolerance`` re-pass."""
    path = _request(
        tmp_path, replay._LADDER, replay._LADDER_ROUNDED, top="ladder", **options
    )
    return run_lvs(path)


def _swapped_pairing_request(tmp_path, **options) -> str:
    """The repeated-label request whose first pass mismatches on the
    extractor-order ``$k`` pairing and whose neutral-name retry matches."""
    return _request(
        tmp_path,
        repeated._REPEATED_LABEL_LAYOUT_SPICE,
        repeated._REPEATED_LABEL_REFERENCE_SPICE,
        top="top",
        anchor_top_level_pins=True,
        **options,
    )


def _first_compare_takes(monkeypatch, clock, seconds: float) -> list:
    """Let the run's first guarded compare consume ``seconds`` of its pass's
    budget, as if the compare had taken that long."""
    return _spy(
        monkeypatch,
        lvs,
        "_guarded_compare",
        before=lambda calls: clock.advance(seconds) if calls == 1 else None,
    )


def _cli(path: str, capsys) -> tuple[int, dict]:
    rc = main(["lvs", path, "--format", "json"])
    captured = capsys.readouterr()
    assert rc != output.ERROR_EXIT_CODE, captured.err
    return rc, json.loads(captured.out)


def _timeouts(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == _TIMEOUT]


def _assert_timed_out(report: dict, timeout_s: float, elapsed_s: float | None = None):
    """The report of a pass whose budget ran out: ``inconclusive``, with the
    ``compare.timeout`` entry -- ``timeout_s`` and ``elapsed_s`` populated --
    as its only error, and nothing the comparer classified. Returns it."""
    (entry,) = _timeouts(report)
    assert report["status"] == "inconclusive"
    assert entry["severity"] == "error"
    assert entry["details"]["code"] == "compare_timeout"
    assert entry["details"]["timeout_s"] == timeout_s
    assert isinstance(entry["details"]["elapsed_s"], float)
    if elapsed_s is not None:
        assert entry["details"]["elapsed_s"] == elapsed_s
    assert [
        m["category"] for m in report["mismatches"] if m["severity"] == "error"
    ] == [_TIMEOUT]
    base._assert_lvs_report_conforms(report)
    return entry


# --------------------------------------------------------------------------- #
# The first pass
# --------------------------------------------------------------------------- #


def test_a_budget_no_derivation_can_meet_exits_4(tmp_path, capsys, compares):
    """The real clock, with a budget the very first graph build outlives."""
    path = _request(
        tmp_path,
        replay._LADDER,
        replay._LADDER,
        top="ladder",
        derive_net_anchors=True,
        compare_timeout_s=1e-9,
    )

    rc, report = _cli(path, capsys)

    assert rc == lvs_cmd.EXIT_INCONCLUSIVE == 4
    entry = _assert_timed_out(report, 1e-9)
    assert entry["description"].startswith("the netlist compare did not finish")
    assert report["options"]["compare_timeout_s"] == 1e-9
    assert report["options"]["derive_net_anchors"] is True
    assert compares == []


def test_a_round_that_outlives_the_budget_stops_the_next_one(
    tmp_path, clock, monkeypatch, compares
):
    """Expiry inside the refinement: the checkpoint at the top of the next
    round is the first to see it, so no further round runs, no pair is
    collected, nothing is asserted and no compare is launched."""
    rounds = _overrun_in(monkeypatch, clock, lvs_derived_anchors, "_refine_round")
    collected = _spy(monkeypatch, lvs_derived_anchors, "_unique_pairs")
    asserted = _spy(monkeypatch, kdb.NetlistComparer, "same_nets")

    report = _ladder(tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET)

    _assert_timed_out(report, _BUDGET, elapsed_s=_BUDGET)
    assert len(rounds) == 1
    assert collected == []
    assert asserted == []
    assert "derived_net_anchors" not in report
    assert compares == []


@pytest.mark.parametrize(
    ("overran", "expected"),
    [
        ((lvs_derived_anchors, "_circuit_graph"), (1, 0, 0)),
        ((lvs_derived_anchors, "_refine"), (2, 1, 0)),
        ((kdb.NetlistComparer, "same_nets"), (2, 1, 4)),
    ],
    ids=["graph-build", "pair-collection", "assertion-tail"],
)
def test_an_overrun_outside_the_round_loop_never_launches_a_compare(
    tmp_path, clock, monkeypatch, compares, overran, expected
):
    """The budget is spent in a phase the round loop does not cover, so only
    the checkpoint after it can see the expiry, and it lands exactly on the
    deadline, which counts as spent. Whatever the pass asserted before that
    is still disclosed, as it is after a compare timeout: every pair when
    only the assertion tail overran."""
    _overrun_in(monkeypatch, clock, *overran)
    built = _spy(monkeypatch, lvs_derived_anchors, "_circuit_graph")
    collected = _spy(monkeypatch, lvs_derived_anchors, "_unique_pairs")
    asserted = _spy(monkeypatch, kdb.NetlistComparer, "same_nets")

    report = _ladder(tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET)

    builds, collections, pairs = expected
    _assert_timed_out(report, _BUDGET, elapsed_s=_BUDGET * max(pairs, 1))
    assert compares == []
    assert (len(built), len(collected), len(asserted)) == expected
    if pairs:
        assert report["derived_net_anchors"]["pairs"] == _LADDER_PAIRS
        assert _DERIVED in report["category_counts"]
    else:
        assert "derived_net_anchors" not in report


def test_the_derivation_is_paid_from_the_compare_budget(tmp_path, clock, monkeypatch):
    """A budget the derivation meets: the compare still runs, on the budget
    less exactly the derivation's time, and the report is the untimed one."""
    untimed = _ladder(tmp_path, derive_net_anchors=True)
    clock.step = 0.5
    starts = []
    real_init = lvs_timeout.CompareBudget.__init__

    def spy_init(self, timeout_s):
        real_init(self, timeout_s)
        starts.append(self._started)

    handed_at = []
    compares = _spy(
        monkeypatch,
        lvs,
        "_guarded_compare",
        before=lambda _: handed_at.append(clock.now),
    )
    monkeypatch.setattr(lvs_timeout.CompareBudget, "__init__", spy_init)

    report = _ladder(tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET)

    assert report["options"].pop("compare_timeout_s") == _BUDGET
    assert report == untimed
    (given,) = _handed(compares)
    (started,) = starts
    assert 0 < given < _BUDGET
    assert given == _BUDGET - (handed_at[0] - started)


def test_a_compare_that_outlives_what_is_left_reports_the_callers_budget(
    tmp_path, clock, monkeypatch
):
    """The derivation leaves 0.1 s of a 10 s budget and the compare overruns
    that: the entry names the option (10 s) and the whole pass's elapsed
    time, not the remainder the compare was handed."""
    _spy(
        monkeypatch,
        lvs,
        "_guarded_compare",
        before=lambda calls: setattr(clock, "step", 0.5),
    )
    _spy(
        monkeypatch,
        lvs_derived_anchors,
        "apply_derived_net_anchors",
        after=lambda: clock.advance(9.9),
    )

    report = _ladder(tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET)

    entry = _assert_timed_out(report, _BUDGET, elapsed_s=10.4)
    assert "options.compare_timeout_s=10s" in entry["description"]


def test_an_unset_budget_leaves_the_derivation_unbounded(
    tmp_path, clock, monkeypatch, compares
):
    """No ``options.compare_timeout_s``: a derivation may "take" eleven days
    and nothing is checked, the compare is launched with no deadline, and
    the report carries neither the echo nor a timeout entry."""
    _spy(
        monkeypatch,
        lvs_derived_anchors,
        "_refine",
        after=lambda: clock.advance(10**6),
    )

    report = _ladder(tmp_path, derive_net_anchors=True)

    assert report["status"] == "match"
    assert _handed(compares) == [None]
    assert _timeouts(report) == []
    assert "compare_timeout_s" not in report["options"]
    assert report["derived_net_anchors"]["pairs"] == _LADDER_PAIRS


def test_a_budget_without_derivation_bounds_only_the_compare(tmp_path, clock, compares):
    """``derive_net_anchors`` off: the whole budget still goes to the compare."""
    untimed = _ladder(tmp_path)

    report = _ladder(tmp_path, compare_timeout_s=_BUDGET)

    assert _handed(compares) == [None, _BUDGET]
    assert report["options"].pop("compare_timeout_s") == _BUDGET
    assert report == untimed
    assert "derived_net_anchors" not in report


# --------------------------------------------------------------------------- #
# The later passes
# --------------------------------------------------------------------------- #


def test_each_tolerance_repass_gets_a_fresh_budget(tmp_path, clock, monkeypatch):
    """The first pass's compare uses nearly all of its own budget; the
    re-pass still derives under a full one and pays only its own derivation
    from it."""
    compares = _first_compare_takes(monkeypatch, clock, 9.0)
    derivations = _delay_before_derivation(monkeypatch, clock, nth=2, seconds=1.0)

    report = _rounded_lvs(
        tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET, **_TOLERANCE
    )

    assert report["status"] == "match"
    assert len(derivations) == 2
    assert _handed(compares) == [_BUDGET, _BUDGET - 1.0]


def test_a_repass_derivation_that_outlives_its_budget_is_inconclusive(
    tmp_path, clock, monkeypatch, compares
):
    """The first pass reaches a real ``mismatch`` and snaps; the re-pass's
    derivation then spends its fresh budget. The re-pass loop stops on the
    timeout, as it does when its compare runs out of time, and only the
    first pass ever reached a compare."""
    derivations = _delay_before_derivation(monkeypatch, clock, nth=2)

    report = _rounded_lvs(
        tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET, **_TOLERANCE
    )

    _assert_timed_out(report, _BUDGET, elapsed_s=_BUDGET)
    assert len(derivations) == 2
    assert _handed(compares) == [_BUDGET]


def test_a_retry_derivation_that_outlives_its_budget_keeps_the_first_pass_mismatch(
    tmp_path, capsys, clock, monkeypatch, compares
):
    """The repeated-label retry only runs after a real first-pass
    ``mismatch``, and it is optional: when its derivation spends the budget
    the report is that first pass -- ``mismatch``, exit 3, no
    ``compare.timeout`` entry -- and its mismatches equal those of a run
    that never retried."""
    path = _swapped_pairing_request(
        tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET
    )
    derivations = _delay_before_derivation(monkeypatch, clock, nth=2)

    rc, expired = _cli(path, capsys)

    assert rc == lvs_cmd.EXIT_MISMATCH == 3
    assert expired["status"] == "mismatch"
    assert expired["mismatches"]
    assert _timeouts(expired) == []
    assert not any(
        "repeated_label_pin_families" in (m.get("details") or {})
        for m in expired["mismatches"]
    )
    assert len(derivations) == 2
    assert len(compares) == 1

    monkeypatch.setattr(
        lvs,
        "_retry_with_neutral_family_names",
        lambda *args, first_pass, **_: first_pass,
    )
    _, without_retry = _cli(path, capsys)

    assert expired["mismatches"] == without_retry["mismatches"]
    assert expired["derived_net_anchors"] == without_retry["derived_net_anchors"]


def test_the_repeated_label_retry_pays_its_own_derivation_from_a_fresh_budget(
    tmp_path, clock, monkeypatch
):
    """The first pass's compare uses nearly all of its own budget and still
    mismatches; the retry then derives under a fresh one and hands its
    compare the budget less exactly that derivation's time."""
    compares = _first_compare_takes(monkeypatch, clock, 9.0)
    _delay_before_derivation(monkeypatch, clock, nth=2, seconds=1.0)

    report = run_lvs(
        _swapped_pairing_request(
            tmp_path, derive_net_anchors=True, compare_timeout_s=_BUDGET
        )
    )

    assert report["status"] == "match"
    assert _handed(compares) == [_BUDGET, _BUDGET - 1.0]
