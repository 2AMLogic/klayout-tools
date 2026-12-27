"""``options.parameter_tolerance`` reaches device pairing behind an unmatched device.

Issue #11339. ``klayout.db.NetlistComparer`` pairs devices from the net
structure and compares parameters only afterwards, so an off-value passive
whose only route to a net is through itself never pairs -- and because a
two-terminal passive's interchangeable terminals join both its nets into one
cluster the comparer cannot split without the device, every other device on
that cluster fails verification too. With ``parameter_tolerance: 0.01`` the
issue's reproduction used to report ``devices.matched: 0`` -- eight
``device.unmatched`` and fourteen ``net.unmatched`` over a 0.05 % residual --
while a reference card set exactly equal paired everything.

The recovery is split in two. ``klayout_tools.lvs_tolerance_pairing`` proposes
the device pairs behind a cascade once the clean snap routes find nothing --
by a mutually unique in-tolerance value within the unmatched devices of a
class, and by the connectivity refinement of ``options.derive_net_anchors``
read over devices. ``klayout_tools.lvs_tolerance_passes`` snaps each proposal
and lets a real ``compare()`` confirm it. These tests pin the recovery, its
negative controls (a tolerance below the delta, a rewired device, the option
omitted, parallel devices). The refinement, the value route and the deadline
are driven on their own in ``tests/test_lvs_tolerance_pairing_units.py``, the
confirm/revert decisions in ``tests/test_lvs_tolerance_confirm.py``.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest

from klayout_tools import lvs
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_base import CATEGORY_TOPOLOGY_NET_ANCHORS_DERIVED
from klayout_tools.lvs_timeout import CompareTimeout

# The issue's reproduction, verbatim: a two-terminal passive whose far end
# also touches a bipolar the layout side never extracted, so the only route
# from `a` to `x` is the passive itself.
_LAYOUT_SPICE = """
.SUBCKT top d g s b
M1 a d d b sg13_lv_nmos L=1U W=2U
M2 a g s b sg13_lv_nmos L=1U W=4U
M3 c g d b sg13_lv_nmos L=1U W=6U
X$1 a x b rppd r=1000.5 L=82.743243U W=2U
X$2 c d b rppd r=500.35 L=40.03U W=2U
.ENDS top
"""

_REFERENCE_SPICE = """
.SUBCKT top d g s b
M1 a d d b sg13_lv_nmos L=1U W=2U
M2 a g s b sg13_lv_nmos L=1U W=4U
M3 c g d b sg13_lv_nmos L=1U W=6U
R1 a x b 1000 rppd L=82.7U W=2U
R2 c d b 500 rppd L=40U W=2U
Q1 x g s npn
.ENDS top
"""

_SERIES_DIVIDER_LAYOUT = """
.subckt rdiv A MID Y
R1 A MID 1234.5
R2 MID Y 2469.0
.ends
"""

_SERIES_DIVIDER_REFERENCE = """
.subckt rdiv A MID Y
R1 A MID 1235.0
R2 MID Y 2470.0
.ends
"""

# The residual limit (issue #3023): three passives across the same pins are a
# symmetry no refinement can break.
_PARALLEL_CAPS_LAYOUT = """
.subckt caps A B
C1 A B 1.0000p
C2 A B 2.0000p
C3 A B 3.0000p
.ends
"""

_PARALLEL_CAPS_REFERENCE = (
    _PARALLEL_CAPS_LAYOUT.replace("1.0000p", "1.0004p")
    .replace("2.0000p", "2.0008p")
    .replace("3.0000p", "3.0012p")
)


def _report(directory, layout, reference, *, top, tolerance=None, deck=None):
    """Run the two-netlist compare, with ``layout.deck`` when ``deck`` is
    given and ``options.parameter_tolerance`` when ``tolerance`` is."""
    directory.mkdir(exist_ok=True)
    layout_path = directory / "layout.spice"
    reference_path = directory / "ref.spice"
    layout_path.write_text(layout)
    reference_path.write_text(reference)
    request = {
        "layout": {"netlist": str(layout_path), "top": top},
        "reference": {"netlist": str(reference_path), "top": top},
    }
    if deck is not None:
        request["layout"]["deck"] = deck
    if tolerance is not None:
        request["options"] = {"parameter_tolerance": tolerance}
    request_path = directory / "request.json"
    request_path.write_text(json.dumps(request))
    return run_lvs(str(request_path))


def _issue_report(directory, layout=_LAYOUT_SPICE, **options):
    return _report(
        directory, layout, _REFERENCE_SPICE, top="top", deck="sg13g2", **options
    )


def _categories(report):
    return dict(Counter(m["category"] for m in report["mismatches"]))


def _tolerated(report):
    return [
        m
        for m in report["mismatches"]
        if m["category"] == lvs.CATEGORY_DEVICE_PARAMETER_TOLERATED
    ]


def _unmatched_devices(report):
    """``(side, class, expanded name)`` of every one-sided unmatched device."""
    return sorted(
        (m["side"], m["device"]["class"], m["device"][m["side"]])
        for m in report["mismatches"]
        if m["category"] == lvs.CATEGORY_DEVICE_UNMATCHED
        and None in (m["device"]["layout"], m["device"]["reference"])
    )


# --------------------------------------------------------------------------- #
# The recovery
# --------------------------------------------------------------------------- #


def test_tolerance_pairs_devices_behind_an_unmatched_device(tmp_path):
    """The acceptance shape: with ``parameter_tolerance: 0.01`` both resistors
    and all three MOS devices pair, ``Q1`` is the only unmatched device, and
    every absorbed delta is disclosed with its two original values. ``status``
    stays ``mismatch`` because ``Q1`` is still missing."""
    report = _issue_report(tmp_path, tolerance=0.01)

    assert report["status"] == "mismatch"
    assert report["parameter_tolerance"] == 0.01
    assert report["counts"]["devices"] == {"layout": 5, "reference": 6, "matched": 5}
    assert _categories(report) == {
        lvs.CATEGORY_DEVICE_PARAMETER_TOLERATED: 4,
        lvs.CATEGORY_DEVICE_UNMATCHED: 1,
        lvs.CATEGORY_DEVICE_GEOMETRY_NOT_COMPARED: 1,
        lvs.CATEGORY_TOPOLOGY: 1,
    }
    assert _unmatched_devices(report) == [("reference", "NPN", "1")]
    assert (
        next(
            m
            for m in report["mismatches"]
            if m["category"] == lvs.CATEGORY_DEVICE_UNMATCHED
        )["severity"]
        == "error"
    )

    absorbed = {
        (m["device"]["layout"], m["property"]["name"]): (
            m["property"]["layout"],
            m["property"]["reference"],
        )
        for m in _tolerated(report)
    }
    assert absorbed == {
        ("\\$1", "r"): (1000.5, 1000.0),
        ("\\$1", "l_um"): (pytest.approx(82.743243), 82.7),
        ("\\$2", "r"): (500.35, 500.0),
        ("\\$2", "l_um"): (40.03, 40.0),
    }
    for entry in _tolerated(report):
        assert entry["severity"] == "warning"
        assert entry["details"]["tolerance"] == 0.01
        assert 0 < entry["details"]["relative_delta"] < 0.01
    # Nothing was asserted on the comparer: no anchor was derived or refused.
    assert "hints.rejected" not in _categories(report)
    assert CATEGORY_TOPOLOGY_NET_ANCHORS_DERIVED not in _categories(report)
    assert "derived_net_anchors" not in report


def test_recovery_without_the_option_is_the_unrecovered_cascade(tmp_path):
    """Without ``options.parameter_tolerance`` the request produces the
    findings it always did: the whole compare unpaired, nothing disclosed."""
    report = _issue_report(tmp_path)

    assert report["status"] == "mismatch"
    assert report["parameter_tolerance"] is None
    assert report["counts"]["devices"] == {"layout": 5, "reference": 6, "matched": 0}
    assert _categories(report) == {
        lvs.CATEGORY_DEVICE_UNMATCHED: 8,
        lvs.CATEGORY_NET_UNMATCHED: 14,
        lvs.CATEGORY_DEVICE_GEOMETRY_NOT_COMPARED: 1,
        lvs.CATEGORY_TOPOLOGY: 1,
    }


def test_tolerance_below_the_delta_leaves_the_cascade_untouched(tmp_path):
    """A tolerance too small to absorb the residual is the omitted option:
    the same findings, no ``device.parameter_tolerated`` entry, and no entry
    claiming the delta would have been absorbed."""
    below = _issue_report(tmp_path, tolerance=0.0001)

    assert below["status"] == "mismatch"
    assert below["counts"]["devices"]["matched"] == 0
    assert not _tolerated(below)
    assert below["mismatches"] == _issue_report(tmp_path / "plain")["mismatches"]


@pytest.mark.parametrize(
    ("rewired", "moved", "recovered"),
    [
        (
            _LAYOUT_SPICE.replace("X$2 c d b rppd", "X$2 c g b rppd"),
            "\\$2",
            "\\$1",
        ),
        (
            _LAYOUT_SPICE.replace("X$1 a x b rppd", "X$1 a c b rppd"),
            "\\$1",
            "\\$2",
        ),
    ],
    ids=["second-far-end-to-gate", "first-far-end-to-drain"],
)
def test_rewired_resistor_is_not_presented_as_a_parameter_difference(
    tmp_path, rewired, moved, recovered
):
    """A resistor moved to another net with an in-tolerance value is a
    connectivity finding: ``mismatch``, the resistor unmatched on both sides,
    and no ``device.parameter_tolerated`` entry for it. The resistor that was
    not rewired is still recovered."""
    report = _issue_report(tmp_path, rewired, tolerance=0.01)

    assert report["status"] == "mismatch"
    assert ("layout", "rppd", moved) in _unmatched_devices(report)
    assert len(_unmatched_devices(report)) == 3  # the moved resistor, its card, Q1
    assert {m["device"]["layout"] for m in _tolerated(report)} == {recovered}
    assert not any(
        m["category"] == lvs.CATEGORY_DEVICE_PROPERTY for m in report["mismatches"]
    )


def test_resistor_the_comparer_matches_across_conflicting_nets_is_not_disclosed(
    tmp_path,
):
    """With ``Q1`` out of the reference the comparer *matches* a resistor moved
    from ``a`` to ``s`` once its values agree, reporting the two nets as
    conflicting. A match alone is no evidence that only the values differed:
    the moved resistor is not disclosed and stays unmatched, while the
    untouched one is still recovered."""
    report = _report(
        tmp_path,
        _LAYOUT_SPICE.replace("X$1 a x b rppd", "X$1 s x b rppd"),
        _REFERENCE_SPICE.replace("Q1 x g s npn\n", ""),
        top="top",
        deck="sg13g2",
        tolerance=0.01,
    )

    assert report["status"] == "mismatch"
    assert {m["device"]["layout"] for m in _tolerated(report)} == {"\\$2"}
    assert _unmatched_devices(report) == [
        ("layout", "rppd", "\\$1"),
        ("reference", "RPPD", "1"),
    ]


def test_rollback_leaves_no_disclosure_for_a_pair_it_unpaired(tmp_path):
    """The trial compare matches two of the proposed pairs; restoring a
    rejected one leaves a compare that matches nothing. A disclosure for the
    pair that was matched only a moment before would describe a netlist the
    report was not built from."""
    report = _report(
        tmp_path,
        """
.subckt top A B
R1 D B 1000
R2 D A 2002
R3 C B 3003
R4 D A 4004
R5 E D 5005
.ends
""",
        """
.subckt top A B
R1 D B 1000
R2 D A 2000
R3 C B 3000
R4 D A 4000
R5 C D 5000
.ends
""",
        top="top",
        tolerance=0.01,
    )

    assert report["status"] == "mismatch"
    assert report["counts"]["devices"]["matched"] == 0
    assert not _tolerated(report)


def test_confirming_compare_that_times_out_is_inconclusive(tmp_path, monkeypatch):
    """A confirming compare that runs out of time decides nothing: the report
    is ``inconclusive``, not the first compare's ``mismatch``."""
    guarded = lvs._guarded_compare
    calls = []

    def second_times_out(*args):
        calls.append(args)
        if len(calls) == 1:
            return guarded(*args)
        return False, CompareTimeout(60.0, 61.0)

    monkeypatch.setattr(lvs, "_guarded_compare", second_times_out)
    report = _report(
        tmp_path,
        _SERIES_DIVIDER_LAYOUT,
        _SERIES_DIVIDER_REFERENCE,
        top="rdiv",
        tolerance=0.001,
    )

    assert len(calls) == 2
    assert report["status"] == "inconclusive"
    assert _categories(report)["compare.timeout"] == 1
    assert not _tolerated(report)
    assert not _unmatched_devices(report)


def test_device_class_mapping_is_applied_in_its_own_direction(tmp_path):
    """``options.device_class_pairs`` naming each class as both a source and a
    target: the grouping renames layout devices only, so both resistors are
    still proposed."""
    layout = tmp_path / "layout.spice"
    layout.write_text(".subckt top A B C\nR1 A B 1000.5 AAA\nR2 B C 500.3 BBB\n.ends\n")
    reference = tmp_path / "ref.spice"
    reference.write_text(".subckt top A B C\nR1 A B 1000 BBB\nR2 B C 500 AAA\n.ends\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(layout), "top": "top"},
                "reference": {"netlist": str(reference), "top": "top"},
                "options": {
                    "parameter_tolerance": 0.01,
                    "device_class_pairs": {"AAA": "BBB", "BBB": "AAA"},
                },
            }
        )
    )

    report = run_lvs(str(request))

    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] == 2
    assert len(_tolerated(report)) == 2


def test_residual_limits_stay_limited(tmp_path):
    """What the recovery does not reach: a series divider's two resistors pair
    at a tolerance that absorbs them but not below it, and three passives
    across the same pins -- a symmetry the refinement cannot break -- never
    pair (issue #3023)."""
    divider = _report(
        tmp_path / "divider",
        _SERIES_DIVIDER_LAYOUT,
        _SERIES_DIVIDER_REFERENCE,
        top="rdiv",
        tolerance=0.0001,
    )
    assert divider["status"] == "mismatch"
    assert not _tolerated(divider)

    parallel = _report(
        tmp_path / "parallel",
        _PARALLEL_CAPS_LAYOUT,
        _PARALLEL_CAPS_REFERENCE,
        top="caps",
        tolerance=0.001,
    )
    assert parallel["status"] == "mismatch"
    assert parallel["counts"]["devices"]["matched"] == 0
    assert not _tolerated(parallel)
